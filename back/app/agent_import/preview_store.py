"""Private PostgreSQL PREVIEW staging store and request-scoped visibility guard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine

from app.spectrum_memory import release_dataset


DDL = (
    """
    CREATE TABLE IF NOT EXISTS agent_case_previews (
        preview_id VARCHAR(36) PRIMARY KEY,
        case_id VARCHAR(36) NOT NULL REFERENCES agent_import_cases(case_id) ON DELETE CASCADE,
        context_revision INTEGER NOT NULL,
        dataset_id BIGINT NOT NULL,
        dataset_slug VARCHAR(160) NOT NULL,
        candidate_sha256 CHAR(64) NOT NULL,
        source_fingerprint CHAR(32) NOT NULL,
        lifecycle_state VARCHAR(24) NOT NULL DEFAULT 'ACTIVE',
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_agent_case_previews_case_state ON agent_case_previews(case_id, lifecycle_state)",
    "CREATE INDEX IF NOT EXISTS ix_agent_case_previews_dataset ON agent_case_previews(dataset_id)",
)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def ensure_dataset_visibility_schema(connection: Connection) -> None:
    """Idempotently add datasets.visibility when the datasets table exists."""
    inspector = inspect(connection)
    if not inspector.has_table("datasets"):
        return
    columns = {col["name"] for col in inspector.get_columns("datasets")}
    if connection.dialect.name == "postgresql":
        if "visibility" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE datasets ADD COLUMN IF NOT EXISTS visibility "
                    "VARCHAR(20) NOT NULL DEFAULT 'PUBLIC'"
                )
            )
        connection.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'ck_datasets_visibility'
                    ) THEN
                        ALTER TABLE datasets
                        ADD CONSTRAINT ck_datasets_visibility
                        CHECK (visibility IN ('PUBLIC', 'PREVIEW'));
                    END IF;
                END $$;
                """
            )
        )
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_datasets_visibility_slug "
                "ON datasets (visibility, slug)"
            )
        )
        return
    if "visibility" not in columns:
        connection.execute(
            text("ALTER TABLE datasets ADD COLUMN visibility VARCHAR(20) NOT NULL DEFAULT 'PUBLIC'")
        )


def record_active_preview_tx(
    connection: Connection,
    *,
    case_id: str,
    context_revision: int,
    dataset_id: int,
    dataset_slug: str,
    candidate_sha256: str,
    source_fingerprint: str,
    expires_hours: int = 24,
) -> dict[str, Any]:
    now = _now_utc()
    preview_id = str(uuid.uuid4())
    created_at = _iso_utc(now)
    expires_at = _iso_utc(now + timedelta(hours=expires_hours))
    connection.execute(
        text(
            """
            INSERT INTO agent_case_previews (
                preview_id, case_id, context_revision, dataset_id, dataset_slug,
                candidate_sha256, source_fingerprint, lifecycle_state, created_at, expires_at
            )
            VALUES (
                :preview_id, :case_id, :context_revision, :dataset_id, :dataset_slug,
                :candidate_sha256, :source_fingerprint, 'ACTIVE', :created_at, :expires_at
            )
            """
        ),
        {
            "preview_id": preview_id,
            "case_id": case_id,
            "context_revision": context_revision,
            "dataset_id": dataset_id,
            "dataset_slug": dataset_slug,
            "candidate_sha256": candidate_sha256.casefold(),
            "source_fingerprint": source_fingerprint.casefold(),
            "created_at": created_at,
            "expires_at": expires_at,
        },
    )
    return {
        "preview_id": preview_id,
        "case_id": case_id,
        "context_revision": context_revision,
        "dataset_id": dataset_id,
        "dataset_slug": dataset_slug,
        "candidate_sha256": candidate_sha256.casefold(),
        "source_fingerprint": source_fingerprint.casefold(),
        "lifecycle_state": "ACTIVE",
        "created_at": created_at,
        "expires_at": expires_at,
    }


def get_active_preview_tx(connection: Connection, case_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        text(
            """
            SELECT preview_id, case_id, context_revision, dataset_id, dataset_slug,
                   candidate_sha256, source_fingerprint, lifecycle_state, created_at, expires_at
            FROM agent_case_previews
            WHERE case_id = :case_id AND lifecycle_state = 'ACTIVE'
            ORDER BY created_at DESC
            LIMIT 1
            """
        ),
        {"case_id": case_id},
    ).mappings().first()
    if row is None:
        return None
    if str(row["expires_at"]) <= _iso_utc(_now_utc()):
        return None
    return dict(row)


def get_active_preview(engine: Engine, case_id: str) -> dict[str, Any] | None:
    with engine.connect() as connection:
        inspector = inspect(connection)
        if not inspector.has_table("agent_case_previews"):
            return None
        return get_active_preview_tx(connection, case_id)


def discard_case_previews_tx(connection: Connection, case_id: str) -> int:
    """Delete any ACTIVE private PREVIEW datasets belonging to this Case."""
    inspector = inspect(connection)
    if not inspector.has_table("agent_case_previews"):
        return 0
    rows = connection.execute(
        text(
            """
            SELECT preview_id, dataset_id
            FROM agent_case_previews
            WHERE case_id = :case_id AND lifecycle_state = 'ACTIVE'
            """
        ),
        {"case_id": case_id},
    ).mappings().all()
    if not rows:
        return 0
    has_datasets = inspector.has_table("datasets")
    for row in rows:
        dataset_id = int(row["dataset_id"])
        release_dataset(dataset_id)
        if has_datasets:
            connection.execute(
                text("DELETE FROM datasets WHERE dataset_id = :id AND visibility = 'PREVIEW'"),
                {"id": dataset_id},
            )
    connection.execute(
        text(
            """
            UPDATE agent_case_previews
            SET lifecycle_state = 'DISCARDED'
            WHERE case_id = :case_id AND lifecycle_state = 'ACTIVE'
            """
        ),
        {"case_id": case_id},
    )
    return len(rows)


def gc_expired_previews(engine: Engine) -> int:
    """Delete expired ACTIVE preview datasets so abandoned previews do not leak storage."""
    now_iso = _iso_utc(_now_utc())
    with engine.begin() as connection:
        inspector = inspect(connection)
        if not inspector.has_table("agent_case_previews"):
            return 0
        rows = connection.execute(
            text(
                """
                SELECT preview_id, dataset_id
                FROM agent_case_previews
                WHERE lifecycle_state = 'ACTIVE' AND expires_at <= :now
                """
            ),
            {"now": now_iso},
        ).mappings().all()
        if not rows:
            return 0
        has_datasets = inspector.has_table("datasets")
        for row in rows:
            dataset_id = int(row["dataset_id"])
            release_dataset(dataset_id)
            if has_datasets:
                connection.execute(
                    text("DELETE FROM datasets WHERE dataset_id = :id AND visibility = 'PREVIEW'"),
                    {"id": dataset_id},
                )
            connection.execute(
                text(
                    "UPDATE agent_case_previews SET lifecycle_state = 'EXPIRED' "
                    "WHERE preview_id = :preview_id"
                ),
                {"preview_id": row["preview_id"]},
            )
        return len(rows)


def authorize_preview_request(
    engine: Engine,
    *,
    case_id: str,
    slug: str | None = None,
    dataset_id: int | None = None,
    expected_version: int | None = None,
) -> tuple[int, str] | None:
    """Verify that a GET/HEAD request is allowed to read a Case's active PREVIEW dataset."""
    clean_case = (case_id or "").strip()
    if not clean_case or (slug is None and dataset_id is None):
        return None
    with engine.connect() as connection:
        inspector = inspect(connection)
        if not (inspector.has_table("agent_import_cases") and inspector.has_table("agent_case_previews")):
            return None
        case_row = connection.execute(
            text(
                """
                SELECT status, version, ever_published, dataset_id, candidate_zp_sha256
                FROM agent_import_cases
                WHERE case_id = :case_id
                """
            ),
            {"case_id": clean_case},
        ).mappings().first()
        if case_row is None:
            return None
        if (
            str(case_row["status"]) != "READY_FOR_REVIEW"
            or bool(case_row["ever_published"])
            or case_row["dataset_id"] is not None
        ):
            return None
        if expected_version is not None and int(case_row["version"]) != expected_version:
            return None
        preview = get_active_preview_tx(connection, clean_case)
        if preview is None:
            return None
        case_sha = str(case_row["candidate_zp_sha256"] or "").casefold()
        if not case_sha or str(preview["candidate_sha256"]).casefold() != case_sha:
            return None
        preview_dataset_id = int(preview["dataset_id"])
        preview_slug = str(preview["dataset_slug"])
        if slug is not None and slug != preview_slug:
            return None
        if dataset_id is not None and int(dataset_id) != preview_dataset_id:
            return None
        return preview_dataset_id, preview_slug
