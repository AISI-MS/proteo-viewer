"""Tests for signature-based recipe auto-match, renamed replay, and zero-LLM MCP replay."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, text

from app.agent_import.case_service import CaseService
from app.agent_import.contracts import AgentCandidatePlan
from app.agent_import.import_recipes import (
    SaveRecipe,
    build_recipe_strategy,
    match_recipe_by_signature,
    save_recipe,
)
from app.agent_import.migrations import ensure_agent_import_schema
from app.fingerprint import compute_dataset_metadata_fingerprint
from app.mcp_agent_import import submit_visualization_request_sync
from test_semantic_zp_projection import _plan


def _published_case(tmp_path: Path):
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'sig_cases.sqlite'}")
    ensure_agent_import_schema(engine)
    service = CaseService(engine)
    src = tmp_path / "run1"
    src.mkdir()
    (src / "results.tsv").write_text("id\trun\tsequence\tproteins\tintensity\na\tr1\tPEPTIDE\tP1\t10\n", encoding="utf-8")
    case = service.create_case(
        source_ref=str(src),
        dataset_fingerprint=compute_dataset_metadata_fingerprint(src).fingerprint,
        analysis_category="BOTTOM_UP",
        source_profile="Sage Custom",
        format_details=None,
    )
    cand = AgentCandidatePlan(
        schema_version=3,
        analysis_category="BOTTOM_UP",
        source_profile="Sage Custom",
        binary_operation="convert_declared_mapping_to_zp",
        zp_conversion_plan={"relative_source": "results.tsv", "declarative_plan": _plan(with_fasta=False)},
    )
    with engine.begin() as db:
        db.execute(
            text("UPDATE agent_import_cases SET status='SUCCESS',ever_published=1,dataset_id=1,candidate_payload=:plan WHERE case_id=:id"),
            {"id": case.case_id, "plan": cand.model_dump_json()},
        )
    return service, case


def test_signature_match_and_renamed_tabular_replay_zero_llm(tmp_path: Path, monkeypatch) -> None:
    service, parent = _published_case(tmp_path)
    recipe = save_recipe(service, parent.case_id, SaveRecipe(name="Sage Custom"))

    # Second run has a completely different filename, extra column, and auxiliary log file.
    run2 = tmp_path / "run2_renamed"
    run2.mkdir()
    (run2 / "cohort2_renamed_psms.tsv").write_text(
        "id\trun\tsequence\tproteins\tintensity\textra_new_col\nb\tr2\tANOTHER\tP2\t42\t99\n",
        encoding="utf-8",
    )
    (run2 / "run2_summary.log").write_text("done\n", encoding="utf-8")

    matched = match_recipe_by_signature(service, run2, analysis_category="AUTO")
    assert matched is not None
    assert matched["recipe_id"] == recipe["recipe_id"]

    # Dynamic rebinding rebinds renamed TSV, autofills extra_new_col into unmapped_fields,
    # auto-dispositions benign log, and passes deterministic preflight with 0 LLM calls.
    strategy = build_recipe_strategy(matched, run2)
    assert strategy["provider"] == "saved-import-recipe"
    plan = strategy["saved_candidate"]["zp_conversion_plan"]["declarative_plan"]
    assert plan["sources"][0]["relative_path"] == "cohort2_renamed_psms.tsv"
    assert "extra_new_col" in plan["unmapped_fields"][plan["sources"][0]["source_id"]]

    # Even with NO LLM API key configured, MCP submit_visualization_request matches by signature!
    from app import mcp_agent_import

    monkeypatch.setattr(mcp_agent_import, "get_case_service", lambda: service)
    monkeypatch.setattr(mcp_agent_import, "is_model_configured", lambda: False)
    monkeypatch.setattr(mcp_agent_import.settings, "mcp_agent_import_enabled", True)
    monkeypatch.setattr(mcp_agent_import.settings, "agent_import_enabled", True)
    monkeypatch.setattr(mcp_agent_import.settings, "import_path_must_be_under_data_root", False)

    resp = submit_visualization_request_sync(
        resolved_source=run2,
        public_base="http://127.0.0.1:7000",
        format_name="Unknown format",
    )
    assert resp["mode"] == "recipe"
    assert resp["reused_recipe"] is True
    assert resp["matched_by"] == "signature"


def test_signature_match_rejects_unrelated_table_and_ambiguous_multi_table(tmp_path: Path) -> None:
    service, parent = _published_case(tmp_path)
    save_recipe(service, parent.case_id, SaveRecipe(name="Sage Custom"))

    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    (unrelated / "other.tsv").write_text("col_a\tcol_b\n1\t2\n", encoding="utf-8")
    assert match_recipe_by_signature(service, unrelated) is None

    ambiguous = tmp_path / "ambiguous"
    ambiguous.mkdir()
    for name in ("part1.tsv", "part2.tsv"):
        (ambiguous / name).write_text("id\trun\tsequence\tproteins\tintensity\na\tr1\tPEP\tP1\t1\n", encoding="utf-8")
    assert match_recipe_by_signature(service, ambiguous) is None
