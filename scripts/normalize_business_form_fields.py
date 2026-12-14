"""Normalize physical columns and config for one --tenant-id N. Pass --apply to write."""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import HTTPException
from sqlalchemy import func, inspect, or_, select, text

from app.core.database_domains import business_schema, physical_table_sql
from app.database import AsyncSessionLocal
from app.models.relational import Form, FormField, FormLayout, FormVersion
from app.services.form_engine.naming import _validate_physical_table_name
from scripts.form_maintenance import matching_forms, parse_args, physical_registries


FIELD_RENAMES: dict[str, dict[str, str]] = {
    "alert-center": {
        "alertId": "alert_id",
        "occurredAt": "occurred_at",
        "dueAt": "due_at",
        "processStatus": "process_status",
        "currentNode": "current_node",
        "currentHandler": "current_handler",
        "completedAt": "completed_at",
        "interactionLog": "interaction_log",
    },
    "production-plan-entry": {
        "planNo": "plan_no",
    },
    "maintenance-order": {
        "orderNo": "order_no",
    },
    "equipment-inspection": {
        "planNo": "inspection_no",
    },
    "inspection-batch": {
        "type": "inspection_type",
        "result": "inspection_result",
    },
    "quality-event": {
        "eventNo": "event_no",
    },
    "capa-tracking": {
        "capaNo": "capa_no",
        "dueAt": "due_at",
    },
    "risk-review": {
        "riskNo": "risk_no",
        "processStatus": "process_status",
        "currentNode": "current_node",
        "currentHandler": "current_handler",
        "completedAt": "completed_at",
        "interactionLog": "interaction_log",
    },
    "ai_material_master_form_5": {
        "field_1": "material_code",
        "field_2": "material_name",
        "field_3": "material_type",
        "field_4": "spec_model",
        "field_5": "unit",
        "field_6": "safety_stock",
        "field_7": "status",
    },
}


def physical_column_name(field_name: str) -> str:
    field_name = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", str(field_name))
    normalized = re.sub(r"[^a-z0-9_]+", "_", field_name.lower()).strip("_")
    if not normalized or not re.match(r"^[a-z][a-z0-9_]*$", normalized):
        raise ValueError(f"Unsafe field name: {field_name!r}")
    return normalized


def legacy_column_name(field_name: str) -> str:
    normalized = re.sub(r"[^a-z0-9_]+", "_", str(field_name).lower()).strip("_")
    if not normalized or not re.match(r"^[a-z][a-z0-9_]*$", normalized):
        raise ValueError(f"Unsafe legacy field name: {field_name!r}")
    return normalized


def replace_field_refs(value: Any, renames: dict[str, str]) -> tuple[Any, bool]:
    if isinstance(value, str):
        next_value = renames.get(value, value)
        for old_name, new_name in renames.items():
            if old_name in {"type", "result", "status"}:
                continue
            if old_name.startswith("field_") or any(char.isupper() for char in old_name):
                next_value = next_value.replace(old_name, new_name)
        return next_value, next_value != value
    if isinstance(value, list):
        changed = False
        items = []
        for item in value:
            next_item, item_changed = replace_field_refs(item, renames)
            changed = changed or item_changed
            items.append(next_item)
        return items, changed
    if isinstance(value, dict):
        changed = False
        next_dict = {}
        for key, item in value.items():
            next_item, item_changed = replace_field_refs(item, renames)
            changed = changed or item_changed
            next_dict[key] = next_item
        return next_dict, changed
    return value, False


async def existing_columns(db, table_name: str) -> set[str]:
    if db.get_bind().dialect.name == "sqlite":
        return set(await db.scalars(text("SELECT name FROM pragma_table_info(:name)"), {"name": table_name}))
    rows = await db.execute(
        text(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = :schema AND table_name = :table_name
            """
        ),
        {"schema": business_schema(), "table_name": table_name},
    )
    return {str(row[0]) for row in rows.all()}


async def owned_table(db, form: Form, *, apply: bool) -> tuple[str, set[str]]:
    """A column change affects all rows, even if the data UPDATE is scoped."""
    try:
        name = _validate_physical_table_name(form.tenant_id, form.table_name)
    except HTTPException as exc:
        raise ValueError(f"Invalid physical table for form {form.id}") from exc
    if len(name) > 63 or not name.isidentifier():
        raise ValueError(f"Invalid physical table for form {form.id}")
    # A second registration, including a legacy or null-tenant mapping, blocks
    # DDL. PostgreSQL folds unquoted identifiers and truncates them at 63 bytes.
    other_owner = await db.scalar(select(Form.id).where(
        Form.id != form.id, or_(
            func.lower(func.substr(Form.table_name, 1, 63)) == name,
            func.lower(func.substr(Form.config["businessTable"].as_string(), 1, 63)) == name,
        ),
    ).limit(1))
    if other_owner is not None:
        raise ValueError(f"Shared table for form {form.id}")
    postgres = db.get_bind().dialect.name == "postgresql"
    connection = await db.connection()
    schema = business_schema() if postgres else None
    tables = await connection.run_sync(lambda conn: set(inspect(conn).get_table_names(schema=schema)))
    if name not in tables:
        raise ValueError(f"Missing physical table for form {form.id}")
    for registry, column in await physical_registries(db):
        # Legacy model mappings have no tenant. Renaming those columns would
        # invalidate the independent model or the old field-to-column mapping.
        if await db.scalar(text(
            f"SELECT 1 FROM {registry} WHERE lower(substr({column}, 1, 63)) = :name LIMIT 1"
        ), {"name": name}):
            raise ValueError(f"Shared legacy registration for form {form.id}")
    table = physical_table_sql(name)
    if apply and postgres:
        await db.execute(text(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE NOWAIT"))
    columns = await existing_columns(db, name)
    if "tenant_id" not in columns:
        raise ValueError(f"Missing table or tenant column for form {form.id}")
    foreign_row = await db.scalar(text(
        f"SELECT 1 FROM {table} WHERE tenant_id IS NULL OR tenant_id <> :tenant LIMIT 1"
    ), {"tenant": form.tenant_id})
    if foreign_row:
        raise ValueError(f"Unowned or foreign rows in table for form {form.id}")
    return table, columns


async def rename_physical_columns(db, form: Form, renames: dict[str, str], *, apply: bool) -> int:
    table_name, columns = await owned_table(db, form, apply=apply)
    changed = 0
    for old_field, new_field in renames.items():
        old_columns = [physical_column_name(old_field), legacy_column_name(old_field)]
        new_column = physical_column_name(new_field)
        old_column = next((candidate for candidate in old_columns if candidate != new_column and candidate in columns), None)
        if not old_column:
            continue
        if new_column in columns:
            conflict = await db.scalar(text(
                f"SELECT 1 FROM {table_name} WHERE tenant_id = :tenant "
                f"AND {old_column} IS NOT NULL AND {new_column} IS NOT NULL "
                f"AND CAST({old_column} AS TEXT) <> CAST({new_column} AS TEXT) LIMIT 1"
            ), {"tenant": form.tenant_id})
            if conflict:
                raise ValueError(f"Conflicting values for form {form.id}: {old_column}, {new_column}")
            if not apply:
                continue
            await db.execute(text(
                f"UPDATE {table_name} SET {new_column} = {old_column} "
                f"WHERE tenant_id = :tenant AND {new_column} IS NULL"
            ), {"tenant": form.tenant_id})
            await db.execute(text(f"ALTER TABLE {table_name} DROP COLUMN {old_column}"))
            columns.remove(old_column)
            changed += 1
            continue
        if not apply:
            continue
        await db.execute(text(f"ALTER TABLE {table_name} RENAME COLUMN {old_column} TO {new_column}"))
        columns.remove(old_column)
        columns.add(new_column)
        changed += 1
    return changed


async def normalize_form(db, form: Form, renames: dict[str, str]) -> dict[str, int]:
    if not form.table_name:
        return {"columns": 0, "fields": 0, "configs": 0, "layouts": 0, "versions": 0}

    column_changes = await rename_physical_columns(db, form, renames, apply=True)
    field_changes = 0
    fields = (
        await db.execute(
            select(FormField)
            .where(FormField.form_id == form.id, FormField.tenant_id == form.tenant_id)
            .order_by(FormField.sort_order, FormField.id)
        )
    ).scalars().all()
    existing_names = {field.field_name for field in fields}
    for field in fields:
        next_name = renames.get(field.field_name)
        if not next_name or next_name == field.field_name:
            continue
        if next_name in existing_names:
            field.archived = True
            field.visible_in_list = False
            field.visible_in_form = False
            field.searchable = False
            field.sortable = False
            field_changes += 1
            continue
        old_name = field.field_name
        field.field_name = next_name
        existing_names.remove(old_name)
        existing_names.add(next_name)
        field_changes += 1

    config_changes = 0
    if isinstance(form.config, dict):
        next_config, changed = replace_field_refs(form.config, renames)
        if changed:
            form.config = next_config
            config_changes += 1

    layout_changes = 0
    layouts = (
        await db.execute(
            select(FormLayout).where(FormLayout.form_id == form.id, FormLayout.tenant_id == form.tenant_id)
        )
    ).scalars().all()
    for layout in layouts:
        if not isinstance(layout.config, dict):
            continue
        next_config, changed = replace_field_refs(layout.config, renames)
        if form.code == "ai_material_master_form_5":
            sections = next_config.get("sections") if isinstance(next_config, dict) else None
            if isinstance(sections, list):
                for section in sections:
                    if isinstance(section, dict) and section.get("title") in {"Basic", "基础"}:
                        section["title"] = "业务信息"
                        changed = True
        if changed:
            layout.config = next_config
            layout_changes += 1

    version_changes = 0
    versions = (
        await db.execute(
            select(FormVersion).where(FormVersion.form_id == form.id, FormVersion.tenant_id == form.tenant_id)
        )
    ).scalars().all()
    for version in versions:
        changed = False
        if isinstance(version.snapshot, dict):
            next_snapshot, snapshot_changed = replace_field_refs(version.snapshot, renames)
            if snapshot_changed:
                version.snapshot = next_snapshot
                changed = True
        if isinstance(version.impact_report, dict):
            next_report, report_changed = replace_field_refs(version.impact_report, renames)
            if report_changed:
                version.impact_report = next_report
                changed = True
        if changed:
            version_changes += 1

    return {
        "columns": column_changes,
        "fields": field_changes,
        "configs": config_changes,
        "layouts": layout_changes,
        "versions": version_changes,
    }


async def main(tenant_id: int, *, apply: bool = False) -> None:
    async with AsyncSessionLocal() as db:
        forms = await matching_forms(db, tenant_id, FIELD_RENAMES.keys(), apply=apply, physical=True)
        if not apply:
            for form in forms:
                await rename_physical_columns(db, form, FIELD_RENAMES[form.code], apply=False)
            return
        results = [(form.code, await normalize_form(db, form, FIELD_RENAMES[form.code])) for form in forms]
        await db.commit()
        for code, result in results:
            print(f"{code}: {result}")


if __name__ == "__main__":
    asyncio.run(main(**vars(parse_args())))
