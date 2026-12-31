"""Tests for deterministic zero-LLM dossier and single-shot candidate synthesis."""

from __future__ import annotations

from pathlib import Path

from app.agent_import.deterministic_dossier import autofill_unmapped_fields, build_deterministic_dossier
from app.agent_import.mapping_preflight import preflight_mapping_plan
from app.agent_import.model_provider import (
    AgentModelContext,
    ConfiguredAgentModelProvider,
    _trusted_observations,
)
from app.declarative_ingest.preflight import build_declarative_ingest_capabilities


def _write_sage_fixture(root: Path) -> None:
    (root / "results.sage.tsv").write_text(
        "\t".join(
            [
                "psm_id",
                "filename",
                "scannr",
                "peptide",
                "stripped_peptide",
                "charge",
                "expmass",
                "rt",
                "hyperscore",
                "spectrum_q",
                "label",
                "proteins",
                "extra_metric_a",
                "extra_metric_b",
            ]
        )
        + "\n"
        + "\t".join(
            [
                "1",
                "run1.mzML",
                "controllerType=0 controllerNumber=1 scan=42",
                "AC[+57.02146]DEK",
                "ACDEK",
                "2",
                "620.25",
                "12.5",
                "31.4",
                "0.002",
                "1",
                "P12345;P67890",
                "foo",
                "bar",
            ]
        )
        + "\n"
        + "\t".join(
            [
                "2",
                "run1.mzML",
                "controllerType=0 controllerNumber=1 scan=43",
                "M[+15.9949]PEPTIDEK",
                "MPEPTIDEK",
                "2",
                "1074.50",
                "13.1",
                "18.2",
                "0.04",
                "-1",
                "rev_P12345",
                "baz",
                "qux",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (root / "proteins.fasta").write_text(
        ">sp|P12345|DEMO_HUMAN Demo protein\nMACDEKMPEPTIDEK\n",
        encoding="utf-8",
    )
    (root / "notes.log").write_text("sage run finished\n", encoding="utf-8")


def test_target_contracts_expose_extract_scan_and_signed_label() -> None:
    contracts = build_declarative_ingest_capabilities()["target_contracts"]
    assert "extract_scan_number" in contracts["identification.scan_number"]["allowed_transforms"]
    assert "signed_label_is_decoy" in contracts["identification.is_decoy"]["allowed_transforms"]
    assert "signed_label_is_decoy" in contracts["protein.is_decoy"]["allowed_transforms"]


def test_deterministic_dossier_builds_trusted_observations_without_llm(tmp_path: Path) -> None:
    _write_sage_fixture(tmp_path)
    strategy = build_deterministic_dossier(
        source_root=tmp_path,
        analysis_category="AUTO",
        requested_source_profile="sage-unknown",
        format_details=None,
        user_messages=[],
    )
    assert strategy["provider"] == "deterministic-dossier"
    assert strategy["analysis_category"] == "BOTTOM_UP"
    assert strategy["blueprint"]["tabular_files"] == ["results.sage.tsv"]
    assert strategy["blueprint"]["fasta_files"] == ["proteins.fasta"]

    trusted = _trusted_observations(strategy)
    tsv_obs = [
        (call_id, payload)
        for call_id, payload in trusted.items()
        if payload.get("relative_path") == "results.sage.tsv"
    ]
    assert len(tsv_obs) == 1
    assert tsv_obs[0][1]["preview"]["records"][0]["scannr"] == "controllerType=0 controllerNumber=1 scan=42"

    fasta_obs = [
        payload
        for payload in trusted.values()
        if payload.get("relative_path") == "proteins.fasta"
    ]
    assert len(fasta_obs) == 1
    assert fasta_obs[0]["facts"]["identifier_samples"] == ["sp|P12345|DEMO_HUMAN"]
    assert "MACDEKMPEPTIDEK" not in str(fasta_obs[0])


def test_autofill_unmapped_fields_fills_omitted_columns_and_preserves_fail_closed(tmp_path: Path) -> None:
    _write_sage_fixture(tmp_path)
    raw = {
        "schema_version": 3,
        "status": "READY",
        "analysis_category": "BOTTOM_UP",
        "source_profile": "sage-tsv",
        "binary_operation": "convert_declared_mapping_to_zp",
        "zp_conversion_plan": {
            "relative_source": "results.sage.tsv",
            "declarative_plan": {
                "schema_version": 1,
                "plan_id": "sage-plan",
                "analysis_mode": "BOTTOM_UP",
                "source_profile": "sage-tsv",
                "sources": [
                    {
                        "source_id": "psm",
                        "relative_path": "results.sage.tsv",
                        "role": "identifications",
                        "reader": "delimited",
                        "delimiter": "\t",
                        "required": True,
                        "required_fields": ["psm_id", "filename", "stripped_peptide"],
                    }
                ],
                "field_mappings": [
                    {
                        "mapping_id": "m1",
                        "source_id": "psm",
                        "source_field": "psm_id",
                        "target_entity": "identification",
                        "target_field": "source_id",
                        "value_kind": "string",
                        "transform": "identity",
                        "required": True,
                        "evidence_refs": ["det-file-1"],
                    },
                    {
                        "mapping_id": "m2",
                        "source_id": "psm",
                        "source_field": "filename",
                        "target_entity": "run",
                        "target_field": "name",
                        "value_kind": "string",
                        "transform": "identity",
                        "required": True,
                        "evidence_refs": ["det-file-1"],
                    },
                    {
                        "mapping_id": "m3",
                        "source_id": "psm",
                        "source_field": "stripped_peptide",
                        "target_entity": "peptide",
                        "target_field": "sequence",
                        "value_kind": "string",
                        "transform": "identity",
                        "required": True,
                        "evidence_refs": ["det-file-1"],
                    },
                ],
                "unmapped_fields": {"psm": ["psm_id"]},
            },
        },
    }
    filled = autofill_unmapped_fields(raw, tmp_path)
    unmapped = filled["zp_conversion_plan"]["declarative_plan"]["unmapped_fields"]["psm"]
    assert "psm_id" not in unmapped
    assert "extra_metric_a" in unmapped
    assert "extra_metric_b" in unmapped
    assert "rt" in unmapped


def test_configured_provider_single_shot_uses_one_llm_call(tmp_path: Path, monkeypatch) -> None:
    from app.agent_import import model_provider

    _write_sage_fixture(tmp_path)
    monkeypatch.setattr(model_provider.settings, "openai_api_key", "test-key")

    context = AgentModelContext(
        case_id="case-single-shot",
        context_revision=1,
        source_root=str(tmp_path),
        analysis_category="AUTO",
        requested_source_profile="sage-unknown",
        format_details="Sage PSM table",
        dataset_fingerprint="f" * 32,
        source_summary={"schema_version": 1, "file_count": 3, "files": []},
        user_messages=[],
    )

    provider = ConfiguredAgentModelProvider()
    strategy = provider.analyze_source(context)
    assert strategy["provider"] == "deterministic-dossier"

    obs_by_path = {
        obs["payload"]["relative_path"]: obs["call_id"]
        for obs in strategy["observations"]
        if isinstance(obs.get("payload"), dict) and "relative_path" in obs["payload"]
    }
    tsv_ref = obs_by_path["results.sage.tsv"]
    fasta_ref = obs_by_path["proteins.fasta"]
    log_ref = obs_by_path["notes.log"]

    calls: list[dict[str, object]] = []

    def fake_chat_json(**kwargs):
        calls.append(kwargs)
        # Verify single-shot prompt includes bounded previews so LLM can inspect value patterns.
        obs_views = kwargs["payload"]["research_observations"]
        tsv_view = next(item for item in obs_views if item["call_id"] == tsv_ref)
        assert "preview" in tsv_view["payload"]
        return {
            "schema_version": 3,
            "status": "READY",
            "analysis_category": "BOTTOM_UP",
            "source_profile": "sage-tsv",
            "binary_operation": "convert_declared_mapping_to_zp",
            "zp_conversion_plan": {
                "relative_source": "results.sage.tsv",
                "target_format_version": 3,
                "declarative_plan": {
                    "schema_version": 1,
                    "plan_id": "sage-single-shot",
                    "analysis_mode": "BOTTOM_UP",
                    "sources": [
                        {
                            "source_id": "psm",
                            "relative_path": "results.sage.tsv",
                            "role": "identifications",
                            "reader": "delimited",
                            "delimiter": "\t",
                            "required": True,
                            "required_fields": ["psm_id", "filename", "stripped_peptide", "scannr", "label"],
                        },
                        {
                            "source_id": "fasta",
                            "relative_path": "proteins.fasta",
                            "role": "protein_sequences",
                            "reader": "fasta",
                            "required": False,
                            "fasta_accession_rule": "uniprot_pipe_accession",
                            "accession_rule_evidence_refs": [fasta_ref],
                        },
                    ],
                    "field_mappings": [
                        {
                            "mapping_id": "id",
                            "source_id": "psm",
                            "source_field": "psm_id",
                            "target_entity": "identification",
                            "target_field": "source_id",
                            "value_kind": "string",
                            "transform": "identity",
                            "required": True,
                            "evidence_refs": [tsv_ref],
                        },
                        {
                            "mapping_id": "run",
                            "source_id": "psm",
                            "source_field": "filename",
                            "target_entity": "run",
                            "target_field": "name",
                            "value_kind": "string",
                            "transform": "identity",
                            "required": True,
                            "evidence_refs": [tsv_ref],
                        },
                        {
                            "mapping_id": "seq",
                            "source_id": "psm",
                            "source_field": "stripped_peptide",
                            "target_entity": "peptide",
                            "target_field": "sequence",
                            "value_kind": "string",
                            "transform": "identity",
                            "required": True,
                            "evidence_refs": [tsv_ref],
                        },
                        {
                            "mapping_id": "modseq",
                            "source_id": "psm",
                            "source_field": "peptide",
                            "target_entity": "identification",
                            "target_field": "modified_sequence",
                            "value_kind": "string",
                            "transform": "identity",
                            "required": False,
                            "evidence_refs": [tsv_ref],
                        },
                        {
                            "mapping_id": "scan",
                            "source_id": "psm",
                            "source_field": "scannr",
                            "target_entity": "identification",
                            "target_field": "scan_number",
                            "value_kind": "integer",
                            "transform": "extract_scan_number",
                            "required": False,
                            "evidence_refs": [tsv_ref],
                        },
                        {
                            "mapping_id": "decoy",
                            "source_id": "psm",
                            "source_field": "label",
                            "target_entity": "identification",
                            "target_field": "is_decoy",
                            "value_kind": "boolean",
                            "transform": "signed_label_is_decoy",
                            "required": False,
                            "evidence_refs": [tsv_ref],
                        },
                        {
                            "mapping_id": "prots",
                            "source_id": "psm",
                            "source_field": "proteins",
                            "target_entity": "identification",
                            "target_field": "protein_accessions",
                            "value_kind": "string",
                            "transform": "semicolon_split",
                            "required": False,
                            "evidence_refs": [tsv_ref],
                        },
                    ],
                    "asset_dispositions": [
                        {
                            "relative_path": "notes.log",
                            "disposition": "PROVENANCE_ONLY",
                            "reason": "Run log",
                            "evidence_refs": [log_ref],
                        }
                    ],
                    "requested_views": [
                        {"view_id": "bu_overview"},
                        {"view_id": "bu_peptides"},
                        {"view_id": "bu_proteins"},
                    ],
                },
            },
        }

    monkeypatch.setattr(model_provider, "_chat_json", fake_chat_json)
    candidate = provider.build_candidate(context, strategy)
    assert candidate.status == "READY"
    assert len(calls) == 1
    assert "extra_metric_a" in candidate.zp_conversion_plan.declarative_plan.unmapped_fields["psm"]

    preflight = preflight_mapping_plan(
        source_root=tmp_path,
        plan=candidate,
        allow_legacy_mapping=False,
        trusted_observations=_trusted_observations(strategy),
    )
    review = provider.review_candidate(context, strategy, candidate, preflight)
    assert review.status == "APPROVED"
    assert len(calls) == 1
