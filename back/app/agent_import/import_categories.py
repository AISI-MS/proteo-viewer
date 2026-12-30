"""User-managed display groups; independent of scientific execution modes."""
from datetime import datetime, timezone
import uuid

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .errors import AgentImportError


DEFAULT_CATEGORIES = {"TOP_DOWN": "Top-Down", "BOTTOM_UP": "Bottom-Up", "DDA": "DDA"}
DDL = """CREATE TABLE IF NOT EXISTS agent_import_categories (
    category_id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
    version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)"""


class CategoryName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value):
            raise ValueError("Enter a category name without control characters")
        return value


class RenameCategory(CategoryName):
    expected_version: int = Field(ge=1)


def _insert(db, category_id, name):
    db.execute(text("""INSERT INTO agent_import_categories
        (category_id,name,name_key,version,created_at) VALUES (:id,:name,:key,1,:now)
        ON CONFLICT DO NOTHING"""), {"id": category_id, "name": name,
        "key": name.casefold(), "now": datetime.now(timezone.utc).isoformat()})


def ensure_categories(db):
    db.execute(text(DDL))
    for category_id, name in DEFAULT_CATEGORIES.items():
        _insert(db, category_id, name)
    # Preserve groups used by older recipes, including Spectra Only/custom modes.
    for (category_id,) in db.execute(text("SELECT DISTINCT display_category FROM agent_import_recipes")):
        _insert(db, category_id, DEFAULT_CATEGORIES.get(category_id, "Spectra Only" if category_id == "SPECTRA_ONLY" else category_id))


def category_out(row):
    return {key: row[key] for key in ("category_id", "name", "version")}


def get_category(db, category_id):
    row = db.execute(text("SELECT * FROM agent_import_categories WHERE category_id=:id"), {"id": category_id}).mappings().first()
    if row is None:
        raise AgentImportError("IMPORT_CATEGORY_NOT_FOUND", "This category no longer exists. Reload the categories.", status_code=404)
    return dict(row)


def resolve_category(db, category_id=None, new_name=None):
    if category_id and new_name is not None:
        raise AgentImportError("IMPORT_CATEGORY_INVALID", "Select an existing category or enter a new one.", status_code=422)
    if category_id:
        return get_category(db, category_id)
    try:
        name = CategoryName(name=new_name or "").name
    except ValidationError as exc:
        raise AgentImportError("IMPORT_CATEGORY_INVALID", "Enter a category name without control characters.", status_code=422) from exc
    _insert(db, str(uuid.uuid4()), name)
    return dict(db.execute(text("SELECT * FROM agent_import_categories WHERE name_key=:key"), {"key": name.casefold()}).mappings().one())


def list_categories(service):
    with service.engine.connect() as db:
        rows = [dict(row) for row in db.execute(text("SELECT * FROM agent_import_categories")).mappings()]
    order = {key: index for index, key in enumerate(DEFAULT_CATEGORIES)}
    return [category_out(row) for row in sorted(rows, key=lambda row: (order.get(row["category_id"], 3), row["name"].casefold(), row["category_id"]))]


def create_category(service, body):
    with service.engine.begin() as db:
        return category_out(resolve_category(db, new_name=body.name))


def rename_category(service, category_id, body):
    with service.engine.begin() as db:
        get_category(db, category_id)
        conflict = db.execute(text("SELECT category_id FROM agent_import_categories WHERE name_key=:key AND category_id<>:id"),
                              {"key": body.name.casefold(), "id": category_id}).first()
        if conflict:
            raise AgentImportError("IMPORT_CATEGORY_NAME_CONFLICT", "A category with this name already exists.", status_code=409)
        try:
            changed = db.execute(text("""UPDATE agent_import_categories SET name=:name,name_key=:key,version=version+1
                WHERE category_id=:id AND version=:base"""), {"name": body.name, "key": body.name.casefold(),
                "id": category_id, "base": body.expected_version})
        except IntegrityError as exc:
            raise AgentImportError("IMPORT_CATEGORY_NAME_CONFLICT", "A category with this name already exists.", status_code=409) from exc
        if changed.rowcount != 1:
            raise AgentImportError("IMPORT_CATEGORY_CONFLICT", "The category changed. Reload before editing.", status_code=409)
        return category_out(get_category(db, category_id))
