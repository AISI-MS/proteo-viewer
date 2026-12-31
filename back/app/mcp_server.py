"""Streamable HTTP MCP server exposing four high-level semantic viewer tools."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.v1 import datasets as datasets_api
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.logging import get_logger
from app.dataset_capabilities import (
    DatasetCapabilityReport,
    ViewAvailability,
    ViewCapability,
)
from app.dataset_ingest_root import resolve_ingest_root
from app.fingerprint import compute_dataset_metadata_fingerprint
from app.import_types import ImportType
from app.mcp_agent_import import (
    get_visualization_request_sync,
    live_agent_capabilities_sync,
    submit_visualization_request_sync,
)
from app.schemas import DatasetOut
from app.services import import_jobs
from app.services.import_planner import ImportLayoutError, plan_zip_ingest
from app.services.import_selection import (
    ImportSelectionError,
    default_import_kind,
    validate_import_selection,
)

log = get_logger(__name__)

APP_VERSION = "0.1.0"
_DEFAULT_PUBLIC_BASE_URL = "http://127.0.0.1:7000"
_PUBLIC_BASE_URL_ENV_VARS: tuple[str, ...] = (
    "VIEWER_PUBLIC_BASE_URL",
    "VIEWER_TD_PUBLIC_BASE_URL",
    "PUBLIC_BASE_URL",
)
_SUPPORTED_IMPORT_TYPES: tuple[str, ...] = (
    ImportType.TD_RAW.value,
    ImportType.TD_MZML.value,
    ImportType.TD_TOPPIC_HTML.value,
    ImportType.TD_PRSM_BUNDLE.value,
    ImportType.TD_TOPPIC_NATIVE.value,
    ImportType.BU_DIA_NN.value,
    ImportType.BU_DIA_CLIP.value,
    ImportType.DDA_RAW.value,
)
_SLUG_MAX = 160
_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,160}$")
_ENTITY_ID_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,160}$")
_ID_PLACEHOLDER_RE = re.compile(r"\{[a-z_]*id\}")
_ENQUEUE_LOCK = threading.Lock()

_VIEW_ALIASES: dict[str, tuple[str, ...]] = {
    "overview": ("spectra", "td.proteoforms", "td.proteins", "bu.proteins", "bu.matches"),
    "spectra": ("spectra",),
    "proteins": ("td.proteins", "bu.proteins"),
    "proteoforms": ("td.proteoforms",),
    "prsms": ("td.prsms",),
    "peptides": ("bu.peptides",),
    "matches": ("bu.matches", "td.prsms"),
    "coverage": ("bu.protein_coverage",),
    "protein_coverage": ("bu.protein_coverage",),
    "fragments": ("fragment_annotation",),
    "fragment_annotation": ("fragment_annotation",),
    "quantification": ("quantification",),
    "chromatogram": ("chromatogram",),
}


def _tool_error(error_code: str, message: str, **extra: Any) -> ToolError:
    """Build a structured JSON ToolError so MCP clients receive isError=True plus machine-readable detail."""
    payload: dict[str, Any] = {"error_code": error_code, "message": message}
    payload.update(extra)
    return ToolError(json.dumps(payload, ensure_ascii=False))


def _has_valid_url_parts(cleaned: str) -> bool:
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    if port is not None and not 0 < port <= 65535:
        return False
    return parsed.username is None and parsed.password is None


def _is_valid_http_base_url(value: str) -> bool:
    cleaned = value.strip()
    if not cleaned or "?" in cleaned or "#" in cleaned:
        return False
    if any(not ch.isprintable() or ch.isspace() for ch in cleaned):
        return False
    return _has_valid_url_parts(cleaned)


def resolve_public_base_url() -> str:
    """Resolve the browser-facing base URL from explicit env vars, CORS origins, or default."""
    for env_key in _PUBLIC_BASE_URL_ENV_VARS:
        candidate = os.environ.get(env_key, "").strip()
        if candidate and _is_valid_http_base_url(candidate):
            return candidate.rstrip("/")
    for origin in settings.cors_origin_list:
        if _is_valid_http_base_url(origin):
            return origin.rstrip("/")
    return _DEFAULT_PUBLIC_BASE_URL


def _format_host_for_url(host: str) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _transport_security_settings() -> TransportSecuritySettings:
    """Allow loopback plus configured CORS/public hosts while keeping DNS rebinding checks active."""
    allowed_hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    allowed_origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    candidates = [*settings.cors_origin_list, resolve_public_base_url()]
    for raw in candidates:
        if not _is_valid_http_base_url(raw):
            continue
        parsed = urlparse(raw)
        host = parsed.hostname or ""
        if not host:
            continue
        formatted_host = _format_host_for_url(host)
        scheme = parsed.scheme.lower()
        for entry in (f"{formatted_host}:*", formatted_host):
            if entry not in allowed_hosts:
                allowed_hosts.append(entry)
        for entry in (f"{scheme}://{formatted_host}:*", f"{scheme}://{formatted_host}"):
            if entry not in allowed_origins:
                allowed_origins.append(entry)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )


def _dataset_url(public_base: str, slug: str) -> str:
    return f"{public_base.rstrip('/')}/datasets/{slug}"


def _slug_for_path(path: Path) -> str:
    digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
    stem = re.sub(r"[^a-z0-9]+", "-", path.name.lower()).strip("-")
    max_stem = _SLUG_MAX - len(digest) - 1
    truncated = stem[:max_stem].rstrip("-")
    return f"{truncated}-{digest}" if truncated else f"dataset-{digest}"


def _validate_slug(slug: str) -> str:
    cleaned = slug.strip()
    if not cleaned or ".." in cleaned or not _SLUG_RE.fullmatch(cleaned):
        raise _tool_error("INVALID_SLUG", f"Invalid dataset slug: {slug!r}.")
    return cleaned


def _validate_entity_id(entity_id: str | None) -> str | None:
    if entity_id is None:
        return None
    cleaned = entity_id.strip()
    if not cleaned or ".." in cleaned or not _ENTITY_ID_RE.fullmatch(cleaned):
        raise _tool_error("INVALID_ENTITY_ID", f"Invalid entity_id: {entity_id!r}.")
    return cleaned


def _check_under_data_root(candidate: Path) -> None:
    if not settings.import_path_must_be_under_data_root:
        return
    data_root = settings.resolved_data_root.resolve()
    resolved_candidate = candidate.resolve(strict=False)
    if not resolved_candidate.is_relative_to(data_root):
        raise _tool_error(
            "PATH_OUTSIDE_DATA_ROOT",
            f"source_path must reside inside configured DATA_ROOT ({data_root}).",
        )


def _validate_source_path(source_path: str) -> Path:
    raw = source_path.strip()
    if not raw or "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise _tool_error("INVALID_SOURCE_PATH", "source_path must be a non-empty path without control characters.")
    if ".." in Path(raw).parts or ".." in raw.replace("\\", "/").split("/"):
        raise _tool_error("PATH_TRAVERSAL", f"Path traversal segments ('..') are not allowed: {raw!r}.")

    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise _tool_error(
            "RELATIVE_PATH_NOT_ALLOWED",
            f"source_path must be an absolute path: {raw!r}.",
        )
    _check_under_data_root(candidate)
    if not candidate.exists():
        raise _tool_error(
            "SOURCE_PATH_UNREACHABLE",
            (
                f"Local source_path does not exist on the Proteo-Viewer host: {raw}. "
                "If Proteo-Viewer runs on a remote host without shared disk access, "
                "upload the dataset archive via the Proteo-Viewer upload endpoint instead."
            ),
        )
    if not candidate.is_dir():
        raise _tool_error("SOURCE_PATH_NOT_DIRECTORY", f"source_path must be a directory: {raw}.")

    resolved = candidate.resolve()
    # Re-check after symlink resolution so symlinks cannot escape DATA_ROOT.
    _check_under_data_root(resolved)
    return resolved


def _parse_import_type(import_type: str | None) -> ImportType | None:
    if import_type is None or not import_type.strip():
        return None
    raw = import_type.strip()
    try:
        parsed = ImportType(raw)
    except ValueError as exc:
        raise _tool_error(
            "INVALID_IMPORT_TYPE",
            f"Unsupported import_type {raw!r}. Supported values: {', '.join(_SUPPORTED_IMPORT_TYPES)}.",
        ) from exc
    if parsed is ImportType.AGENT_UNKNOWN:
        raise _tool_error(
            "INVALID_IMPORT_TYPE",
            "AGENT_UNKNOWN is handled by the agent-import workflow, not direct path import.",
        )
    return parsed


def _default_cutoff(dataset: DatasetOut) -> str | None:
    for cutoff in dataset.cutoffs:
        if cutoff.kind:
            return cutoff.kind
    return None


def _fill_route(route: str, slug: str, cutoff: str | None, entity_id: str | None) -> str | None:
    path = route.replace("{slug}", slug)
    if "{cutoff}" in path:
        if not cutoff:
            return None
        path = path.replace("{cutoff}", cutoff)
    slot = _ID_PLACEHOLDER_RE.search(path)
    if slot:
        if not entity_id:
            return None
        return path.replace(slot.group(0), entity_id)
    if entity_id:
        return f"{path.rstrip('/')}/{entity_id}"
    return path


def _advisory_td_cutoff_has_data(dataset: DatasetOut, view_id: str) -> bool:
    if dataset.analysis_mode != "TOP_DOWN" or not dataset.cutoffs:
        return False
    field_map = {
        "td.proteins": "protein_count",
        "td.proteoforms": "proteoform_count",
        "td.prsms": "prsm_count",
    }
    attr = field_map.get(view_id)
    if attr is None:
        return False
    return any(int(getattr(cutoff, attr, 0) or 0) > 0 for cutoff in dataset.cutoffs)


def _collect_available_views(
    dataset: DatasetOut,
    report: DatasetCapabilityReport,
) -> list[ViewCapability]:
    usable: list[ViewCapability] = []
    for item in report.views:
        if item.availability in (ViewAvailability.AVAILABLE, ViewAvailability.PARTIAL):
            usable.append(item)
            continue
        # Legacy datasets lack explicit has_proteoforms/has_prsms flags; allow TD views backed by cutoff rows.
        if (
            report.enforcement == "ADVISORY"
            and item.reason_code == "REQUIREMENT_AMBIGUOUS"
            and _advisory_td_cutoff_has_data(dataset, item.view_id)
        ):
            usable.append(item)
    return usable


def _views_payload(
    dataset: DatasetOut,
    report: DatasetCapabilityReport,
    public_base: str,
) -> list[dict[str, str]]:
    cutoff = _default_cutoff(dataset)
    base = public_base.rstrip("/")
    views: list[dict[str, str]] = []
    for item in _collect_available_views(dataset, report):
        filled = _fill_route(item.route, dataset.slug, cutoff, None)
        if filled is None:
            continue
        views.append(
            {
                "view": item.view_id,
                "title": item.title,
                "url": f"{base}/{filled.lstrip('/')}",
            }
        )
    return views


def _views_payload_for_slug_sync(slug: str, public_base: str) -> list[dict[str, str]]:
    with SessionLocal() as session:
        try:
            dataset = datasets_api.get_dataset_detail(slug, session)
            report = datasets_api.get_dataset_capability_report(slug, session)
        except HTTPException:
            return []
    return _views_payload(dataset, report, public_base)


def _matches_dataset_query(dataset: DatasetOut, needle: str) -> bool:
    haystack = " ".join(
        str(value)
        for value in (
            dataset.slug,
            dataset.name,
            dataset.description,
            dataset.source_software,
            dataset.dataset_mode,
            dataset.analysis_mode,
        )
        if value
    ).lower()
    return needle in haystack


def _list_datasets_sync(limit: int, query: str | None, public_base: str) -> dict[str, Any]:
    clamped = max(1, min(100, int(limit)))
    needle = (query or "").strip().lower()
    with SessionLocal() as session:
        all_datasets = datasets_api.list_datasets(session)
    filtered = [ds for ds in all_datasets if not needle or _matches_dataset_query(ds, needle)]
    items = [
        {
            "slug": ds.slug,
            "name": ds.name,
            "import_type": ds.source_software or ds.dataset_mode,
            "created_at": ds.created_at.isoformat() if ds.created_at else None,
            "url": _dataset_url(public_base, ds.slug),
        }
        for ds in filtered[:clamped]
    ]
    return {"datasets": items, "total": len(filtered)}


def _select_view(requested: str, available: list[ViewCapability]) -> ViewCapability:
    by_id = {item.view_id: item for item in available}
    normalized = requested.strip().lower()
    if normalized in by_id:
        return by_id[normalized]
    for candidate in _VIEW_ALIASES.get(normalized, ()):
        if candidate in by_id:
            return by_id[candidate]
    available_ids = [item.view_id for item in available]
    raise _tool_error(
        "VIEW_NOT_AVAILABLE",
        f"View {requested!r} is not available for this dataset. Available views: {available_ids}.",
        available_views=available_ids,
    )


def _resolve_dataset_link_sync(
    slug: str,
    view: str,
    entity_id: str | None,
    public_base: str,
) -> dict[str, Any]:
    with SessionLocal() as session:
        try:
            dataset = datasets_api.get_dataset_detail(slug, session)
            report = datasets_api.get_dataset_capability_report(slug, session)
        except HTTPException as exc:
            if exc.status_code == 404:
                raise _tool_error("DATASET_NOT_FOUND", f"Dataset not found: {slug}.") from exc
            raise _tool_error("DATASET_CAPABILITY_ERROR", str(exc.detail)) from exc

    available = _collect_available_views(dataset, report)
    available_ids = [item.view_id for item in available]
    chosen = _select_view(view, available)
    filled = _fill_route(chosen.route, slug, _default_cutoff(dataset), entity_id)
    if filled is None:
        if _ID_PLACEHOLDER_RE.search(chosen.route) and not entity_id:
            raise _tool_error(
                "ENTITY_ID_REQUIRED",
                f"View {chosen.view_id!r} requires entity_id to construct a deep link.",
                available_views=available_ids,
            )
        raise _tool_error(
            "ROUTE_NOT_RESOLVABLE",
            f"View {chosen.view_id!r} cannot be resolved for dataset {slug!r} (missing cutoff).",
            available_views=available_ids,
        )

    return {
        "slug": slug,
        "view": chosen.view_id,
        "url": f"{public_base.rstrip('/')}/{filled.lstrip('/')}",
        "available_views": available_ids,
    }


def _find_existing_dataset_by_slug(slug: str, source_paths: set[str]) -> DatasetOut | None:
    with SessionLocal() as session:
        try:
            existing = datasets_api.get_dataset_detail(slug, session)
        except HTTPException:
            return None
    if existing.source_path and str(Path(existing.source_path).resolve(strict=False)) in source_paths:
        return existing
    return None


def _already_exists_payload(
    slug: str,
    display_name: str,
    public_base: str,
) -> dict[str, Any]:
    return {
        "slug": slug,
        "job_id": None,
        "status": "already_exists",
        "url": _dataset_url(public_base, slug),
        "views": _views_payload_for_slug_sync(slug, public_base),
        "message": f"Dataset already imported as '{slug}' ({display_name}).",
    }


def _prepare_or_enqueue_import_sync(
    resolved: Path,
    selected_type: ImportType | None,
    public_base: str,
) -> tuple[dict[str, Any] | None, import_jobs.ImportJob | None, str]:
    try:
        ingest_root = resolve_ingest_root(resolved)
        _check_under_data_root(ingest_root)
        plan = plan_zip_ingest(ingest_root)
        if selected_type is not None:
            validate_import_selection(selected_type, ingest_root, plan)
    except (ImportLayoutError, ImportSelectionError, ValueError, OSError) as exc:
        raise _tool_error("INVALID_DATASET_LAYOUT", str(exc)) from exc

    fp = compute_dataset_metadata_fingerprint(ingest_root)
    if fp.file_count == 0:
        raise _tool_error("EMPTY_SOURCE_DIR", "No countable files found under source_path; import rejected.")

    import_kind = selected_type.value if selected_type is not None else default_import_kind(plan)
    dup = import_jobs.find_dataset_with_fingerprint(fp.fingerprint, import_kind)
    if dup is not None:
        return _already_exists_payload(dup.slug, dup.dataset_name, public_base), None, dup.slug

    slug = _slug_for_path(resolved)
    existing = _find_existing_dataset_by_slug(slug, {str(resolved), str(ingest_root.resolve())})
    if existing is not None:
        return _already_exists_payload(existing.slug, existing.name, public_base), None, existing.slug

    # Serialize in-process active-job lookup and enqueue to avoid duplicate concurrent jobs for the same slug.
    with _ENQUEUE_LOCK:
        active_job = import_jobs.get_active_job_for_slug(slug)
        if active_job is not None:
            return None, active_job, active_job.dataset_slug or slug

        job = import_jobs.enqueue_path_import(
            slug=slug,
            name=resolved.name or slug,
            description=None,
            source_path=str(resolved),
            import_type=selected_type.value if selected_type is not None else None,
        )
    return None, job, slug


async def _poll_import_job(
    job_id: str,
    slug: str,
    timeout_s: int,
    public_base: str,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_status = "queued"
    poll_interval = 0.25
    while True:
        job = await asyncio.to_thread(import_jobs.get_job, job_id)
        if job is None:
            raise _tool_error("IMPORT_JOB_NOT_FOUND", f"Import job {job_id} was not found.")
        last_status = job.status
        if job.status == "success":
            final_slug = job.dataset_slug or slug
            views = await asyncio.to_thread(_views_payload_for_slug_sync, final_slug, public_base)
            return {
                "slug": final_slug,
                "job_id": job.job_id,
                "status": "success",
                "url": _dataset_url(public_base, final_slug),
                "views": views,
                "message": job.message or "Import finished.",
            }
        if job.status == "failed":
            raise _tool_error("IMPORT_FAILED", job.error or job.message or "Import job failed.", job_id=job.job_id)
        if time.monotonic() >= deadline:
            return {
                "slug": slug,
                "job_id": job_id,
                "status": "timeout",
                "url": _dataset_url(public_base, slug),
                "views": [],
                "message": f"Import job still {last_status} after {timeout_s}s.",
            }
        await asyncio.sleep(poll_interval)
        poll_interval = min(1.0, poll_interval * 1.5)


async def _tool_viewer_status() -> dict[str, Any]:
    live_caps = await asyncio.to_thread(live_agent_capabilities_sync)
    return {
        "status": "ok",
        "version": APP_VERSION,
        "public_base_url": resolve_public_base_url(),
        "supported_import_types": list(_SUPPORTED_IMPORT_TYPES),
        **live_caps,
    }


async def _tool_list_datasets(limit: int = 20, query: str | None = None) -> dict[str, Any]:
    return await asyncio.to_thread(_list_datasets_sync, limit, query, resolve_public_base_url())


async def _tool_import_dataset(
    source_path: str,
    import_type: str | None = None,
    wait: bool = True,
    timeout_s: int = 120,
) -> dict[str, Any]:
    resolved = await asyncio.to_thread(_validate_source_path, source_path)
    selected_type = _parse_import_type(import_type)
    public_base = resolve_public_base_url()
    existing_payload, job, slug = await asyncio.to_thread(
        _prepare_or_enqueue_import_sync,
        resolved,
        selected_type,
        public_base,
    )
    if existing_payload is not None:
        return existing_payload
    if job is None:
        raise _tool_error("IMPORT_ENQUEUE_FAILED", f"Failed to enqueue import job for slug {slug!r}.")
    if not wait:
        job_status = job.status or "queued"
        default_message = "Import job queued." if job_status == "queued" else f"Import job {job_status}."
        return {
            "slug": slug,
            "job_id": job.job_id,
            "status": job_status,
            "url": _dataset_url(public_base, slug),
            "views": [],
            "message": job.message or default_message,
        }
    clamped_timeout = max(1, min(600, int(timeout_s)))
    return await _poll_import_job(job.job_id, slug, clamped_timeout, public_base)


async def _tool_get_dataset_link(
    slug: str,
    view: str = "proteoforms",
    entity_id: str | None = None,
) -> dict[str, Any]:
    cleaned_slug = _validate_slug(slug)
    cleaned_entity = _validate_entity_id(entity_id)
    return await asyncio.to_thread(
        _resolve_dataset_link_sync,
        cleaned_slug,
        view,
        cleaned_entity,
        resolve_public_base_url(),
    )


async def _tool_submit_visualization_request(
    source_path: str,
    goal: str | None = None,
    data_type: str = "AUTO",
    format_name: str = "Unknown format",
    recipe_id: str | None = None,
) -> dict[str, Any]:
    resolved = await asyncio.to_thread(_validate_source_path, source_path)
    return await asyncio.to_thread(
        submit_visualization_request_sync,
        resolved_source=resolved,
        public_base=resolve_public_base_url(),
        goal=goal,
        data_type=data_type,
        format_name=format_name,
        recipe_id=recipe_id,
    )


async def _tool_get_visualization_request(request_id: str) -> dict[str, Any]:
    return await asyncio.to_thread(
        get_visualization_request_sync,
        request_id=request_id,
        public_base=resolve_public_base_url(),
        dataset_url_fn=_dataset_url,
        views_for_slug_fn=_views_payload_for_slug_sync,
    )


def create_mcp_server() -> FastMCP:
    """Create the FastMCP instance exposing the 4 core tools plus opt-in async adaptation tools."""
    agent_import_active = bool(settings.mcp_agent_import_enabled and settings.agent_import_enabled)
    instructions = (
        "Proteo-Viewer MCP server. Use viewer_status to inspect health and supported import types, "
        "list_datasets to browse imported datasets, import_dataset to import a known-format local directory, "
        "and get_dataset_link to generate validated deep links."
    )
    if agent_import_active:
        instructions += (
            " For unknown or custom proteomics result formats not accepted by import_dataset, "
            "call submit_visualization_request (async, returns review_url) and poll with "
            "get_visualization_request; publication requires human approval at review_url."
        )
    server = FastMCP(
        name="proteo-viewer",
        instructions=instructions,
        streamable_http_path="/",
        stateless_http=True,
        transport_security=_transport_security_settings(),
    )
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
    idempotent_write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True)
    async_submit = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)
    server.add_tool(
        _tool_viewer_status,
        name="viewer_status",
        description="Return Proteo-Viewer health status, version, public browser URL, and supported import types.",
        annotations=read_only,
    )
    server.add_tool(
        _tool_list_datasets,
        name="list_datasets",
        description="List imported Proteo-Viewer datasets with optional search query and limit (1..100).",
        annotations=read_only,
    )
    server.add_tool(
        _tool_import_dataset,
        name="import_dataset",
        description=(
            "Idempotently import a local proteomics result directory into Proteo-Viewer and return "
            "its dataset slug, status, browser URL, and available views."
        ),
        annotations=idempotent_write,
    )
    server.add_tool(
        _tool_get_dataset_link,
        name="get_dataset_link",
        description=(
            "Validate a dataset slug and requested view against its capability report and return "
            "the exact browser deep link."
        ),
        annotations=read_only,
    )
    if agent_import_active:
        server.add_tool(
            _tool_submit_visualization_request,
            name="submit_visualization_request",
            description=(
                "Asynchronously submit an unknown-format or custom proteomics result directory for "
                "AI-assisted visualization adaptation (Agent Case). Returns request_id and review_url "
                "immediately without blocking; final dataset publication requires user approval at review_url."
            ),
            annotations=async_submit,
        )
        server.add_tool(
            _tool_get_visualization_request,
            name="get_visualization_request",
            description=(
                "Check the status, clarification questions, verification summary, review_url, and "
                "published dataset_url/views for an async visualization request."
            ),
            annotations=read_only,
        )
    @server.resource("viewer://formats", name="formats", description="Live catalog of built-in and Agent-integrated visualization formats.", mime_type="application/json")
    async def _resource_formats() -> str:
        status = await _tool_viewer_status()
        return json.dumps(
            {
                "supported_import_types": status["supported_import_types"],
                "integrated_formats": status.get("integrated_formats", []),
                "available_view_catalog": status.get("available_view_catalog", []),
                "catalog_revision": status.get("catalog_revision", 0),
                "catalog_digest": status.get("catalog_digest", ""),
            },
            ensure_ascii=False,
        )

    return server


class McpHttpApplication:
    """ASGI wrapper supporting clean restart across multiple FastAPI lifespans."""

    def __init__(self) -> None:
        self._server: FastMCP = create_mcp_server()
        self._asgi_app: ASGIApp = self._server.streamable_http_app()
        self._consumed: bool = False

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        """Run the active Streamable HTTP session manager for one FastAPI lifespan cycle."""
        if self._consumed:
            # StreamableHTTPSessionManager.run() is single-use per instance.
            self._server = create_mcp_server()
            self._asgi_app = self._server.streamable_http_app()
        self._consumed = True
        async with self._server.session_manager.run():
            yield

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._asgi_app(scope, receive, send)


def create_mcp_http_app() -> McpHttpApplication:
    """Build a fresh mountable Streamable HTTP MCP ASGI application."""
    return McpHttpApplication()


mcp_http_app = create_mcp_http_app()
