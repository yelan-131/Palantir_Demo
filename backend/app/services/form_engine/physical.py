"""Physical-table form storage: DDL, record queries, and impact analysis."""
from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database_domains import (
    business_schema, domains_enabled, fixed_table_sql, physical_table_sql, require_form_ddl,
)
from app.core.identifiers import assert_safe_identifier
from app.core.production_errors import coded_error
from app.services.form_engine.detail_schema import ACTIVE, MARKERS, RESERVED_COLUMNS
from app.services.form_engine.encoding import _encoding_rule_for_field, _is_encoding_field
from app.services.form_engine.naming import (
    PHYSICAL_FORM_STORAGE_MODES, _physical_column_name, _uses_physical_form_table, _validate_physical_table_name,
)
from app.services.form_engine.query import (
    _ensure_filter_fields_visible,
    _ensure_sort_field_allowed,
    _range_bounds,
    _queryable_field_names,
    _visible_field_subset,
)
from app.services.form_engine.validation import _field_allowed_values, _field_value_is_compatible, _field_max_bytes
from app.config import settings
from app.database import DB_TYPE
from app.services.record_metadata_filters import MetadataConditions, record_metadata_sql

logger = logging.getLogger(__name__)


def _physical_column_type(field) -> str:
    field_type = str(field.field_type or "string").lower()
    if field_type in {"integer", "int"}:
        return "INTEGER"
    if field_type in {"number", "decimal", "float"}:
        return "DOUBLE PRECISION"
    if field_type == "boolean":
        return "BOOLEAN"
    if field_type == "date":
        return "DATE"
    if field_type == "datetime":
        return "TIMESTAMP"
    return "TEXT"


def _sql_current_timestamp() -> str:
    return "CURRENT_TIMESTAMP" if DB_TYPE == "sqlite" else "now()"


def _isoformat_value(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def physical_projection(fields, versioned):
    # A stable, explicit result shape also keeps asyncpg prepared statements
    # valid when the designer enables or pauses details on another connection.
    if DB_TYPE == "sqlite" or not domains_enabled():
        return "*"
    columns = ["id", "tenant_id", "record_status", "created_by", "updated_by", "deleted_at", "created_at", "updated_at"]
    if versioned:
        columns.extend(MARKERS[ACTIVE])
    columns.extend(_physical_column_name(field.field_name) for field in fields if not field.archived)
    return ", ".join(columns)


def _physical_record_payload(row, form, fields: list, *, visible_fields: Optional[set[str]] = None) -> dict:
    mapping = dict(row._mapping if hasattr(row, "_mapping") else row)
    field_names = [
        field.field_name
        for field in fields
        if not field.archived and (visible_fields is None or field.field_name in visible_fields)
    ]
    data = {name: mapping.get(_physical_column_name(name)) for name in field_names}
    for field in fields:
        name = field.field_name
        value = data.get(name)
        if name not in data or value is None:
            continue
        if (str(field.field_type).lower() == "json" or (str(field.field_type).lower() == 'enum' and (((getattr(field, 'ui_config', None) or {}).get('typeSettings') or {}).get('selectionMode') == 'multiple' or ((getattr(field, 'ui_config', None) or {}).get('typeSettings') or {}).get('displayMode') == 'tags'))) and isinstance(value, str):
            try:
                data[name] = json.loads(value)
            except (ValueError, TypeError):
                pass  # Preserve legacy scalar text rather than inventing data.
        elif str(field.field_type).lower() == "boolean":
            data[name] = bool(value)
        elif str(field.field_type).lower() == 'relation' and isinstance(value, str) and value.isdecimal():
            data[name] = int(value)
        elif str(field.field_type).lower() in {"date", "datetime"} and hasattr(value, "isoformat"):
            data[name] = value.isoformat()
    workflow = {
        "id": mapping.get("id"),
        "form_id": form.id,
        "model_id": form.model_id,
        "schema_version": 1,
        "data": data,
        "status": mapping.get("record_status", mapping.get("status")),
        "created_by": mapping.get("created_by"),
        "updated_by": mapping.get("updated_by"),
        "deleted_at": _isoformat_value(mapping.get("deleted_at")),
        "created_at": _isoformat_value(mapping.get("created_at")),
        "updated_at": _isoformat_value(mapping.get("updated_at")),
    }
    if domains_enabled() and "mf_row_version" in mapping:
        workflow.update(row_version=mapping["mf_row_version"], schema_version=mapping["mf_schema_version"])
    return workflow


async def _physical_table_columns(db: AsyncSession, table_name: str) -> set[str]:
    assert_safe_identifier(table_name)
    if DB_TYPE == "sqlite":
        rows = await db.execute(text(f"PRAGMA table_info({table_name})"))
        return {str(row[1]) for row in rows.all()}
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


async def require_unused_form_table(db: AsyncSession, tenant_id: int, table_name: str) -> None:
    """A new binding cannot claim a registered name or adopt an unowned physical table."""
    from app.models.relational import Form

    _validate_physical_table_name(tenant_id, table_name)
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                         {"key": f"form-schema:{table_name}"})
        exists = await db.scalar(text("SELECT to_regclass(:name) IS NOT NULL"),
                                 {"name": physical_table_sql(table_name)})
    else:
        exists = await db.scalar(text("SELECT 1 FROM sqlite_master WHERE name = :name COLLATE NOCASE"),
                                 {"name": table_name})
    if exists or await db.scalar(select(Form.id).where(Form.table_name == table_name).limit(1)) is not None:
        raise HTTPException(409, "表单存储表名已占用，请更换表单编码或表名")


async def _pg_index_names(db: AsyncSession, table_name: str) -> set[str]:
    rows = await db.execute(
        text("SELECT indexname FROM pg_indexes WHERE schemaname = :schema AND tablename = :name"),
        {"schema": business_schema(), "name": table_name},
    )
    return set(rows.scalars())


def _index_name(name: str, existing: set[str] | None) -> str:
    """Recognize PostgreSQL's legacy truncation. New long names retain a unique suffix."""
    if DB_TYPE == "sqlite" or len(name) <= 63:
        return name
    # Generated identifiers are ASCII. Existing tables moved to business
    # retain the names assigned before the schema migration.
    if not domains_enabled() or (existing is not None and name[:63] in existing):
        return name[:63]
    return f"{name[:50]}_{hashlib.sha256(name.encode()).hexdigest()[:12]}"


def _required_layout(table_name: str, fields: list):
    """The runtime and the cutover check must agree on every required index."""
    columns = set()
    indexes = {f"ix_{table_name}_tenant_deleted_id": (("tenant_id", "deleted_at", "id"), False)}
    for field in fields:
        if field.archived:
            continue
        column = _physical_column_name(field.field_name)
        columns.add(column)
        if _is_encoding_field(field) and _encoding_rule_for_field(field).get("enabled") is not False:
            indexes[f"uq_{table_name}_{column}_code"] = (("tenant_id", column), True)
    return columns, indexes


_SYSTEM_COLUMNS = {
    "id", "tenant_id", "record_status", "created_by", "updated_by",
    "source_dynamic_record_id", "deleted_at", "created_at", "updated_at",
}


@dataclass(frozen=True)
class DomainFormChange:
    form: Any
    oid: int
    fields: list
    missing_columns: list[str]
    missing_indexes: list[str]


async def _registered_domain_forms(db: AsyncSession):
    # Same version selection as _runtime_form_fields. Fetch only schema fields,
    # never historical layouts, record payloads or data from the business tables.
    forms = fixed_table_sql("forms")
    versions = fixed_table_sql("form_versions")
    fields = fixed_table_sql("form_fields")
    return (await db.execute(text(f"""
        SELECT f.id, f.tenant_id, f.storage_mode, f.table_name,
               CASE WHEN v.id IS NOT NULL THEN CAST(v.fields AS jsonb) ELSE (
                   SELECT jsonb_agg(jsonb_build_object(
                       'field_name', d.field_name, 'field_type', d.field_type,
                       'archived', d.archived, 'ui_config', d.ui_config
                   ) ORDER BY d.sort_order, d.id)
                   FROM {fields} d WHERE d.form_id = f.id AND d.tenant_id = f.tenant_id
               ) END AS fields
        FROM {forms} f
        LEFT JOIN LATERAL (
            SELECT id, snapshot -> 'fields' AS fields FROM {versions}
            WHERE tenant_id = f.tenant_id AND form_id = f.id AND status IN ('published', 'active')
            ORDER BY version DESC LIMIT 1
        ) v ON true
        WHERE f.storage_mode IS DISTINCT FROM 'dynamic' OR NULLIF(f.table_name, '') IS NOT NULL
        ORDER BY f.table_name, f.id
    """))).all()


async def _domain_table_catalog(db: AsyncSession, names: list[str]):
    params = {"schema": business_schema(), "names": names}
    rows = await db.execute(text("""
        SELECT c.relname AS table_name, c.oid AS table_oid,
               ARRAY(SELECT a.attname::text FROM pg_catalog.pg_attribute a
                     WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped) AS columns
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :schema AND c.relname::text = ANY(CAST(:names AS text[]))
          AND c.relkind = 'r' AND NOT c.relispartition
          AND NOT EXISTS (SELECT FROM pg_catalog.pg_inherits h
                          WHERE h.inhparent = c.oid OR h.inhrelid = c.oid)
          AND pg_catalog.has_table_privilege(c.oid, 'SELECT')
    """), params)
    tables = {row.table_name: row for row in rows}
    rows = await db.execute(text("""
        SELECT t.relname AS table_name, c.relname AS index_name, i.indisprimary AS is_primary,
               i.indisunique AS is_unique,
               i.indisvalid AND i.indisready AND i.indislive AND i.indimmediate
                  AND i.indpred IS NULL AND i.indexprs IS NULL AND am.amname = 'btree' AS usable,
               ARRAY(SELECT a.attname::text FROM unnest(i.indkey) WITH ORDINALITY AS k(num, pos)
                     JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.num
                     WHERE k.pos <= i.indnkeyatts ORDER BY k.pos) AS key_columns
        FROM pg_catalog.pg_index i
        JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
        JOIN pg_catalog.pg_am am ON am.oid = c.relam
        JOIN pg_catalog.pg_class t ON t.oid = i.indrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = :schema AND t.relname::text = ANY(CAST(:names AS text[]))
    """), params)
    indexes = defaultdict(dict)
    for row in rows:
        indexes[row.table_name][row.index_name] = row
    return tables, indexes


async def domain_form_plan(db: AsyncSession) -> list[DomainFormChange]:
    """Three batch queries independent of form count. Reject incompatible storage."""
    from app.services.form_runtime import _field_proxy_from_payload

    if not domains_enabled():
        raise RuntimeError("Form readiness requires PostgreSQL with DATABASE_SCHEMA_MODE=domains")
    forms = await _registered_domain_forms(db)
    if not forms:
        return []
    owners = Counter(form.table_name for form in forms)
    seen = set()
    for form in forms:
        key = (form.tenant_id, form.table_name)
        if (key in seen or not form.tenant_id or form.tenant_id < 1
                or form.storage_mode not in PHYSICAL_FORM_STORAGE_MODES or not form.table_name
                or (form.table_name.startswith("t") and not form.table_name.startswith(f"t{form.tenant_id}_"))):
            raise RuntimeError(f"Invalid or duplicate storage binding for form {form.id}")
        seen.add(key)
        try:
            _validate_physical_table_name(form.tenant_id, form.table_name)
            physical_table_sql(form.table_name)
        except (HTTPException, ValueError) as exc:
            raise RuntimeError(f"Invalid storage binding for form {form.id}") from exc

    tables, indexes = await _domain_table_catalog(db, list(owners))
    plan = []
    for form in forms:
        name = form.table_name
        table = tables.get(name)
        by_name = indexes[name]
        if table is None:
            raise RuntimeError(f"Missing or inaccessible registered table: {name}")
        if not _SYSTEM_COLUMNS.issubset(table.columns) or not any(
            idx.usable and idx.is_primary and tuple(idx.key_columns) == ("id",) for idx in by_name.values()
        ):
            raise RuntimeError(f"Unexpected registered table layout: {name}")
        payload = form.fields if form.fields is not None else []
        if not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
            raise RuntimeError(f"Invalid field definitions for form {form.id}")
        fields = [_field_proxy_from_payload(item) for item in payload if not item.get("archived")]
        try:
            columns, required = _required_layout(name, fields)
        except (HTTPException, AttributeError, TypeError) as exc:
            raise RuntimeError(f"Invalid field definitions for form {form.id}") from exc
        if len(columns) != len(fields) or columns & (_SYSTEM_COLUMNS | RESERVED_COLUMNS) or any(len(col) > 63 for col in columns):
            raise RuntimeError(f"Conflicting or oversized columns for form {form.id}")
        missing_columns = sorted(columns.difference(table.columns))
        missing_indexes = []
        existing_indexes = set(by_name)
        for raw, (keys, unique) in required.items():
            index = _index_name(raw, existing_indexes)
            actual = by_name.get(index)
            if actual is None:
                missing_indexes.append(index)
            elif not actual.usable or actual.is_unique != unique or tuple(actual.key_columns) != keys:
                raise RuntimeError(f"Incompatible index {index} on {name}")
        if missing_columns or missing_indexes:
            if owners[name] > 1:
                raise RuntimeError(f"Shared table {name} needs manual review before changing its structure")
            plan.append(DomainFormChange(form, table.table_oid, fields, missing_columns, missing_indexes))
    return plan


async def verify_domain_forms(db: AsyncSession) -> None:
    """Read-only runtime readiness check after a domain migration or preparation."""
    pending = await domain_form_plan(db)
    if pending:
        first = pending[0]
        raise RuntimeError(
            f"{len(pending)} form tables are not ready. First: {first.form.table_name}, "
            f"missing columns {first.missing_columns}, missing indexes {first.missing_indexes}. "
            "Run python -m scripts.prepare_domain_forms before switching traffic."
        )


async def _ensure_physical_form_table(
    db: AsyncSession, form, fields: Optional[list] = None, *, allow_create: bool = True,
) -> bool:
    """Ensure the ordinary layout and report whether the table has versioned details."""
    if not _uses_physical_form_table(form):
        return False
    table_name = str(form.table_name)
    table = physical_table_sql(table_name)
    fields = fields or []
    base_index = f"ix_{table_name}_tenant_deleted_id"
    index_names = None
    # Avoid CREATE INDEX's ShareLock on every ordinary read/write. Two
    # sessions upgrading that lock to write locks can otherwise deadlock.
    existing_columns = await _physical_table_columns(db, table_name)
    if DB_TYPE != "sqlite":
        index_names = await _pg_index_names(db, table_name)
        required_columns, required_indexes = _required_layout(table_name, fields)
        if domains_enabled() and required_columns & RESERVED_COLUMNS:
            raise HTTPException(409, "字段名与明细存储保留列冲突")
        if existing_columns and required_columns <= existing_columns and all(
            _index_name(name, index_names) in index_names for name in required_indexes
        ):
            return _versioned_details(existing_columns)
        # A concurrent provisioner may finish while waiting. Recheck before
        # requiring DDL privileges, even when the first lookup found no table.
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                         {"name": f"form-schema:{table_name}"})
        existing_columns = await _physical_table_columns(db, table_name)
        index_names = await _pg_index_names(db, table_name)

    creating = not existing_columns
    if creating:
        if not allow_create:
            raise RuntimeError(f"Missing or inaccessible registered table: {table_name}")
        require_form_ddl()
        primary_key = "INTEGER PRIMARY KEY AUTOINCREMENT" if DB_TYPE == "sqlite" else "SERIAL PRIMARY KEY"
        tenants = fixed_table_sql("tenants")
        users = fixed_table_sql("users")
        await db.execute(text(f"""
            CREATE TABLE IF NOT EXISTS {table} (
                id {primary_key},
                tenant_id INTEGER NOT NULL DEFAULT 1 REFERENCES {tenants}(id),
                record_status VARCHAR(50) NOT NULL DEFAULT 'active',
                created_by INTEGER NULL REFERENCES {users}(id),
                updated_by INTEGER NULL REFERENCES {users}(id),
                source_dynamic_record_id INTEGER NULL UNIQUE,
                deleted_at TIMESTAMP NULL,
                created_at TIMESTAMP NOT NULL DEFAULT {_sql_current_timestamp()},
                updated_at TIMESTAMP NOT NULL DEFAULT {_sql_current_timestamp()}
            )
        """))
        existing_columns = await _physical_table_columns(db, table_name)
    index = _index_name(base_index, index_names)
    if creating or (index_names is not None and index not in index_names):
        require_form_ddl()
        await db.execute(text(f"CREATE INDEX IF NOT EXISTS {index} ON {table} (tenant_id, deleted_at, id)"))
    for field in fields:
        if field.archived:
            continue
        column_name = _physical_column_name(field.field_name)
        if column_name not in existing_columns:
            require_form_ddl()
            await db.execute(text(f"ALTER TABLE {table} ADD COLUMN {column_name} {_physical_column_type(field)} NULL"))
            existing_columns.add(column_name)
    await _ensure_physical_code_indexes(db, table_name, fields, existing_columns, index_names)
    return _versioned_details(existing_columns)


def _versioned_details(columns):
    if not domains_enabled():
        return False
    present = RESERVED_COLUMNS.intersection(columns)
    if present and not any(present == set(pair) for pair in MARKERS.values()):
        raise HTTPException(409, "明细存储版本列不完整，请检查表结构")
    return present == set(MARKERS[ACTIVE])


async def _ensure_physical_code_indexes(db: AsyncSession, table_name: str, fields: list, existing_columns: set[str], index_names: Optional[set[str]] = None) -> None:
    """Hard uniqueness backstop for auto-encoding (料号) columns.

    Index creation is wrapped in a savepoint so legacy tables that already
    contain duplicate codes (from the old racy max() scan) keep working; the
    failure is logged instead of breaking record writes.
    """
    for field in fields:
        if getattr(field, "archived", False) or not _is_encoding_field(field):
            continue
        if _encoding_rule_for_field(field).get("enabled") is False:
            continue
        column_name = _physical_column_name(field.field_name)
        if column_name not in existing_columns:
            continue
        index_name = _index_name(f"uq_{table_name}_{column_name}_code", index_names)
        assert_safe_identifier(index_name)
        if index_names is not None and index_name in index_names:
            continue
        table = physical_table_sql(table_name)
        require_form_ddl()
        try:
            async with db.begin_nested():
                await db.execute(
                    text(f"CREATE UNIQUE INDEX IF NOT EXISTS {index_name} ON {table} (tenant_id, {column_name})")
                )
        except Exception as exc:
            # A missing privilege or namespace in the new layout must surface
            # to the provisioner, not be mistaken for duplicate legacy values.
            if domains_enabled() and not isinstance(exc, IntegrityError):
                raise
            logger.warning(
                "Could not create unique code index %s on %s (legacy duplicate values?)",
                index_name,
                table_name,
            )


def _physical_filter_clause(fields: list, visible_fields: set[str], filters: list[dict], dialect="sqlite") -> tuple[list[str], dict]:
    clauses: list[str] = []
    params: dict = {}
    allowed = _queryable_field_names(fields) & visible_fields
    for index, filter_item in enumerate(filters):
        field = str(filter_item.get("field") or "")
        op = str(filter_item.get("op") or "equals")
        expected = filter_item.get("value")
        if expected in (None, ""):
            continue
        if field not in allowed:
            raise coded_error(400, "RECORD_FILTER_INVALID", f"Field is not indexed for filtering: {field}")
        column_name = _physical_column_name(field)
        key = f"filter_{index}"
        if op == "contains":
            clauses.append(f"LOWER(CAST({column_name} AS TEXT)) LIKE :{key}")
            params[key] = f"%{str(expected).lower()}%"
        elif op == "in":
            if not isinstance(expected, list) or not expected or len(expected)>100:
                raise HTTPException(400, 'Invalid selection filter')
            placeholders=[]
            for choice_index, choice in enumerate(expected):
                choice_key=f"{key}_{choice_index}"
                params[choice_key]=str(choice)
                placeholders.append(f":{choice_key}")
            choices=', '.join(placeholders)
            array_text=f"CASE WHEN CAST({column_name} AS TEXT) LIKE '[%' THEN CAST({column_name} AS TEXT) ELSE '[]' END"
            elements=f"jsonb_array_elements_text(CAST(({array_text}) AS JSONB))" if dialect == 'postgresql' else f"json_each({array_text})"
            alias="filter_choices(value)" if dialect == 'postgresql' else "filter_choices"
            clauses.append(f"(CAST({column_name} AS TEXT) IN ({choices}) OR EXISTS (SELECT 1 FROM {elements} AS {alias} WHERE CAST(filter_choices.value AS TEXT) IN ({choices})))")
        elif op == "equals":
            if isinstance(expected, bool):
                clauses.append(f"LOWER(CAST({column_name} AS TEXT)) IN (:{key}, :{key}_bool)")
                params[key] = 'true' if expected else 'false'
                params[f"{key}_bool"] = '1' if expected else '0'
            else:
                clauses.append(f"CAST({column_name} AS TEXT) = :{key}")
                params[key] = str(expected)
        elif op == "between":
            start, end, exclusive = _range_bounds(fields, field, expected)
            if start not in (None, ""):
                clauses.append(f"CAST({column_name} AS TEXT) >= :{key}_start")
                params[f"{key}_start"] = str(start)
            if end not in (None, ""):
                operator = "<" if exclusive else "<="
                clauses.append(f"CAST({column_name} AS TEXT) {operator} :{key}_end")
                params[f"{key}_end"] = str(end)
        elif op == "gte":
            clauses.append(f"CAST({column_name} AS TEXT) >= :{key}")
            params[key] = str(expected)
        elif op == "lte":
            clauses.append(f"CAST({column_name} AS TEXT) <= :{key}")
            params[key] = str(expected)
        else:
            raise HTTPException(400, f"Invalid filter operator: {op}")
    return clauses, params


def _physical_approval_filter(form, statuses):
    if statuses is None:
        return [], {}
    if not statuses:
        return ["1 = 0"], {}
    params = {f"approval_status_{index}": status for index, status in enumerate(sorted(statuses))}
    placeholders = ", ".join(f":{key}" for key in params)
    params.update(approval_resource=f"form_application:{form.id}", approval_tenant=form.tenant_id)
    return [
        f"record_status IN ({placeholders})",
        f"id IN (SELECT resource_id FROM {fixed_table_sql('audit_logs')} WHERE tenant_id = :approval_tenant "
        "AND resource_type = :approval_resource)",
    ], params


async def _list_physical_records(
    db: AsyncSession,
    form,
    fields: list,
    visible_fields: set[str],
    *,
    include_deleted: bool,
    search: Optional[str],
    filters: list[dict],
    approval_statuses: set[str] | None,
    metadata: MetadataConditions,
    sort_field: Optional[str],
    sort_order: str,
    include_total: bool,
    page: int,
    page_size: int,
) -> dict:
    table_name = physical_table_sql(form.table_name)
    query_fields = _visible_field_subset(fields, visible_fields)
    versioned = await _ensure_physical_form_table(db, form, fields)
    _ensure_filter_fields_visible(filters, visible_fields)
    _ensure_sort_field_allowed(sort_field, fields, visible_fields)

    columns = ["id", "tenant_id", "record_status", "created_by", "updated_by", "deleted_at", "created_at", "updated_at"]
    if versioned:
        columns.extend(MARKERS[ACTIVE])
    for field in query_fields:
        columns.append(_physical_column_name(field.field_name))

    clauses = ["tenant_id = :tenant_id"]
    params: dict = {"tenant_id": form.tenant_id, "limit": page_size, "offset": (page - 1) * page_size}
    if not include_deleted:
        clauses.append("deleted_at IS NULL")
    if search:
        searchable_names = [field.field_name for field in query_fields if field.searchable]
        if settings.IS_PRODUCTION and not searchable_names:
            raise HTTPException(400, "Query is not indexed for production dynamic records")
        if not searchable_names:
            searchable_names = [field.field_name for field in query_fields]
        if searchable_names:
            search_clauses = []
            for index, field_name in enumerate(searchable_names):
                column_name = _physical_column_name(field_name)
                key = f"search_{index}"
                search_clauses.append(f"LOWER(CAST({column_name} AS TEXT)) LIKE :{key}")
                params[key] = f"%{search.lower()}%"
            clauses.append(f"({' OR '.join(search_clauses)})")
    filter_clauses, filter_params = _physical_filter_clause(fields, visible_fields, filters, db.bind.dialect.name)
    approval_clauses, approval_params = _physical_approval_filter(form, approval_statuses)
    metadata_clauses, metadata_params = record_metadata_sql(metadata, db.bind.dialect.name)
    clauses.extend(filter_clauses + approval_clauses + metadata_clauses)
    params.update(filter_params)
    params.update(approval_params)
    params.update(metadata_params)

    where_sql = " AND ".join(clauses)
    if sort_field:
        sort_column = _physical_column_name(sort_field)
        direction = "ASC" if sort_order.lower() == "asc" else "DESC"
        order_sql = f"{sort_column} {direction}, id DESC"
    else:
        order_sql = "id DESC"
    selected_columns = ", ".join(columns)
    rows = (await db.execute(
        text(f"SELECT {selected_columns} FROM {table_name} WHERE {where_sql} ORDER BY {order_sql} LIMIT :limit OFFSET :offset"),
        params,
    )).all()
    total = None
    if include_total:
        count_params = {key: value for key, value in params.items() if key not in {"limit", "offset"}}
        total = await db.scalar(text(f"SELECT count(*) FROM {table_name} WHERE {where_sql}"), count_params)
    from app.services.form_engine.detail_rows import hydrate
    records = [_physical_record_payload(row, form, fields, visible_fields=visible_fields) for row in rows]
    await hydrate(db, form, fields, records)
    return {
        "data": records,
        "total": int(total or 0) if total is not None else None,
        "page": page,
        "page_size": page_size,
        "has_more": False,
        "next_cursor": None,
    }


async def _get_physical_record(db: AsyncSession, form, fields: list, visible_fields: set[str], record_id: int, *, include_deleted: bool) -> dict:
    table_name = physical_table_sql(form.table_name)
    versioned = await _ensure_physical_form_table(db, form, fields)
    query_fields = _visible_field_subset(fields, visible_fields)
    columns = ["id", "tenant_id", "record_status", "created_by", "updated_by", "deleted_at", "created_at", "updated_at"]
    if versioned:
        columns.extend(MARKERS[ACTIVE])
    for field in query_fields:
        columns.append(_physical_column_name(field.field_name))
    clauses = ["id = :id", "tenant_id = :tenant_id"]
    if not include_deleted:
        clauses.append("deleted_at IS NULL")
    row = (await db.execute(
        text(f"SELECT {', '.join(columns)} FROM {table_name} WHERE {' AND '.join(clauses)}"),
        {"id": record_id, "tenant_id": form.tenant_id},
    )).first()
    if not row:
        raise HTTPException(404, "Record not found")
    from app.services.form_engine.detail_rows import hydrate
    record = _physical_record_payload(row, form, fields, visible_fields=visible_fields)
    await hydrate(db, form, fields, [record])
    return {"data": record}


def _physical_write_payload(fields: list, data: dict, editable_fields: set[str]) -> dict:
    field_by_name = {field.field_name: field for field in fields if not field.archived}
    payload = {
        key: _coerce_physical_value(field_by_name[key], value)
        for key, value in data.items()
        if key in field_by_name and key in editable_fields
    }
    denied_fields = sorted(set(data.keys()) - editable_fields)
    if denied_fields:
        raise HTTPException(403, f"Field permission denied: {', '.join(denied_fields)}")
    return payload


def _coerce_physical_value(field, value):
    if value is not None and str(field.field_type or "string").lower() == "json":
        return json.dumps(value, ensure_ascii=False)
    if value in (None, ""):
        return None
    field_type = str(field.field_type or "string").lower()
    if field_type == 'relation' and isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if field_type == "date" and isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    if field_type == "datetime" and isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _normalize_sql_type(raw: str) -> str:
    value = str(raw or "").strip().lower()
    if value.startswith("timestamp"):
        return "timestamp"
    if value in {"double precision", "double", "float", "real"}:
        return "double precision"
    if value.startswith("varchar") or value.startswith("character varying") or value in {"text", "clob", "string"}:
        return "text"
    if value.startswith("int"):
        return "integer"
    return value


async def _physical_table_column_types(db: AsyncSession, table_name: str) -> dict[str, str]:
    assert_safe_identifier(table_name)
    if DB_TYPE == "sqlite":
        rows = await db.execute(text(f"PRAGMA table_info({table_name})"))
        return {str(row[1]): _normalize_sql_type(row[2]) for row in rows.all()}
    rows = await db.execute(
        text(
            """
            SELECT column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = :schema AND table_name = :table_name
            """
        ),
        {"schema": business_schema(), "table_name": table_name},
    )
    return {str(row[0]): _normalize_sql_type(row[1]) for row in rows.all()}


async def _physical_record_field_impact(db: AsyncSession, tenant_id: int, form, field) -> dict:
    """Field change impact for physical-table forms, via SQL aggregation.

    Mirrors the JSON-record scan semantics: how many live rows have a value,
    how many would violate a new required flag, and how many values a type or
    enum change would strand. The DDL layer only ever ADDs columns, so a type
    change on a populated column counts every filled value as incompatible.
    """
    table_name = physical_table_sql(form.table_name)
    column_name = _physical_column_name(field.field_name)
    column_types = await _physical_table_column_types(db, form.table_name)
    if not column_types:  # table not materialized yet
        return {"record_count": 0, "filled_count": 0, "missing_required_count": 0, "incompatible_count": 0}
    base_where = "tenant_id = :tenant_id AND deleted_at IS NULL"
    params: dict[str, Any] = {"tenant_id": tenant_id}
    total = int(await db.scalar(text(f"SELECT COUNT(*) FROM {table_name} WHERE {base_where}"), params) or 0)
    filled = 0
    incompatible = 0
    if column_name in column_types:
        filled_where = f"{base_where} AND {column_name} IS NOT NULL AND CAST({column_name} AS TEXT) != ''"
        filled = int(await db.scalar(text(f"SELECT COUNT(*) FROM {table_name} WHERE {filled_where}"), params) or 0)
        allowed = _field_allowed_values(field) if str(field.field_type or "").lower() == "enum" else None
        invalid_clauses = []
        if allowed:
            enum_params = {f"enum_{index}": value for index, value in enumerate(sorted(allowed))}
            in_clause = ", ".join(f":{key}" for key in enum_params)
            params.update(enum_params)
            invalid_clauses.append(f"CAST({column_name} AS TEXT) NOT IN ({in_clause})")
        limit = _field_max_bytes(field)
        if limit is not None:
            size_sql = f"length(CAST({column_name} AS BLOB))" if DB_TYPE == "sqlite" else f"octet_length(CAST({column_name} AS TEXT))"
            invalid_clauses.append(f"{size_sql} > :max_bytes")
            params["max_bytes"] = limit
        if _normalize_sql_type(_physical_column_type(field)) != column_types[column_name]:
            incompatible = filled
        elif invalid_clauses:
            invalid_sql = " OR ".join(invalid_clauses)
            incompatible = int(await db.scalar(
                text(f"SELECT COUNT(*) FROM {table_name} WHERE {filled_where} AND ({invalid_sql})"), params,
            ) or 0)
    missing_required = (total - filled) if field.required else 0
    return {
        "record_count": total,
        "filled_count": filled,
        "missing_required_count": missing_required,
        "incompatible_count": incompatible,
    }


async def _dynamic_record_field_impact(db: AsyncSession, tenant_id: int, form_id: int, field) -> dict:
    from app.models.relational import DynamicRecord, Form

    form = await db.get(Form, form_id)
    if form is not None and _uses_physical_form_table(form):
        return await _physical_record_field_impact(db, tenant_id, form, field)

    rows = (await db.execute(
        select(DynamicRecord.data).where(
            DynamicRecord.form_id == form_id,
            DynamicRecord.tenant_id == tenant_id,
            DynamicRecord.deleted_at.is_(None),
        )
    )).scalars().all()
    total = len(rows)
    filled = 0
    missing_required = 0
    incompatible = 0
    for data in rows:
        values = data or {}
        value = values.get(field.field_name)
        if value not in (None, ""):
            filled += 1
        if field.required and value in (None, ""):
            missing_required += 1
        if not _field_value_is_compatible(field, value):
            incompatible += 1
    return {
        "record_count": total,
        "filled_count": filled,
        "missing_required_count": missing_required,
        "incompatible_count": incompatible,
    }
