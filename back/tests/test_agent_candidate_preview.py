from dataclasses import asdict, replace
import hashlib
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text

from app.agent_import import candidate_preview, candidate_preview_api
from app.agent_import.case_service import CaseService
from app.agent_import.migrations import ensure_agent_import_schema
from app.declarative_ingest import DeclarativeImportPlan, build_declarative_zp_artifact
from app.declarative_ingest.semantic_schema import SemanticDataset


@pytest.fixture
def preview(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "records.tsv").write_text("record\trun\tsequence\tproteins\tvalue\none\trun-a\tPEPTIDE\tP1\t0\ntwo\trun-a\tANOTHER\tP1\t\n", encoding="utf-8")
    path = tmp_path / "candidate.zp"
    path.write_bytes(b"synthetic candidate read fixture")
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'case.sqlite'}")
    ensure_agent_import_schema(engine)
    service = CaseService(engine)
    created = service.create_case(source_ref=str(source), dataset_fingerprint="a" * 32,
                                  analysis_category="BOTTOM_UP", source_profile="Preview fixture", format_details=None)
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    with engine.begin() as connection:
        connection.execute(text("UPDATE agent_import_cases SET status='READY_FOR_REVIEW',candidate_zp_path=:path,candidate_zp_sha256=:sha WHERE case_id=:id"),
                           {"path": str(path), "sha": sha256, "id": created.case_id})
    case = service.get_case(created.case_id)
    semantic = SemanticDataset.model_validate({
        "plan_id": "preview-fixture", "plan_sha256": "b" * 64, "source_fingerprint": "a" * 32, "source_files": [],
        "runs": [{"run_id": "run-a", "name": "Run A"}],
        "peptides": [{"peptide_id": "peptide-a", "sequence": "PEPTIDE"}],
        "proteins": [{"protein_id": "protein-a", "accession": "P1", "identification_ids": ["one", "two"]}],
        "identifications": [{"identification_id": identifier, "source_record_id": identifier, "run_id": "run-a",
            "peptide_id": "peptide-a", "spectrum_link_state": "MISSING", "protein_ids": ["protein-a"],
            "quantification_ids": ["quantity-" + identifier], "source_fields": {"value": value}}
            for identifier, value in (("one", 0), ("two", None))],
        "quantification": [{"quantification_id": "quantity-" + identifier, "entity_kind": "identification", "entity_id": identifier, "value": value}
                           for identifier, value in (("one", 0), ("two", None))],
    })
    spectrum = SimpleNamespace(spectrum_id="spectrum-a", run_id="run-a", ms_level=2, scan_number=7, native_id="scan=7", rt=12.5)
    reader = SimpleNamespace(read_spectrum_arrays=lambda identifier: (spectrum, SimpleNamespace(values=[100.0, 200.0]), SimpleNamespace(values=[0.0, 25.0])))
    data = candidate_preview.CandidateData(reader=reader, semantic=semantic, spectra=[spectrum], runs=[SimpleNamespace(run_id="run-a", run_name="Run A")])
    original_reader = candidate_preview._read_candidate
    monkeypatch.setattr(candidate_preview, "_read_candidate", lambda *args: data)
    monkeypatch.setattr(candidate_preview_api, "get_case_service", lambda: service)
    app = FastAPI()
    app.include_router(candidate_preview_api.router, prefix="/api/v1")
    with TestClient(app, base_url="http://localhost:5173") as client:
        yield SimpleNamespace(client=client, service=service, case=case, path=path, data=data, source=source,
                              params={"version": case.version, "candidate_sha256": sha256}, engine=engine, original_reader=original_reader)
    engine.dispose()


def read_preview(preview, suffix="", **params):
    return preview.client.get(f"/api/v1/agent-import-cases/{preview.case.case_id}/preview" + suffix, params={**preview.params, **params})


def test_preview_reads_actual_records_without_publishing_or_changing_case(preview):
    before = asdict(preview.service.get_case(preview.case.case_id))
    response = read_preview(preview)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["read_only"] is True and payload["counts"] == {"matches": 2, "peptides": 1, "proteins": 1, "spectra": 1}
    assert payload["items"][0]["source_fields"]["value"] == 0
    assert payload["items"][1]["source_fields"]["value"] is None
    assert payload["items"][0]["quantification"][0]["value"] == 0
    assert payload["items"][1]["quantification"][0]["value"] is None
    assert asdict(preview.service.get_case(preview.case.case_id)) == before
    assert "datasets" not in inspect(preview.engine).get_table_names()
    assert response.headers["cache-control"] == "private, no-store"


def test_preview_sections_search_and_pagination(preview):
    assert read_preview(preview, section="proteins").json()["items"][0]["accession"] == "P1"
    assert read_preview(preview, section="peptides").json()["items"][0]["sequence"] == "PEPTIDE"
    assert read_preview(preview, section="spectra").json()["items"][0]["scan"] == 7
    page = read_preview(preview, page=2, page_size=1).json()
    assert page["total"] == 2 and page["items"][0]["source_record_id"] == "two"
    assert read_preview(preview, search="ONE").json()["total"] == 1


@pytest.mark.parametrize("status", ["CREATED", "ANALYZING", "VERIFYING", "FAILED", "STOPPED", "SUCCESS"])
def test_unvalidated_or_finished_cases_cannot_be_previewed(preview, status):
    with preview.engine.begin() as connection:
        connection.execute(text("UPDATE agent_import_cases SET status=:status WHERE case_id=:id"), {"status": status, "id": preview.case.case_id})
    response = read_preview(preview)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "AGENT_PREVIEW_NOT_READY"


@pytest.mark.parametrize("params", [{"version": 999}, {"candidate_sha256": "c" * 64}])
def test_preview_requires_current_version_and_digest(preview, params):
    response = read_preview(preview, **params)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "AGENT_PREVIEW_CHANGED"


def test_changed_file_is_rejected_before_returning_cached_data(preview):
    assert read_preview(preview).status_code == 200
    preview.path.write_bytes(b"changed candidate")
    response = read_preview(preview)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "AGENT_ZP_CANDIDATE_CHANGED"


def test_spectrum_arrays_are_original_and_zero_is_not_missing(preview):
    response = read_preview(preview, "/spectrum", spectrum_id="spectrum-a")
    assert response.status_code == 200, response.text
    assert response.json()["mz"] == [100.0, 200.0]
    assert response.json()["intensity"] == [0.0, 25.0]
    assert response.json()["total_peak_count"] == 2
    assert read_preview(preview, "/spectrum", spectrum_id="other-file/spectrum").status_code == 404


def test_peak_limit_is_explicit_and_uses_original_peaks(preview):
    spectrum = preview.data.spectra[0]
    preview.data.reader.read_spectrum_arrays = lambda identifier: (spectrum, SimpleNamespace(values=range(20002)), SimpleNamespace(values=range(20002)))
    payload = read_preview(preview, "/spectrum", spectrum_id="spectrum-a").json()
    assert payload["total_peak_count"] == 20002 and payload["displayed_peak_count"] == 20000
    assert payload["mz"][0] == 2 and payload["intensity"][0] == 2


@pytest.mark.parametrize("params", [{"page_size": 51}, {"page": 0}, {"section": "unknown"}, {"candidate_sha256": "../secret"}])
def test_preview_parameters_are_bounded(preview, params):
    assert read_preview(preview, **params).status_code == 422


def test_preview_preserves_origin_boundary(preview):
    response = preview.client.get(f"/api/v1/agent-import-cases/{preview.case.case_id}/preview", params=preview.params, headers={"Origin": "https://attacker.invalid"})
    assert response.status_code == 403


def test_case_change_during_read_invalidates_the_response(preview, monkeypatch):
    original = candidate_preview_api.preview_candidate
    def changed(case, **kwargs):
        payload = original(case, **kwargs)
        with preview.engine.begin() as connection:
            connection.execute(text("UPDATE agent_import_cases SET version=version+1 WHERE case_id=:id"), {"id": case.case_id})
        return payload
    monkeypatch.setattr(candidate_preview_api, "preview_candidate", changed)
    response = read_preview(preview)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "AGENT_PREVIEW_CHANGED"


def test_real_declarative_zp_readback_is_not_a_database_projection(preview, monkeypatch):
    mappings = [("record", "identification", "source_id", "string", "identity", None),
                ("run", "run", "name", "string", "identity", None),
                ("sequence", "peptide", "sequence", "string", "identity", None),
                ("proteins", "identification", "protein_accessions", "string", "singleton_list", None),
                ("value", "quantification", "value", "float", "identity", "source_intensity")]
    plan = DeclarativeImportPlan.model_validate({"schema_version": 1, "plan_id": "preview-real-zp", "analysis_mode": "BOTTOM_UP",
        "sources": [{"source_id": "table", "relative_path": "records.tsv", "role": "identifications", "reader": "delimited", "delimiter": "\t", "required_fields": [item[0] for item in mappings]}],
        "field_mappings": [{"mapping_id": field, "source_id": "table", "source_field": field, "target_entity": entity, "target_field": target,
                            "value_kind": kind, "transform": transform, "unit": unit, "required": field != "value", "evidence_refs": ["synthetic-source-spec"]}
                           for field, entity, target, kind, transform, unit in mappings], "unmapped_fields": {"table": []}, "requested_views": [{"view_id": "bu.matches"}]})
    artifact = build_declarative_zp_artifact(source_root=preview.source, source_fingerprint="a" * 32, plan=plan, output_path=preview.path.with_name("real.zp"))
    monkeypatch.setattr(candidate_preview, "_read_candidate", preview.original_reader)
    with preview.engine.begin() as connection:
        connection.execute(text("UPDATE agent_import_cases SET candidate_zp_path=:path,candidate_zp_sha256=:sha WHERE case_id=:id"),
                           {"path": str(artifact.path), "sha": artifact.output_sha256, "id": preview.case.case_id})
    response = read_preview(preview, candidate_sha256=artifact.output_sha256)
    assert response.status_code == 200, response.text
    assert response.json()["counts"] == {"matches": 2, "peptides": 2, "proteins": 1, "spectra": 0}
    assert response.json()["items"][0]["sequence"] == "PEPTIDE"
    assert "datasets" not in inspect(preview.engine).get_table_names()


def test_real_binary_spectrum_readback_without_semantic_tables(preview, monkeypatch):
    from app.declarative_ingest.zp_artifact import _complete_core_indexes, _empty_core_blocks
    from binary_layer import ArrayBlock, RunBlock, SpectrumBlock, ZpWriter
    blocks = _empty_core_blocks(preview.data.semantic)
    blocks.runs = [RunBlock("run-a", "synthetic.mzML", "Run A", 1, 0, 12.5, 12.5)]
    blocks.spectra = [SpectrumBlock("spectrum-a", "run-a", 2, 7, "scan=7", 12.5, None, "mz-a", "intensity-a")]
    blocks.arrays = [ArrayBlock("mz-a", "mz", "float64", [100.0, 200.0]), ArrayBlock("intensity-a", "intensity", "float64", [0.0, 25.0])]
    blocks.global_meta.run_count = 1
    blocks.global_meta.spectrum_count = 1
    blocks.global_meta.array_count = 2
    blocks.global_meta.notes = []
    _complete_core_indexes(blocks)
    path = preview.path.with_name("spectra.zp")
    ZpWriter().write(path, blocks, format_version=3)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(candidate_preview, "_read_candidate", preview.original_reader)
    with preview.engine.begin() as connection:
        connection.execute(text("UPDATE agent_import_cases SET candidate_zp_path=:path,candidate_zp_sha256=:sha WHERE case_id=:id"),
                           {"path": str(path), "sha": digest, "id": preview.case.case_id})
    listing = read_preview(preview, candidate_sha256=digest, section="spectra")
    assert listing.status_code == 200, listing.text
    assert listing.json()["counts"] == {"matches": None, "peptides": None, "proteins": None, "spectra": 1}
    response = read_preview(preview, "/spectrum", candidate_sha256=digest, spectrum_id="spectrum-a")
    assert response.status_code == 200, response.text
    assert response.json()["mz"] == [100.0, 200.0]
    assert response.json()["intensity"] == [0.0, 25.0]


def test_published_candidate_cannot_reenter_initial_preview(preview):
    with preview.engine.begin() as connection:
        connection.execute(text("UPDATE agent_import_cases SET ever_published=1 WHERE case_id=:id"), {"id": preview.case.case_id})
    assert read_preview(preview).status_code == 409


def test_preview_reads_do_not_accept_mutations(preview):
    response = preview.client.post(f"/api/v1/agent-import-cases/{preview.case.case_id}/preview", params=preview.params)
    assert response.status_code == 405


def test_model_explanations_require_english_without_translating_source_values(monkeypatch):
    from app.agent_import import model_provider
    from app.core.config import settings
    requests = []
    def response(url, **kwargs):
        requests.append(kwargs["body"])
        return {"choices": [{"finish_reason": "stop", "message": {"content": '{"ready": true}'}}]}
    monkeypatch.setattr(model_provider, "request_model_json", response)
    monkeypatch.setattr(settings, "agent_model_authorization_required", True)
    model_provider._chat_json(base_url="https://fixture.invalid/v1", api_key="fixture", model="fixture", timeout=5,
        system_prompt="Return JSON.", payload={"source_field": "保留原始列名"}, max_tokens=256, role="implementation")
    assert "Use English for all user-facing explanations and questions" in requests[0]["messages"][0]["content"]
    assert "保留原始列名" in requests[0]["messages"][1]["content"]


def test_new_handover_uses_english_without_overwriting_existing_evidence(preview, monkeypatch):
    from app.agent_import import delivery
    record = {"scope": "Synthetic fixture", "source_evidence": "Independent source specification", "code_sha256": "a" * 64,
              "operation_key": "fixture", "browser_assertions": [], "full_verification": {"verifier_version": "test", "coverage": {}, "timings": {}}}
    monkeypatch.setattr(delivery, "assert_application_receipt", lambda case: {"record": record})
    case = replace(preview.case, strategy_payload={"input_snapshot": {"sha256": "b" * 64, "files": {}}, "blueprint": {"executive_summary": "Original scientific facts."}})
    result = delivery.write_handover(case, SimpleNamespace(dataset_id=1, dataset_slug="fixture", capability_report={}), persist=False)
    assert "## Delivery identity" in result["markdown"] and "## Verification evidence" in result["markdown"]
    assert "does not establish successful browser verification or database import" in result["markdown"]
    assert not any("\u3400" <= character <= "\u9fff" for character in result["markdown"])
    assert result["sha256"] == hashlib.sha256(result["markdown"].encode("utf-8")).hexdigest()
