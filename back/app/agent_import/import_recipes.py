"""Versioned default-import recipes, derived only from published data plans."""
from copy import deepcopy
import csv
import json
from pathlib import Path
import uuid

import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import inspect, text

from .contracts import AgentCandidatePlan, AgentPlanReview
from .errors import AgentImportError
from .source_code import canonical_bytes, digest_bytes
from .import_categories import DEFAULT_CATEGORIES, resolve_category


DDL = (
    """CREATE TABLE IF NOT EXISTS agent_import_recipes (
        recipe_id TEXT PRIMARY KEY, name TEXT NOT NULL, analysis_category TEXT NOT NULL,
        display_category TEXT NOT NULL, active_version INTEGER NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS agent_import_recipe_versions (
        recipe_id TEXT NOT NULL REFERENCES agent_import_recipes(recipe_id), version INTEGER NOT NULL,
        parent_case_id TEXT NOT NULL REFERENCES agent_import_cases(case_id), maintenance_task_id TEXT NULL,
        candidate_json TEXT NOT NULL, candidate_sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
        signature_json TEXT NULL,
        PRIMARY KEY(recipe_id,version))""",
    """CREATE TABLE IF NOT EXISTS agent_case_recipes (
        case_id TEXT PRIMARY KEY REFERENCES agent_import_cases(case_id),
        recipe_id TEXT NOT NULL, version INTEGER NOT NULL,
        FOREIGN KEY(recipe_id,version) REFERENCES agent_import_recipe_versions(recipe_id,version))""",
)

_MIN_SIGNATURE_COLUMNS = 3
_AUXILIARY_PROVENANCE_SKIP_SUFFIXES = frozenset({".tsv", ".csv", ".parquet", ".jsonl", ".ndjson", ".mzml", ".fasta", ".fa", ".zp"})


def ensure_recipe_signature_column(connection) -> None:
    cols = {c["name"] for c in inspect(connection).get_columns("agent_import_recipe_versions")}
    if "signature_json" not in cols:
        connection.execute(text("ALTER TABLE agent_import_recipe_versions ADD COLUMN signature_json TEXT NULL"))


def extract_recipe_signature(plan: AgentCandidatePlan) -> dict:
    """Derive a path-independent structural signature for deterministic signature matching."""
    declarative = plan.zp_conversion_plan.declarative_plan if plan.zp_conversion_plan else None
    if declarative is None:
        return {"schema_version": 1, "tabular_sources": [], "companion_roles": [], "requested_views": []}
    tabular_sources = []
    companion_roles = []
    for source in declarative.sources:
        if source.reader in {"delimited", "jsonl", "parquet"}:
            mapped_cols = {
                m.source_field for m in declarative.field_mappings if m.source_id == source.source_id
            }
            joined_cols = {
                field
                for j in declarative.join_rules
                for sid, field in ((j.left_source_id, j.left_field), (j.right_source_id, j.right_field))
                if sid == source.source_id
            }
            req_cols = sorted(set(source.required_fields) | mapped_cols | joined_cols)
            tabular_sources.append({
                "source_id": source.source_id,
                "role": source.role,
                "reader": source.reader,
                "delimiter": source.delimiter,
                "required": bool(source.required),
                "required_columns": req_cols,
            })
        else:
            companion_roles.append({
                "source_id": source.source_id,
                "role": source.role,
                "reader": source.reader,
                "required": bool(source.required),
            })
    return {
        "schema_version": 1,
        "analysis_mode": declarative.analysis_mode,
        "acquisition_mode": declarative.acquisition_mode,
        "tabular_sources": tabular_sources,
        "companion_roles": companion_roles,
        "requested_views": [v.view_id for v in declarative.requested_views],
    }


def get_recipe_signature(recipe: dict) -> dict:
    raw = recipe.get("signature_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    if isinstance(raw, dict):
        return raw
    try:
        candidate = AgentCandidatePlan.model_validate(json.loads(recipe["candidate_json"]))
        return extract_recipe_signature(candidate)
    except Exception:  # noqa: BLE001 - handle minimal fixture rows without full declarative plan
        return {"schema_version": 1, "tabular_sources": [], "companion_roles": [], "requested_views": []}


class SaveRecipe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    recipe_id: str | None = None
    expected_version: int | None = Field(default=None, ge=1)
    maintenance_task_id: str | None = None
    category_id: str | None = None
    new_category_name: str | None = Field(default=None, min_length=1, max_length=80)
    create_new: bool = False


class UpdateRecipeMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=160)
    category_id: str | None = None
    new_category_name: str | None = Field(default=None, min_length=1, max_length=80)
    expected_version: int = Field(ge=1)
    expected_name: str
    expected_category_id: str


def _ready_plan(payload):
    plan = AgentCandidatePlan.model_validate(payload)
    if plan.status != "READY" or plan.zp_conversion_plan.declarative_plan is None:
        raise AgentImportError("IMPORT_RECIPE_UNSUPPORTED", "This delivery has no reusable declarative import plan.", status_code=409)
    return plan


def _published_plan(db, case, maintenance_task_id=None):
    if not case.ever_published or case.dataset_id is None:
        raise AgentImportError("IMPORT_RECIPE_REQUIRES_DELIVERY", "Save a default import after its dataset has been published.", status_code=409)
    payload = case.candidate_payload
    selected_task_id = maintenance_task_id
    if selected_task_id is None:
        selected_task_id = db.execute(text("""SELECT t.task_id FROM agent_maintenance_tasks t
            JOIN dataset_revision_heads h ON h.active_revision_id=t.published_revision_id AND h.dataset_id=t.dataset_id
            WHERE t.parent_case_id=:case AND t.state='PUBLISHED'"""), {"case": case.case_id}).scalar()
    if selected_task_id:
        task = db.execute(text("SELECT * FROM agent_maintenance_tasks WHERE task_id=:id AND parent_case_id=:case AND state='PUBLISHED'"),
                          {"id": selected_task_id, "case": case.case_id}).mappings().first()
        if task is None:
            raise AgentImportError("IMPORT_RECIPE_REQUIRES_DELIVERY", "The repair must be published before updating a default import.", status_code=409)
        payload = json.loads(task["candidate_json"])
    return _ready_plan(payload), selected_task_id


def _related_ids(db, case_id):
    return list(db.execute(text("""SELECT DISTINCT r.recipe_id FROM agent_import_recipes r
        JOIN agent_import_recipe_versions v ON v.recipe_id=r.recipe_id
        WHERE v.parent_case_id=:case OR r.recipe_id IN
          (SELECT recipe_id FROM agent_case_recipes WHERE case_id=:case)
        ORDER BY r.recipe_id"""), {"case": case_id}).scalars())


def _suggestion(db, plan):
    acquisition = plan.zp_conversion_plan.declarative_plan.acquisition_mode
    effective_mode = plan.physical_analysis_mode or plan.analysis_category
    category_id = "DDA" if acquisition == "dda" else effective_mode
    name = DEFAULT_CATEGORIES.get(category_id, "Spectra Only" if category_id == "SPECTRA_ONLY" else category_id)
    row = db.execute(text("""SELECT category_id,name FROM agent_import_categories WHERE category_id=:id OR name_key=:key
        ORDER BY CASE WHEN category_id=:id THEN 0 ELSE 1 END, category_id"""),
                     {"id": category_id, "key": name.casefold()}).mappings().first()
    physical_name = {"TOP_DOWN": "Top-Down", "BOTTOM_UP": "Bottom-Up", "SPECTRA_ONLY": "spectra-only"}.get(effective_mode, effective_mode)
    reason = f"The approved Agent plan identifies {physical_name} data"
    reason += f" with {acquisition.upper()} acquisition." if acquisition else "."
    return {"category_id": row["category_id"] if row else None, "name": row["name"] if row else name,
            "source": "agent_candidate_plan", "reason": reason}


def recipe_options(service, case_id, maintenance_task_id=None):
    case = service.get_case(case_id)
    with service.engine.connect() as db:
        plan, _ = _published_plan(db, case, maintenance_task_id)
        return {"suggestion": _suggestion(db, plan),
                "related_recipe_ids": _related_ids(db, case_id)}


def update_recipe_metadata(service, recipe_id, body):
    name = body.name.strip()
    if not name:
        raise AgentImportError("IMPORT_RECIPE_NAME_REQUIRED", "Enter an import format name.", status_code=422)
    with service.engine.begin() as db:
        get_recipe_tx(db, recipe_id)
        category = resolve_category(db, body.category_id, body.new_category_name)
        changed = db.execute(text("""UPDATE agent_import_recipes SET name=:name,display_category=:category
            WHERE recipe_id=:id AND active_version=:base AND name=:old_name AND display_category=:old_category"""),
            {"id": recipe_id, "name": name, "category": category["category_id"], "base": body.expected_version,
             "old_name": body.expected_name, "old_category": body.expected_category_id})
        if changed.rowcount != 1:
            raise AgentImportError("IMPORT_RECIPE_CONFLICT", "The format changed. Reload before editing.", status_code=409)
        return get_recipe_tx(db, recipe_id)


def save_recipe_tx(db, case, body):
    from .case_service import _now
    name = body.name.strip()
    if not name:
        raise AgentImportError("IMPORT_RECIPE_NAME_REQUIRED", "Enter an import format name.", status_code=422)
    if body.create_new and body.recipe_id:
        raise AgentImportError("IMPORT_RECIPE_INVALID", "Choose update or save as new format.", status_code=422)
    case_id = case.case_id
    if db.dialect.name == "postgresql":
        # Two tabs saving the same delivery must observe each other's first save.
        db.execute(text("SELECT case_id FROM agent_import_cases WHERE case_id=:id FOR UPDATE"), {"id": case_id})
    plan, selected_task_id = _published_plan(db, case, body.maintenance_task_id)
    encoded = plan.model_dump_json()
    digest = digest_bytes(canonical_bytes(plan.model_dump(mode="json")))
    recipe_id = body.recipe_id
    if not recipe_id and not body.create_new:
        related = _related_ids(db, case_id)
        if len(related) > 1:
            raise AgentImportError("IMPORT_RECIPE_SELECTION_REQUIRED", "Select the existing format to update, or explicitly save as new.", status_code=409)
        recipe_id = related[0] if related else None
    prior = get_recipe_tx(db, recipe_id) if recipe_id else None
    if body.category_id or body.new_category_name is not None:
        display = resolve_category(db, body.category_id, body.new_category_name)["category_id"]
    elif prior:
        display = prior["display_category"]
    else:
        suggested = _suggestion(db, plan)
        display = resolve_category(db, suggested["category_id"], None if suggested["category_id"] else suggested["name"])["category_id"]
    if prior:
        if prior["analysis_category"] != plan.analysis_category:
            raise AgentImportError("IMPORT_RECIPE_CONFLICT", "The saved format has a different category.", status_code=409)
        base = body.expected_version if body.expected_version is not None else prior["active_version"]
        plan_changed = prior["candidate_sha256"] != digest
        version = prior["active_version"] + int(plan_changed)
        changed = db.execute(text("""UPDATE agent_import_recipes SET active_version=:version,name=:name,display_category=:display
            WHERE recipe_id=:id AND active_version=:base AND name=:old_name AND display_category=:old_category"""),
            {"version": version, "name": name, "display": display, "id": recipe_id, "base": base,
             "old_name": prior["name"], "old_category": prior["display_category"]})
        if changed.rowcount != 1:
            raise AgentImportError("IMPORT_RECIPE_CONFLICT", "The default import changed; reload its current version.", status_code=409)
        if not plan_changed:
            return get_recipe_tx(db, recipe_id)
    else:
        # Repeated explicit copies with identical metadata/plan are idempotent.
        prior_id = db.execute(text("""SELECT r.recipe_id FROM agent_import_recipes r
            JOIN agent_import_recipe_versions v ON v.recipe_id=r.recipe_id AND v.version=r.active_version
            WHERE r.name=:name AND r.display_category=:display AND v.parent_case_id=:case AND v.candidate_sha256=:sha"""),
            {"name": name, "display": display, "case": case_id, "sha": digest}).scalar()
        if prior_id:
            return get_recipe_tx(db, prior_id)
        recipe_id = str(uuid.uuid4())
        version = 1
        db.execute(text("INSERT INTO agent_import_recipes VALUES (:id,:name,:category,:display,1,:now)"),
                   {"id": recipe_id, "name": name, "category": plan.analysis_category, "display": display, "now": _now()})
    signature_json = json.dumps(extract_recipe_signature(plan), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    db.execute(
        text(
            """INSERT INTO agent_import_recipe_versions
            (recipe_id,version,parent_case_id,maintenance_task_id,candidate_json,candidate_sha256,created_at,signature_json)
            VALUES (:id,:version,:case,:task,:candidate,:sha,:now,:sig)"""
        ),
        {"id": recipe_id, "version": version, "case": case_id, "task": selected_task_id,
         "candidate": encoded, "sha": digest, "now": _now(), "sig": signature_json},
    )
    return get_recipe_tx(db, recipe_id)


def save_recipe(service, case_id, body):
    case = service.get_case(case_id)
    with service.engine.begin() as db:
        return save_recipe_tx(db, case, body)


def detach_case_recipe_tx(db, case_id: str) -> None:
    """Clear any saved-recipe binding on rework so fresh LLM adaptation runs."""
    db.execute(text("DELETE FROM agent_case_recipes WHERE case_id = :id"), {"id": case_id})


def get_recipe_tx(db, recipe_id, version=None):
    row = db.execute(text("""SELECT r.*,v.version,v.parent_case_id,v.maintenance_task_id,v.candidate_json,v.candidate_sha256,v.signature_json
        FROM agent_import_recipes r JOIN agent_import_recipe_versions v ON v.recipe_id=r.recipe_id
        WHERE r.recipe_id=:id AND v.version=COALESCE(:version,r.active_version)"""), {"id": recipe_id, "version": version}).mappings().first()
    if row is None:
        raise AgentImportError("IMPORT_RECIPE_NOT_FOUND", "Saved import format not found.", status_code=404)
    return dict(row)


def _read_tabular_columns_fast(path: Path, reader: str, delimiter: str | None) -> set[str] | None:
    try:
        if reader == "delimited":
            if path.suffix.casefold() not in {".tsv", ".csv", ".txt"}:
                return None
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                header = next(csv.reader(stream, delimiter=delimiter or "\t"), None)
            if not header or len(header) < 2 or any(not h for h in header):
                return None
            return set(header)
        if reader == "parquet":
            if path.suffix.casefold() != ".parquet":
                return None
            return set(pq.ParquetFile(path).schema_arrow.names)
        if reader == "jsonl":
            if path.suffix.casefold() not in {".jsonl", ".ndjson"}:
                return None
            with path.open("r", encoding="utf-8-sig") as stream:
                for line in stream:
                    if line.strip():
                        obj = json.loads(line)
                        return set(obj.keys()) if isinstance(obj, dict) else None
    except (OSError, UnicodeError, csv.Error, ValueError, json.JSONDecodeError):
        return None
    return None


def _list_inventory_files(root: Path) -> list[str]:
    from app.source_inspection import InventoryService

    inventory = InventoryService(root)
    files: list[str] = []
    cursor = None
    while True:
        page = inventory.list_files(limit=1000, cursor=cursor)
        files.extend(item.relative_path for item in page.items)
        cursor = page.next_cursor
        if cursor is None:
            return files


def match_recipe_by_signature(service, source_root: str | Path, analysis_category: str = "AUTO") -> dict | None:
    """Match a saved recipe structurally by multi-column headers and companion roles.

    Fail-closed: requires >=3 discriminating columns per required tabular source,
    unique file binding per required role, and rejects ambiguous ties.
    """
    root = Path(source_root).resolve(strict=True)
    files = _list_inventory_files(root)
    if not files:
        return None
    mzml_files = [f for f in files if Path(f).suffix.casefold() == ".mzml"]
    fasta_files = [f for f in files if Path(f).suffix.casefold() in {".fasta", ".fa"}]
    candidate_tabular = [
        f for f in files if Path(f).suffix.casefold() in {".tsv", ".csv", ".txt", ".parquet", ".jsonl", ".ndjson"}
    ][:32]
    column_cache: dict[tuple[str, str, str | None], set[str] | None] = {}

    def columns_for(rel: str, reader: str, delim: str | None) -> set[str] | None:
        key = (rel, reader, delim)
        if key not in column_cache:
            column_cache[key] = _read_tabular_columns_fast(root / rel, reader, delim)
        return column_cache[key]

    with service.engine.connect() as db:
        ids = db.execute(text("SELECT recipe_id FROM agent_import_recipes ORDER BY recipe_id")).scalars().all()
        recipes = [get_recipe_tx(db, item) for item in ids]

    scored: list[tuple[int, dict]] = []
    for recipe in recipes:
        if analysis_category != "AUTO" and recipe["analysis_category"] != analysis_category:
            continue
        sig = get_recipe_signature(recipe)
        req_tabular = [s for s in sig.get("tabular_sources", []) if s.get("required", True)]
        if not req_tabular:
            continue
        # Companion checks for required mzml/fasta roles.
        companions_ok = True
        for comp in sig.get("companion_roles", []):
            if not comp.get("required", False):
                continue
            if comp.get("reader") == "mzml" and len(mzml_files) != 1:
                companions_ok = False
                break
            if comp.get("reader") == "fasta" and len(fasta_files) != 1:
                companions_ok = False
                break
        if not companions_ok:
            continue
        used_files: set[str] = set()
        total_req_cols = 0
        matched_all = True
        for spec in req_tabular:
            req_cols = set(spec.get("required_columns") or [])
            if len(req_cols) < _MIN_SIGNATURE_COLUMNS:
                matched_all = False
                break
            matches = [
                rel for rel in candidate_tabular
                if rel not in used_files
                and (cols := columns_for(rel, spec["reader"], spec.get("delimiter"))) is not None
                and req_cols.issubset(cols)
            ]
            if len(matches) != 1:
                matched_all = False
                break
            used_files.add(matches[0])
            total_req_cols += len(req_cols)
        if matched_all:
            scored.append((total_req_cols, recipe))

    if not scored:
        return None
    scored.sort(key=lambda pair: pair[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def recipe_out(row):
    return {key: row[key] for key in ("recipe_id", "name", "analysis_category", "display_category", "version", "parent_case_id")}


def list_recipes(service):
    with service.engine.connect() as db:
        ids = db.execute(text("SELECT recipe_id FROM agent_import_recipes ORDER BY display_category,name,recipe_id")).scalars().all()
        return [recipe_out(get_recipe_tx(db, item)) for item in ids]


def bound_recipe(service, case_id):
    with service.engine.connect() as db:
        bound = db.execute(text("SELECT recipe_id,version FROM agent_case_recipes WHERE case_id=:id"), {"id": case_id}).mappings().first()
        return get_recipe_tx(db, bound["recipe_id"], bound["version"]) if bound else None


def build_recipe_strategy(recipe, source_root):
    """Inspect this source afresh; never reuse another dataset's observations."""
    from .research_tools import AgentResearchToolbox
    from .mapping_preflight import preflight_mapping_plan
    from .workflow import _trusted_observations
    from app.source_inspection import InventoryService

    candidate = deepcopy(json.loads(recipe["candidate_json"]))
    if digest_bytes(canonical_bytes(candidate)) != recipe["candidate_sha256"]:
        raise AgentImportError("IMPORT_RECIPE_CHANGED", "Saved import plan changed.", status_code=409)
    plan = candidate["zp_conversion_plan"]["declarative_plan"]
    root = Path(source_root).resolve(strict=True)
    files = _list_inventory_files(root)
    renamed = {}
    claimed_files: set[str] = set()
    for source in plan["sources"]:
        old = source["relative_path"]
        if (root / old).is_file():
            claimed_files.add(old)
            continue
        if source["reader"] in {"mzml", "fasta"}:
            suffixes = {".mzml"} if source["reader"] == "mzml" else {".fasta", ".fa"}
            matches = [path for path in files if path not in claimed_files and Path(path).suffix.casefold() in suffixes]
            if len(matches) == 1:
                source["relative_path"] = renamed[old] = matches[0]
                claimed_files.add(matches[0])
        elif source["reader"] in {"delimited", "jsonl", "parquet"}:
            sid = source["source_id"]
            mapped_cols = {m["source_field"] for m in plan["field_mappings"] if m["source_id"] == sid}
            joined_cols = {
                field
                for j in plan.get("join_rules", [])
                for s_ref, field in ((j["left_source_id"], j["left_field"]), (j["right_source_id"], j["right_field"]))
                if s_ref == sid
            }
            req_cols = set(source.get("required_fields") or []) | mapped_cols | joined_cols
            matches = [
                path for path in files
                if path not in claimed_files
                and (cols := _read_tabular_columns_fast(root / path, source["reader"], source.get("delimiter"))) is not None
                and req_cols.issubset(cols)
            ]
            if len(matches) == 1:
                source["relative_path"] = renamed[old] = matches[0]
                claimed_files.add(matches[0])
    # Recompute unmapped_fields from the rebound physical headers so new/reordered columns stay lossless.
    from .deterministic_dossier import autofill_unmapped_fields
    plan["unmapped_fields"] = {}
    candidate = autofill_unmapped_fields(candidate, root)
    plan = candidate["zp_conversion_plan"]["declarative_plan"]

    toolbox = AgentResearchToolbox(root)
    observations = []
    refs = {}
    for index, source in enumerate(plan["sources"]):
        path = source["relative_path"]
        if not (root / path).exists() and not source["required"]:
            continue
        call_id = f"recipe-source-{index}"
        payload = toolbox.execute("inspect_source_file", {"relative_path": path, "max_fields": 256})
        refs[source["source_id"]] = call_id
        observations.append({"call_id": call_id, "payload": payload, "result_sha256": digest_bytes(canonical_bytes(payload))})
        if source["accession_rule_evidence_refs"]:
            source["accession_rule_evidence_refs"] = [call_id]
    for item in plan["field_mappings"]:
        item["evidence_refs"] = [refs[item["source_id"]]]
    for item in plan["join_rules"]:
        item["evidence_refs"] = [refs[item["left_source_id"]], refs[item["right_source_id"]]]
    for item in plan["requested_views"]:
        item["evidence_refs"] = []
    if plan["acquisition_mode"]:
        plan["acquisition_mode_evidence_refs"] = list(refs.values())
    # Dispositions describe original assets; rebuild for present files plus benign auxiliary logs/configs.
    declared_paths = {s["relative_path"] for s in plan["sources"] if (root / s["relative_path"]).is_file()}
    dispositions = []
    disposed_paths: set[str] = set()
    for index, item in enumerate(plan["asset_dispositions"]):
        if item["relative_path"] not in files or item["relative_path"] in declared_paths:
            continue
        call_id = f"recipe-asset-{index}"
        payload = toolbox.execute("inspect_source_file", {"relative_path": item["relative_path"]})
        observations.append({"call_id": call_id, "payload": payload, "result_sha256": digest_bytes(canonical_bytes(payload))})
        item["evidence_refs"] = [call_id]
        dispositions.append(item)
        disposed_paths.add(item["relative_path"])
    aux_index = 0
    for rel in files:
        if rel in declared_paths or rel in disposed_paths:
            continue
        if Path(rel).suffix.casefold() in _AUXILIARY_PROVENANCE_SKIP_SUFFIXES:
            continue
        aux_index += 1
        call_id = f"recipe-aux-{aux_index}"
        payload = toolbox.execute("inspect_source_file", {"relative_path": rel})
        observations.append({"call_id": call_id, "payload": payload, "result_sha256": digest_bytes(canonical_bytes(payload))})
        dispositions.append({
            "relative_path": rel,
            "disposition": "PROVENANCE_ONLY",
            "reason": "Auxiliary non-tabular run metadata/log file retained for provenance during saved-recipe replay.",
            "evidence_refs": [call_id],
        })
    plan["asset_dispositions"] = dispositions
    candidate["zp_conversion_plan"]["relative_source"] = renamed.get(candidate["zp_conversion_plan"]["relative_source"], candidate["zp_conversion_plan"]["relative_source"])
    rebound = _ready_plan(candidate)
    strategy = {"provider": "saved-import-recipe", "import_recipe": recipe_out(recipe), "observations": observations,
                "saved_candidate": rebound.model_dump(mode="json")}
    from app.core.config import settings
    from .source_code import SourceSnapshot
    strategy["source_snapshot"] = {"sha256": SourceSnapshot.capture(settings.agent_source_root).identity}
    preflight_mapping_plan(source_root=root, plan=rebound, allow_legacy_mapping=False, trusted_observations=_trusted_observations(strategy))
    return strategy


def recipe_review():
    return AgentPlanReview(status="APPROVED", evidence=["Versioned default-import plan; fresh source evidence and deterministic preflight passed."])
