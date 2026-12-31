"""Deterministic zero-LLM source dossier and unmapped-field autofill."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from app.agent_import.execution_control import checkpoint
from app.agent_import.research_tools import _GENERIC_INSPECTION_LIMITS, _sanitize_json
from app.agent_import.source_code import SourceSnapshot, canonical_bytes, digest_bytes
from app.agent_import.zp_capabilities import build_zp_capabilities
from app.declarative_ingest.contracts import DeclarativeSource
from app.declarative_ingest.preflight import _physical_fields, _resolve_source
from app.source_inspection import InspectorRegistry, InventoryService
from app.source_inspection.preview import preview_file
from app.source_inspection.registered import registered_contract

_MAX_INSPECTED_FILES = 24
_TABULAR_SUFFIXES = frozenset({".tsv", ".csv", ".txt", ".parquet", ".jsonl", ".ndjson"})
_COMPANION_SUFFIXES = frozenset({".mzml", ".fasta", ".fa"})
_METADATA_SUFFIXES = frozenset({".json", ".xml", ".yaml", ".yml"})


def build_deterministic_dossier(
    *,
    source_root: str | Path,
    analysis_category: str,
    requested_source_profile: str,
    format_details: str | None,
    user_messages: list[str],
    source_snapshot: SourceSnapshot | None = None,
) -> dict[str, Any]:
    """Inspect a Case source root deterministically without calling an LLM."""
    del format_details, user_messages
    root = Path(source_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("source_root must be a directory")

    inventory = InventoryService(root)
    inventory_files: list[str] = []
    first_page_payload: dict[str, Any] | None = None
    cursor: str | None = None
    while True:
        checkpoint()
        page = inventory.list_files(limit=200, cursor=cursor)
        page_dict = {
            **page.model_dump(mode="json"),
            "requested_limit": 200,
            "effective_limit": 200,
            "file_content_returned_to_model": False,
        }
        if first_page_payload is None:
            first_page_payload = page_dict
        inventory_files.extend(item.relative_path for item in page.items)
        cursor = page.next_cursor
        if cursor is None:
            break

    observations: list[dict[str, Any]] = []
    if first_page_payload is not None:
        observations.append(
            _observation_record(
                call_id="det-inventory-1",
                tool_name="list_source_inventory",
                payload=first_page_payload,
            )
        )

    capabilities_payload = build_zp_capabilities(include_legacy_mapping_adapters=False)
    observations.append(
        _observation_record(
            call_id="det-capabilities-1",
            tool_name="inspect_viewer_capabilities",
            payload=capabilities_payload,
        )
    )

    ordered_paths = _prioritize_files(inventory_files)[:_MAX_INSPECTED_FILES]
    registry = InspectorRegistry.default()
    tabular_files: list[str] = []
    mzml_files: list[str] = []
    fasta_files: list[str] = []
    other_files: list[str] = []

    for index, relative_path in enumerate(ordered_paths, 1):
        checkpoint()
        payload = _inspect_one_file(root, registry, relative_path)
        observations.append(
            _observation_record(
                call_id=f"det-file-{index}",
                tool_name="inspect_source_file",
                payload=payload,
            )
        )
        suffix = Path(relative_path).suffix.casefold()
        if suffix in _TABULAR_SUFFIXES:
            tabular_files.append(relative_path)
        elif suffix == ".mzml":
            mzml_files.append(relative_path)
        elif suffix in {".fasta", ".fa"}:
            fasta_files.append(relative_path)
        else:
            other_files.append(relative_path)

    effective_category = _resolve_analysis_category(
        analysis_category,
        tabular_files=tabular_files,
        mzml_files=mzml_files,
    )
    blueprint = {
        "schema_version": 1,
        "source_profile": requested_source_profile,
        "analysis_category": effective_category,
        "total_file_count": len(inventory_files),
        "inspected_file_count": len(ordered_paths),
        "truncated_inventory": len(inventory_files) > len(ordered_paths),
        "tabular_files": tabular_files,
        "mzml_files": mzml_files,
        "fasta_files": fasta_files,
        "other_files": other_files,
    }
    return {
        "schema_version": 3,
        "decision": "BLUEPRINT_READY",
        "provider": "deterministic-dossier",
        "analysis_category": effective_category,
        "proposed_source_profile": requested_source_profile,
        "blueprint": blueprint,
        "observations": observations,
        "source_snapshot": (
            {"sha256": source_snapshot.identity, "files": source_snapshot.manifest}
            if source_snapshot
            else None
        ),
    }


def autofill_unmapped_fields(raw_candidate: Any, source_root: str | Path) -> Any:
    """Fill unaccounted physical columns into declarative_plan.unmapped_fields.

    Preserves strict validation of asset_dispositions, required_fields, units,
    join_rules, acquisition_mode, and any nonexistent column explicitly written
    by the model in unmapped_fields.
    """
    if not isinstance(raw_candidate, dict):
        return raw_candidate
    if raw_candidate.get("binary_operation") != "convert_declared_mapping_to_zp":
        return raw_candidate
    conversion = raw_candidate.get("zp_conversion_plan")
    if not isinstance(conversion, dict):
        return raw_candidate
    plan = conversion.get("declarative_plan")
    if not isinstance(plan, dict):
        return raw_candidate
    sources = plan.get("sources")
    if not isinstance(sources, list):
        return raw_candidate

    try:
        root = Path(source_root).expanduser().resolve(strict=True)
    except OSError:
        return raw_candidate
    if not root.is_dir():
        return raw_candidate

    updated = deepcopy(raw_candidate)
    updated_plan = updated["zp_conversion_plan"]["declarative_plan"]
    raw_unmapped = updated_plan.get("unmapped_fields")
    unmapped: dict[str, list[str]] = (
        {str(k): list(v) for k, v in raw_unmapped.items() if isinstance(v, list)}
        if isinstance(raw_unmapped, dict)
        else {}
    )
    field_mappings = updated_plan.get("field_mappings")
    join_rules = updated_plan.get("join_rules")
    mappings_list = field_mappings if isinstance(field_mappings, list) else []
    joins_list = join_rules if isinstance(join_rules, list) else []

    for raw_source in updated_plan["sources"]:
        if not isinstance(raw_source, dict):
            continue
        reader = raw_source.get("reader")
        source_id = raw_source.get("source_id")
        if reader not in {"delimited", "jsonl", "parquet"} or not isinstance(source_id, str) or not source_id.strip():
            continue
        try:
            source_model = DeclarativeSource.model_validate(raw_source)
            path = _resolve_source(root, source_model)
            physical = _physical_fields(path, source_model)
        except Exception:  # noqa: BLE001 - let strict schema/preflight report invalid source specs
            continue
        mapped = {
            str(item.get("source_field"))
            for item in mappings_list
            if isinstance(item, dict) and item.get("source_id") == source_id and isinstance(item.get("source_field"), str)
        }
        joined = {
            str(field)
            for item in joins_list
            if isinstance(item, dict)
            for candidate_source, field in (
                (item.get("left_source_id"), item.get("left_field")),
                (item.get("right_source_id"), item.get("right_field")),
            )
            if candidate_source == source_id and isinstance(field, str)
        }
        accounted = mapped | joined
        existing = [
            str(col)
            for col in unmapped.get(source_id, [])
            if isinstance(col, str) and col not in accounted
        ]
        existing_set = set(existing)
        missing = [col for col in physical if col not in accounted and col not in existing_set]
        combined = existing + missing
        if combined:
            unmapped[source_id] = combined
        else:
            unmapped.pop(source_id, None)

    updated_plan["unmapped_fields"] = unmapped
    return updated


def _prioritize_files(paths: list[str]) -> list[str]:
    def sort_key(rel: str) -> tuple[int, str]:
        suffix = Path(rel).suffix.casefold()
        if suffix in _TABULAR_SUFFIXES:
            rank = 0
        elif suffix in _COMPANION_SUFFIXES:
            rank = 1
        elif suffix in _METADATA_SUFFIXES:
            rank = 2
        else:
            rank = 3
        return (rank, rel)

    return sorted(paths, key=sort_key)


def _inspect_one_file(root: Path, registry: InspectorRegistry, relative_path: str) -> dict[str, Any]:
    limits = _GENERIC_INSPECTION_LIMITS.model_copy(update={"max_fields": 256})
    observation = registry.inspect(root, relative_path, limits=limits)
    result = observation.model_dump(mode="json")
    resolved = root.joinpath(*Path(relative_path).parts).resolve(strict=True)
    contract = registered_contract(root, resolved)
    if contract is not None:
        result["facts"].update(contract)
    suffix = Path(relative_path).suffix.casefold()
    if suffix in _TABULAR_SUFFIXES:
        preview = preview_file(resolved, row_offset=0, field_offset=0, field_limit=32)
        preview["records"] = _sanitize_json(preview.get("records", [])[:5], depth=0)
        result["preview"] = {"relative_path": relative_path, **preview}
    hash_payload = {
        **result,
        "hashes": {k: v for k, v in result["hashes"].items() if k != "observation_sha256"},
    }
    result["hashes"]["observation_sha256"] = digest_bytes(canonical_bytes(hash_payload))
    return result


def _observation_record(*, call_id: str, tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "call_id": call_id,
        "tool_name": tool_name,
        "status": "ok",
        "payload": payload,
        "result_sha256": digest_bytes(canonical_bytes(payload)),
    }


def _resolve_analysis_category(
    requested: str,
    *,
    tabular_files: list[str],
    mzml_files: list[str],
) -> str:
    if requested != "AUTO":
        return requested
    if tabular_files:
        return "BOTTOM_UP"
    if mzml_files:
        return "SPECTRA_ONLY"
    return "BOTTOM_UP"
