"""Async MCP adapter exposing live integrated formats, view catalog, and Agent Case requests."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from mcp.server.fastmcp.exceptions import ToolError

from app.agent_import.admission import admit_unknown_source_path
from app.agent_import.api import _analysis_category
from app.agent_import.case_service import CaseRecord, CaseService, get_case_service
from app.agent_import.errors import AgentImportError
from app.agent_import.import_recipes import (
    get_recipe_signature,
    get_recipe_tx,
    list_recipes,
    match_recipe_by_signature,
)
from app.agent_import.model_settings import is_model_configured
from app.core.config import settings
from app.dataset_capabilities.catalog import get_view_catalog

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
_MAX_GOAL_CHARS = 2000
_MAX_FORMAT_NAME_CHARS = 160

_STAGE_LABELS: dict[str, str] = {
    "CREATED": "queued",
    "ANALYZING": "analyzing_source",
    "STRATEGY_READY": "planning_mapping",
    "BUILDING": "reviewing_plan",
    "VERIFYING": "building_and_verifying",
    "READY_FOR_REVIEW": "ready_for_approval",
    "NEEDS_USER": "needs_clarification",
    "SUCCESS": "published",
    "FAILED": "failed",
    "STOPPING": "stopping",
    "STOPPED": "stopped",
}


def _tool_error(error_code: str, message: str, **extra: Any) -> ToolError:
    payload: dict[str, Any] = {"error_code": error_code, "message": message}
    payload.update(extra)
    return ToolError(json.dumps(payload, ensure_ascii=False))


def _progress_url(public_base: str, case_id: str) -> str:
    return f"{public_base.rstrip('/')}/agent-import-cases/{case_id}"


def _require_enabled() -> None:
    if not (settings.mcp_agent_import_enabled and settings.agent_import_enabled):
        raise _tool_error(
            "AGENT_IMPORT_MCP_DISABLED",
            "Async unknown-format visualization requests over MCP are disabled on this server.",
        )


def _validate_request_id(request_id: str) -> str:
    cleaned = request_id.strip()
    if not cleaned or ".." in cleaned or not _REQUEST_ID_RE.fullmatch(cleaned):
        raise _tool_error("INVALID_REQUEST_ID", f"Invalid visualization request_id: {request_id!r}.")
    return cleaned


def list_live_integrated_formats_sync() -> list[dict[str, Any]]:
    """Query currently published reusable import recipes so MCP sees new formats immediately."""
    if not settings.agent_import_enabled:
        return []
    try:
        service = get_case_service()
        rows = list_recipes(service)
        enriched: list[dict[str, Any]] = []
        with service.engine.connect() as db:
            for row in rows:
                full = get_recipe_tx(db, row["recipe_id"], row["version"])
                sig = get_recipe_signature(full)
                req_cols = sorted(
                    {
                        col
                        for src in sig.get("tabular_sources", [])
                        for col in src.get("required_columns", [])
                    }
                )
                enriched.append(
                    {
                        "recipe_id": str(row["recipe_id"]),
                        "name": str(row["name"]),
                        "analysis_category": str(row["analysis_category"]),
                        "display_category": str(row["display_category"]),
                        "version": int(row["version"]),
                        "required_columns": req_cols,
                        "companion_roles": [c.get("reader") for c in sig.get("companion_roles", []) if c.get("reader")],
                        "unlocked_views": list(sig.get("requested_views") or []),
                    }
                )
        return enriched
    except Exception:  # noqa: BLE001 - fail-open if agent tables are not initialized on minimal DB
        return []


def list_live_view_catalog_sync() -> list[dict[str, Any]]:
    """Return registered Viewer view specs so MCP clients see newly added views dynamically."""
    return [
        {
            "view_id": spec.view_id,
            "title": spec.title,
            "analysis_modes": list(spec.analysis_modes),
        }
        for spec in get_view_catalog()
    ]


def live_agent_capabilities_sync() -> dict[str, Any]:
    """Assemble live capability additions for viewer_status."""
    formats = list_live_integrated_formats_sync()
    views = list_live_view_catalog_sync()
    digest = hashlib.sha256(
        json.dumps({"formats": formats, "views": views}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "agent_import_mcp_enabled": bool(settings.mcp_agent_import_enabled and settings.agent_import_enabled),
        "model_configured": is_model_configured(),
        "integrated_formats": formats,
        "available_view_catalog": views,
        "catalog_revision": len(formats),
        "catalog_digest": digest,
    }


def _resolve_recipe(
    service: CaseService,
    *,
    source_root: Path,
    recipe_id: str | None,
    format_name: str,
    analysis_category: str,
) -> tuple[dict[str, Any] | None, str | None]:
    if recipe_id and recipe_id.strip():
        cleaned_id = _validate_request_id(recipe_id)
        with service.engine.connect() as db:
            return get_recipe_tx(db, cleaned_id), "recipe_id"
    needle = format_name.strip().casefold()
    if needle and needle != "unknown format":
        try:
            candidates = list_recipes(service)
        except Exception:  # noqa: BLE001 - fail-open to signature matching / normal Agent Case
            candidates = []
        for item in candidates:
            if str(item.get("name", "")).strip().casefold() != needle:
                continue
            recipe_cat = str(item.get("analysis_category") or "")
            if analysis_category != "AUTO" and recipe_cat and recipe_cat != analysis_category:
                continue
            with service.engine.connect() as db:
                return get_recipe_tx(db, item["recipe_id"], item["version"]), "format_name"
    try:
        matched = match_recipe_by_signature(service, source_root, analysis_category=analysis_category)
        if matched is not None:
            return matched, "signature"
    except Exception:  # noqa: BLE001 - fail-open to normal Agent Case if signature scan errors
        return None, None
    return None, None


def _extract_questions(service: CaseService, case: CaseRecord) -> list[str]:
    if case.status.value != "NEEDS_USER":
        return []
    messages = service.list_messages(case.case_id)
    for msg in reversed(messages):
        payload = msg.structured_payload or {}
        raw_questions = payload.get("questions")
        if isinstance(raw_questions, list) and raw_questions:
            return [str(q) for q in raw_questions if str(q).strip()]
    return []


def _summarize_verification(case: CaseRecord) -> dict[str, Any] | None:
    ver = case.verification_payload
    if not isinstance(ver, dict):
        return None
    summary: dict[str, Any] = {}
    for key in ("passed", "status", "failure_code", "summary", "entity_counts"):
        if key in ver:
            summary[key] = ver[key]
    staging = ver.get("viewer_staging")
    if isinstance(staging, dict) and isinstance(staging.get("business_checks"), dict):
        summary["business_checks"] = staging["business_checks"]
    return summary or None


def _status_message(case: CaseRecord, *, progress_url: str, dataset_url: str | None) -> str:
    st = case.status.value
    if st == "SUCCESS" and dataset_url:
        return f"Dataset published and ready at {dataset_url}."
    if st == "READY_FOR_REVIEW":
        return f"Ready for preview and approval: {progress_url}"
    if st == "NEEDS_USER":
        return f"Waiting for user input: {progress_url}"
    if st in {"FAILED", "STOPPED"}:
        ver = case.verification_payload or {}
        detail = ver.get("summary") or ver.get("failure_code") or st
        return f"Adaptation ended with {st}: {detail}"
    stage = _STAGE_LABELS.get(st, st.lower())
    return f"In progress ({stage}). View live progress: {progress_url}"


def submit_visualization_request_sync(
    *,
    resolved_source: Path,
    public_base: str,
    goal: str | None = None,
    data_type: str = "AUTO",
    format_name: str = "Unknown format",
    recipe_id: str | None = None,
) -> dict[str, Any]:
    """Create an async Agent Case (reusing a saved recipe when matched) and return its progress URL."""
    _require_enabled()
    cleaned_name = (format_name or "Unknown format").strip()[:_MAX_FORMAT_NAME_CHARS] or "Unknown format"
    cleaned_goal = goal.strip()[:_MAX_GOAL_CHARS] if isinstance(goal, str) and goal.strip() else None

    try:
        analysis_category = _analysis_category(data_type)
        admission = admit_unknown_source_path(str(resolved_source), enforce_policy=True)
        service = get_case_service()
        recipe, matched_by = _resolve_recipe(
            service,
            source_root=admission.source_root,
            recipe_id=recipe_id,
            format_name=cleaned_name,
            analysis_category=analysis_category,
        )
        if recipe is None and not is_model_configured():
            raise _tool_error(
                "MODEL_NOT_CONFIGURED",
                (
                    "No model API is configured in Proteo-Viewer for unknown-format adaptation. "
                    f"Configure Base URL, Model ID, and API Key at {public_base.rstrip('/')}/agent-import-cases."
                ),
                settings_url=f"{public_base.rstrip('/')}/agent-import-cases",
            )
        case = service.create_case(
            source_ref=str(admission.source_root),
            dataset_fingerprint=admission.dataset_fingerprint,
            analysis_category=recipe["analysis_category"] if recipe else analysis_category,
            source_profile=recipe["name"] if recipe else cleaned_name,
            format_details=cleaned_goal,
            delivery_policy="manual",
            owner_id="shared-workspace",
            import_recipe=recipe,
        )
    except AgentImportError as exc:
        raise _tool_error(exc.code, exc.message) from exc

    prog_url = _progress_url(public_base, case.case_id)
    mode = "recipe" if recipe is not None else "agent"
    return {
        "request_id": case.case_id,
        "case_id": case.case_id,
        "status": case.status.value,
        "stage": _STAGE_LABELS.get(case.status.value, case.status.value.lower()),
        "mode": mode,
        "reused_recipe": recipe is not None,
        "matched_by": matched_by,
        "progress_url": prog_url,
        "review_url": prog_url,
        "url": prog_url,
        "message": f"Visualization adaptation started ({mode}). Track progress and approve at {prog_url}.",
    }


def get_visualization_request_sync(
    *,
    request_id: str,
    public_base: str,
    dataset_url_fn: Any,
    views_for_slug_fn: Any,
) -> dict[str, Any]:
    """Read current status, stage, questions, verification summary, and progress/dataset links."""
    _require_enabled()
    cleaned_id = _validate_request_id(request_id)
    service = get_case_service()
    try:
        case = service.get_case(cleaned_id)
    except AgentImportError as exc:
        code = "REQUEST_NOT_FOUND" if exc.status_code == 404 else exc.code
        raise _tool_error(code, exc.message) from exc

    prog_url = _progress_url(public_base, case.case_id)
    slug = case.dataset_slug
    dataset_url: str | None = None
    views: list[dict[str, str]] = []
    if case.status.value == "SUCCESS" and slug:
        dataset_url = dataset_url_fn(public_base, slug)
        views = views_for_slug_fn(slug, public_base)

    phase = (case.progress_payload or {}).get("phase") if isinstance(case.progress_payload, dict) else None
    return {
        "request_id": case.case_id,
        "case_id": case.case_id,
        "status": case.status.value,
        "stage": _STAGE_LABELS.get(case.status.value, case.status.value.lower()),
        "phase": phase,
        "autonomous_attempt_used": case.autonomous_attempt_used,
        "questions": _extract_questions(service, case),
        "verification_summary": _summarize_verification(case),
        "progress_url": prog_url,
        "review_url": prog_url,
        "dataset_slug": slug,
        "dataset_url": dataset_url,
        "url": dataset_url or prog_url,
        "views": views,
        "message": _status_message(case, progress_url=prog_url, dataset_url=dataset_url),
    }
