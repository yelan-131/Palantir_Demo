"""Move one tenant's unbound dynamic forms into new, tenant-scoped tables.

Run with --tenant-id N to preview. Run with --tenant-id N --apply while
record writers are paused. Existing bindings and dynamic rows are preserved.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT / "backend", ROOT):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from sqlalchemy import func, or_, select, text

from app.core.database_domains import fixed_table_sql, physical_table_sql
from app.models.relational import DynamicRecord, Form, FormField
from app.services.field_uniqueness import lock as lock_tenant_writes
from app.services.form_engine import (
    _coerce_physical_value,
    _ensure_physical_code_indexes,
    _physical_column_name,
    _physical_column_type,
    _physical_table_name_for_form,
    _validate_physical_table_name,
)
from scripts.form_maintenance import matching_forms, parse_args, physical_registries


# These legacy forms may not declare an assembly kind. Only the field aliases
# remain special: all new tables use the same names as the form designer.
LEGACY_FIELD_KEYS = {
    "alert-center": {
        "alert_id": "alertId",
        "occurred_at": "occurredAt",
        "due_at": "dueAt",
        "process_status": "processStatus",
        "current_node": "currentNode",
        "current_handler": "currentHandler",
        "completed_at": "completedAt",
        "interaction_log": "interactionLog",
    },
    "production-plan-entry": {"plan_no": "planNo"},
    "maintenance-order": {"order_no": "orderNo"},
    "equipment-inspection": {"inspection_no": "planNo"},
    "inspection-batch": {"inspection_type": "type", "inspection_result": "result"},
    "quality-event": {"event_no": "eventNo"},
    "capa-tracking": {"capa_no": "capaNo", "due_at": "dueAt"},
    "risk-review": {
        "risk_no": "riskNo",
        "process_status": "processStatus",
        "current_node": "currentNode",
        "current_handler": "currentHandler",
        "completed_at": "completedAt",
        "interaction_log": "interactionLog",
    },
    "ai_material_master_form_5": {
        "material_code": "field_1",
        "material_name": "field_2",
        "material_type": "field_3",
        "spec_model": "field_4",
        "unit": "field_5",
        "safety_stock": "field_6",
        "status": "field_7",
    },
}


LEGACY_FORM_CODES = {*LEGACY_FIELD_KEYS, "ai_material_master_form_6"}
METADATA = ("id", "tenant_id", "record_status", "created_by", "updated_by",
            "source_dynamic_record_id", "created_at", "updated_at")


def table_name_for_form(form: Form) -> str:
    if not form.tenant_id or form.tenant_id < 1:
        raise ValueError("Missing tenant for form")
    name = _physical_table_name_for_form(form.tenant_id, form.code, form.config)
    if len(name) > 63:
        raise ValueError(f"Form {form.id} would exceed PostgreSQL's identifier length limit")
    return _validate_physical_table_name(form.tenant_id, name)


def _field_pairs(fields):
    seen = {*METADATA, "deleted_at"}
    pairs = []
    for field in fields:
        name = _physical_column_name(field.field_name)
        if name in seen or len(name) > 63:
            raise ValueError(f"Form {field.form_id} has a conflicting or oversized column: {name}")
        seen.add(name)
        pairs.append((field, name))
    return pairs


def record_value(form_code: str, field: FormField, data: dict):
    if field.field_name in data:
        return data.get(field.field_name)
    legacy_key = LEGACY_FIELD_KEYS.get(form_code, {}).get(field.field_name)
    if legacy_key and legacy_key in data:
        return data.get(legacy_key)
    return None


async def _require_unused_name(db, name, registries):
    # Ownership is global, including stale metadata whose table is missing.
    # Never select a different tenant's business fields or record data.
    if await db.scalar(select(Form.id).where(or_(
        Form.table_name == name, Form.config["businessTable"].as_string() == name,
    )).limit(1)) is not None:
        raise ValueError(f"Physical name already bound: {name}")
    for table, column in registries:
        if await db.scalar(text(
            f"SELECT 1 FROM {table} WHERE {column} = :name LIMIT 1"
        ), {"name": name}):
            raise ValueError(f"Physical name already registered: {name}")
    if db.get_bind().dialect.name == "postgresql":
        exists = await db.scalar(text("SELECT to_regclass(:name) IS NOT NULL"), {"name": physical_table_sql(name)})
    else:
        exists = await db.scalar(text("SELECT 1 FROM sqlite_master WHERE name = :name COLLATE NOCASE"), {"name": name})
    if exists:
        raise ValueError(f"Physical object already exists: {name}")


async def _create_table(db, table_name, pairs):
    # Deliberately omit IF NOT EXISTS. A concurrent or unregistered table
    # must never be treated as an empty destination for this form.
    pg = db.get_bind().dialect.name == "postgresql"
    table = physical_table_sql(table_name)
    primary_key = "SERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    extra = "".join(f", {name} {_physical_column_type(field)}" for field, name in pairs)
    await db.execute(text(f"""
        CREATE TABLE {table} (
            id {primary_key},
            tenant_id INTEGER NOT NULL REFERENCES {fixed_table_sql('tenants')}(id),
            record_status VARCHAR(50) NOT NULL DEFAULT 'active',
            created_by INTEGER NULL REFERENCES {fixed_table_sql('users')}(id),
            updated_by INTEGER NULL REFERENCES {fixed_table_sql('users')}(id),
            source_dynamic_record_id INTEGER NULL UNIQUE,
            deleted_at TIMESTAMP NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            {extra}
        )
    """))
    await db.execute(text(
        f"CREATE INDEX ix_{table_name}_tenant_deleted_id ON {table} (tenant_id, deleted_at, id)"
    ))
    await _ensure_physical_code_indexes(db, table_name, [field for field, _ in pairs], {name for _, name in pairs})


async def _copy_records(db, form, table_name, pairs, source):
    # Preserve IDs used by approvals, relations, file links and audit history.
    columns = [*METADATA, *(name for _, name in pairs)]
    table = physical_table_sql(table_name)
    insert = text(f"INSERT INTO {table} ({', '.join(columns)}) "
                  f"VALUES ({', '.join(':' + col for col in columns)})")
    count = 0
    async for record in await db.stream_scalars(source.order_by(DynamicRecord.id).execution_options(yield_per=250)):
        params = {
            "id": record.id,
            "tenant_id": form.tenant_id,
            "record_status": record.status,
            "created_by": record.created_by,
            "updated_by": record.updated_by,
            "source_dynamic_record_id": record.id,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
        }
        for field, name in pairs:
            params[name] = _coerce_physical_value(field, record_value(form.code, field, record.data or {}))
        await db.execute(insert, params)
        count += 1

    # Only live rows are copied, but reusing a deleted ID could turn a stale
    # approval link into a reference to a newly inserted business record.
    high_water = await db.scalar(select(func.max(DynamicRecord.id)).where(
        DynamicRecord.tenant_id == form.tenant_id, DynamicRecord.form_id == form.id,
    ))
    if high_water:
        sequence = {"table_name": table, "last_id": high_water}
        if db.get_bind().dialect.name == "postgresql":
            await db.execute(text("SELECT setval(pg_get_serial_sequence(:table_name, 'id'), :last_id, true)"),
                             sequence)
        elif count:
            await db.execute(text("UPDATE sqlite_sequence SET seq = :last_id WHERE name = :table_name"), sequence)
        else:
            # SQLite creates its sequence row on the first INSERT.
            await db.execute(text("INSERT INTO sqlite_sequence(name, seq) VALUES (:table_name, :last_id)"), sequence)
    return count


async def materialize(db, tenant_id: int, *, apply: bool = False) -> list[dict]:
    """Plan all targets before any DDL. The caller owns the transaction."""
    pg = db.get_bind().dialect.name == "postgresql"
    if pg and apply:
        await lock_tenant_writes(db, tenant_id)
    forms = await matching_forms(db, tenant_id, apply=apply, materialize=True)
    registries = await physical_registries(db)
    plan = []
    names = set()
    for form in forms:
        config = form.config or {}
        if config.get("businessTable"):
            continue
        source = select(DynamicRecord).where(
            DynamicRecord.tenant_id == tenant_id, DynamicRecord.form_id == form.id, DynamicRecord.deleted_at.is_(None),
        )
        count = await db.scalar(source.with_only_columns(func.count(DynamicRecord.id)))
        kind = str(config.get("assemblyKind") or config.get("kind") or config.get("type") or "").lower()
        eligible = kind in {"business", "analysis"} or form.code in LEGACY_FORM_CODES
        if not count and (form.status == "draft" or not eligible):
            continue
        name = table_name_for_form(form)
        if name in names:
            raise ValueError(f"Multiple forms resolve to {name}")
        names.add(name)
        await _require_unused_name(db, name, registries)
        fields = (await db.scalars(select(FormField).where(
            FormField.form_id == form.id, FormField.tenant_id == tenant_id, FormField.archived.is_(False),
        ).order_by(FormField.sort_order, FormField.id))).all()
        plan.append((form, name, _field_pairs(fields), source, count))

    if apply:
        for form, name, pairs, source, count in plan:
            await _create_table(db, name, pairs)
            if await _copy_records(db, form, name, pairs, source) != count:
                raise ValueError(f"Source rows changed during migration of form {form.id}")
            form.storage_mode = "physical_table"
            form.table_name = name
            form.config = {**(form.config or {}), "storageMode": "physical_table", "businessTable": name}
        await db.flush()
    return [{"form_id": form.id, "code": form.code, "table": name, "records": count}
            for form, name, _, _, count in plan]


async def main(tenant_id: int, *, apply: bool = False) -> None:
    from app.database import AsyncSessionLocal, close_connections
    from fastapi import HTTPException
    from sqlalchemy.exc import SQLAlchemyError

    try:
        async with AsyncSessionLocal.begin() as db:
            results = await materialize(db, tenant_id, apply=apply)
        print(f"forms={len(results)}")
        for item in results:
            print("{code} id={form_id} table={table} records={records}".format(**item))
    except (ValueError, HTTPException) as exc:
        raise SystemExit(str(exc)) from None
    except SQLAlchemyError as exc:
        # Database errors may contain bound business data.
        raise SystemExit(f"{type(exc).__name__}: materialization failed, check schema and field types") from None
    finally:
        await close_connections()


if __name__ == "__main__":
    asyncio.run(main(**vars(parse_args())))
