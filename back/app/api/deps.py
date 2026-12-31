"""Shared FastAPI dependencies.

Only ``get_db`` is used by the v1 routes; the ORM-based ``get_dataset`` /
``get_cutoff`` helpers were removed together with the legacy ORM models since
the API now reads from the universal 7-table schema directly via ``text()``.
Slug / cutoff validation lives in :mod:`app.api.v1.universal_compat`.
"""

from __future__ import annotations

from sqlalchemy.orm import Session
from fastapi import Request, Response, HTTPException

from app.core.db import get_session


def get_db(request: Request = None, response: Response = None) -> Session:  # type: ignore[return-value]
    from app.core.config import settings
    from app.core.db import engine
    slug = request.path_params.get("slug") if request is not None else None
    raw_dataset_id = request.path_params.get("dataset_id") if request is not None else None
    dataset_id_param: int | None = None
    if raw_dataset_id is not None:
        try:
            dataset_id_param = int(raw_dataset_id)
        except (TypeError, ValueError):
            dataset_id_param = None
    preview_grant: tuple[int, str] | None = None
    if request is not None and request.method in {"GET", "HEAD"}:
        preview_case_id = request.headers.get("x-agent-preview-case")
        if preview_case_id:
            from app.agent_import.preview_store import authorize_preview_request
            raw_ver = request.headers.get("x-agent-preview-version")
            expected_ver = int(raw_ver) if raw_ver and raw_ver.isdigit() else None
            preview_grant = authorize_preview_request(
                engine,
                case_id=preview_case_id,
                slug=str(slug) if slug is not None else None,
                dataset_id=dataset_id_param,
                expected_version=expected_ver,
            )
            if preview_grant is not None and response is not None:
                response.headers["Cache-Control"] = "private, no-store"
                response.headers["X-Agent-Preview"] = "true"
    if settings.agent_revision_reads_enabled and request is not None and not slug and dataset_id_param is not None and preview_grant is None:
        from sqlalchemy import text
        with engine.connect() as db:
            slug = db.execute(
                text("SELECT slug FROM datasets WHERE dataset_id=:id AND visibility = 'PUBLIC'"),
                {"id": dataset_id_param},
            ).scalar()
    if settings.agent_revision_reads_enabled and slug and preview_grant is None:
        from app.agent_import.maintenance_publication import revision_store
        from app.agent_import.errors import AgentImportError
        store = revision_store(engine)
        try:
            revision = store.resolve(slug, request.headers.get("x-viewer-revision"))
            if revision and request.method not in {"GET", "HEAD"}:
                raise HTTPException(409, detail={"code": "REVISION_WRITE_REQUIRES_CANDIDATE", "message": "Published revisions are immutable; prepare a new candidate."})
            if response is not None:
                response.headers["X-Viewer-Revision"] = revision or "legacy"
                response.headers["Cache-Control"] = "private, no-store"
            if revision:
                with store.projection(revision) as session:
                    yield session
                return
        except AgentImportError as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
    for session in get_session():
        if preview_grant is not None:
            session.info["allowed_preview_dataset_id"] = preview_grant[0]
            session.info["allowed_preview_dataset_slug"] = preview_grant[1]
        yield session
