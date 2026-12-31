"""Tests for private PREVIEW dataset visibility, cleanup, and atomic approval."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.agent_import.case_service import CaseService
from app.agent_import.errors import AgentImportError
from app.agent_import.migrations import ensure_agent_import_schema
from app.agent_import.preview_store import (
    authorize_preview_request,
    discard_case_previews_tx,
    gc_expired_previews,
    get_active_preview,
    record_active_preview_tx,
)
from app.api.v1.universal_compat import require_dataset, require_visible_dataset_id
from app.agent_import.binary_executor import BinaryExecutionResult


def _setup_sqlite_db(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'preview_test.sqlite'}", future=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE datasets (
                    dataset_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dataset_name TEXT NOT NULL,
                    slug TEXT NOT NULL UNIQUE,
                    analysis_mode TEXT NOT NULL,
                    source_software TEXT NOT NULL,
                    source_root TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'READY',
                    description TEXT,
                    capabilities TEXT NOT NULL DEFAULT '{}',
                    extra_metadata TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT '2026-01-01T00:00:00Z',
                    source_dataset_fingerprint TEXT,
                    source_import_kind TEXT NOT NULL DEFAULT 'AGENT_ZP'
                )
                """
            )
        )
    ensure_agent_import_schema(engine)
    return engine


def _create_ready_case_with_preview(engine, tmp_path: Path) -> tuple[CaseService, str, int, str]:
    service = CaseService(engine=engine)
    src = tmp_path / "source"
    src.mkdir(exist_ok=True)
    (src / "sample.tsv").write_text("id\tseq\n1\tPEPTIDE\n", encoding="utf-8")
    case = service.create_case(
        source_ref=str(src),
        dataset_fingerprint="a" * 32,
        analysis_category="BOTTOM_UP",
        source_profile="sage-demo",
        format_details=None,
    )
    service.start_analysis(case.case_id)
    service.save_strategy(case.case_id, {"decision": "BLUEPRINT_READY", "provider": "deterministic-dossier"})
    from app.agent_import.contracts import AgentCandidatePlan, AgentPlanReview

    plan = AgentCandidatePlan.model_validate(
        {
            "schema_version": 1,
            "status": "READY",
            "analysis_category": "BOTTOM_UP",
            "source_profile": "sage-demo",
            "binary_operation": "register_existing_zp",
            "zp_conversion_plan": {"relative_source": "sample.zp", "target_format_version": 3},
        }
    )
    service.save_candidate(case.case_id, plan)
    service.save_review(case.case_id, AgentPlanReview(status="APPROVED", evidence=["ok"]))
    service.start_verification(case.case_id)
    zp_file = tmp_path / "candidate.zp"
    zp_file.write_bytes(b"fake-zp")
    sha = "b" * 64
    service.record_ready(
        case.case_id,
        BinaryExecutionResult(
            zp_path=zp_file,
            output_sha256=sha,
            format_version=3,
            validation_mode="deep",
            validation_certificate_path=None,
            source_fingerprint="a" * 32,
            semantic_verification={},
        ),
    )
    preview_slug = f"agent-preview-{case.case_id[:8]}-r1-abcdef"
    with engine.begin() as conn:
        dataset_id = conn.execute(
            text(
                """
                INSERT INTO datasets (
                    dataset_name, slug, analysis_mode, source_software, source_root,
                    status, visibility, source_dataset_fingerprint, source_import_kind
                )
                VALUES (
                    'Sage Demo', :slug, 'BOTTOM_UP', 'Agent-ZP', :root,
                    'READY', 'PREVIEW', NULL, 'AGENT_ZP'
                )
                RETURNING dataset_id
                """
            ),
            {"slug": preview_slug, "root": str(tmp_path)},
        ).scalar_one()
        record_active_preview_tx(
            conn,
            case_id=case.case_id,
            context_revision=1,
            dataset_id=int(dataset_id),
            dataset_slug=preview_slug,
            candidate_sha256=sha,
            source_fingerprint="a" * 32,
        )
    return service, case.case_id, int(dataset_id), preview_slug


def test_preview_dataset_hidden_from_public_reads_and_allowed_only_with_valid_grant(tmp_path: Path) -> None:
    engine = _setup_sqlite_db(tmp_path)
    service, case_id, dataset_id, preview_slug = _create_ready_case_with_preview(engine, tmp_path)
    case = service.get_case(case_id)
    assert case.dataset_id is None
    assert case.ever_published is False

    # Public session (no preview grant) MUST NOT see PREVIEW dataset by slug or numeric ID.
    with Session(engine) as session:
        with pytest.raises(HTTPException) as slug_err:
            require_dataset(session, preview_slug)
        assert slug_err.value.status_code == 404

        with pytest.raises(HTTPException) as id_err:
            require_visible_dataset_id(session, dataset_id)
        assert id_err.value.status_code == 404

    # Authorization checks fail-closed on wrong slug / wrong version / wrong ID.
    assert authorize_preview_request(engine, case_id=case_id, slug="other-slug") is None
    assert authorize_preview_request(engine, case_id=case_id, dataset_id=dataset_id + 999) is None
    assert authorize_preview_request(engine, case_id=case_id, slug=preview_slug, expected_version=case.version + 1) is None

    # Valid authorization returns exact (dataset_id, preview_slug).
    grant = authorize_preview_request(engine, case_id=case_id, slug=preview_slug, expected_version=case.version)
    assert grant == (dataset_id, preview_slug)

    # Session with grant can read the preview dataset by both slug and numeric ID.
    with Session(engine) as session:
        session.info["allowed_preview_dataset_id"] = grant[0]
        session.info["allowed_preview_dataset_slug"] = grant[1]
        ds = require_dataset(session, preview_slug)
        assert int(ds["dataset_id"]) == dataset_id
        require_visible_dataset_id(session, dataset_id)


def test_rework_discards_preview_dataset_and_detaches_recipe_binding(tmp_path: Path) -> None:
    engine = _setup_sqlite_db(tmp_path)
    service, case_id, dataset_id, _preview_slug = _create_ready_case_with_preview(engine, tmp_path)
    case = service.get_case(case_id)

    # Bind a recipe to this Case to verify rework detaches it.
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO agent_import_recipes VALUES ('r1','Sage','BOTTOM_UP','BOTTOM_UP',1,'2026-01-01T00:00:00Z')")
        )
        conn.execute(
            text(
                "INSERT INTO agent_import_recipe_versions "
                "(recipe_id,version,parent_case_id,maintenance_task_id,candidate_json,candidate_sha256,created_at) "
                "VALUES ('r1',1,:cid,NULL,'{}','abc','2026-01-01T00:00:00Z')"
            ),
            {"cid": case_id},
        )
        conn.execute(
            text("INSERT INTO agent_case_recipes VALUES (:cid,'r1',1)"),
            {"cid": case_id},
        )

    reworked = service.request_rework(case_id, feedback="Fix decoy column mapping", expected_version=case.version)
    assert reworked.status.value == "ANALYZING"
    assert get_active_preview(engine, case_id) is None

    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1 FROM datasets WHERE dataset_id = :id"), {"id": dataset_id}).first() is None
        assert conn.execute(text("SELECT 1 FROM agent_case_recipes WHERE case_id = :cid"), {"cid": case_id}).first() is None


def test_stop_and_expiry_gc_discard_preview_datasets(tmp_path: Path) -> None:
    engine = _setup_sqlite_db(tmp_path)
    service, case_id, dataset_id, _preview_slug = _create_ready_case_with_preview(engine, tmp_path)
    service.request_stop(case_id)
    assert get_active_preview(engine, case_id) is None
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1 FROM datasets WHERE dataset_id = :id"), {"id": dataset_id}).first() is None

    # Create a second preview and expire it to verify GC.
    _svc2, case_id2, dataset_id2, _slug2 = _create_ready_case_with_preview(engine, tmp_path)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE agent_case_previews SET expires_at = '2000-01-01T00:00:00Z' WHERE case_id = :cid"),
            {"cid": case_id2},
        )
    assert get_active_preview(engine, case_id2) is None
    assert gc_expired_previews(engine) == 1
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1 FROM datasets WHERE dataset_id = :id"), {"id": dataset_id2}).first() is None
