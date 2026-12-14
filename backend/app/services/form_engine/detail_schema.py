"""PostgreSQL layout of an explicitly enabled editable-table field."""
from __future__ import annotations

import hashlib
import re

from sqlalchemy import text

from app.core.database_domains import physical_table_sql
from app.services.form_engine.naming import _physical_column_name, _validate_physical_table_name

ACTIVE = "detail_v1"
PAUSED = "detail_paused"
MARKERS = {
    ACTIVE: ("mf_row_version", "mf_schema_version"),
    PAUSED: ("mf_paused_row_version", "mf_paused_schema_version"),
}
RESERVED_COLUMNS = frozenset(MARKERS[ACTIVE] + MARKERS[PAUSED])
_TYPES = {"string": "text", "number": "numeric", "boolean": "boolean"}


class DetailSchemaError(RuntimeError):
    """A diagnostic that contains no business data."""


def detail_table_name(tenant_id, form_id, field_id):
    if any(type(n) is not int or not 1 <= n <= 2**31 - 1 for n in (tenant_id, form_id, field_id)):
        raise DetailSchemaError("Invalid tenant, form or detail field ID")
    return f"mf_d_{tenant_id}_{form_id}_{field_id}"


def detail_column_name(key):
    # The same alphabet as form_control_validation.design_errors. Keys are
    # also used as SQL string literals in immutable expressions, never labels.
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key):
        raise DetailSchemaError("Unsupported detail column key")
    name = "v_" + re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key).lower()
    if len(name) > 63:
        name = name[:50] + "_" + hashlib.sha256(key.encode()).hexdigest()[:12]
    return name


def detail_config(details):
    fields = []
    for field in details:
        columns = field.ui_config["typeSettings"]["columns"]
        if (not 1 <= len(columns) <= 50 or any(c["type"] not in _TYPES for c in columns)
                or len({detail_column_name(c["key"]) for c in columns}) != len(columns)):
            raise DetailSchemaError("Incompatible or colliding detail columns")
        fields.append(dict(field_id=field.id, name=field.field_name, columns=columns))
    return {"fields": fields}


def detail_shape(config):
    """Ignore presentation and validation changes that leave the storage layout intact."""
    return sorted((field["field_id"], field["name"], sorted((c["key"], c["type"]) for c in field["columns"]))
                  for field in config["fields"])


def _generated(column):
    key, kind = column["key"], column["type"]
    name = detail_column_name(key)
    sql_type = _TYPES[kind]
    raw = f"(payload ->> '{key}')"
    # The shared editable-table validator accepts empty optional inputs.
    value = raw if kind == "string" else f"CAST(NULLIF({raw}, '') AS {sql_type})"
    return (f'"{name}" {sql_type} GENERATED ALWAYS AS ({value}) STORED '
            f"CHECK (jsonb_typeof(payload -> '{key}') IN ('{kind}', 'null') OR {raw} = '')")


def embedded_array(field):
    column = _physical_column_name(field["name"])
    return f"""COALESCE(NULLIF(CAST(p."{column}" AS jsonb), 'null'::jsonb), '[]'::jsonb)"""


async def create_detail_table(db, tenant_id, form_id, base_name, field):
    """Called with the parent exclusively locked, only for absent relations."""
    name = detail_table_name(tenant_id, form_id, field["field_id"])
    parent = physical_table_sql(_validate_physical_table_name(tenant_id, base_name))
    table = physical_table_sql(name)
    generated = ",\n".join(_generated(column) for column in field["columns"])
    keys = ", ".join(f"'{column['key']}'" for column in field["columns"])
    await db.execute(text(f"""
        CREATE TABLE {table} (
            id SERIAL PRIMARY KEY,
            tenant_id integer NOT NULL CHECK (tenant_id = {tenant_id}),
            parent_id integer NOT NULL,
            line_no integer NOT NULL CHECK (line_no > 0),
            payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'
                AND payload - ARRAY[{keys}]::text[] = '{{}}'::jsonb),
            {generated},
            created_by integer REFERENCES iam.users(id),
            updated_by integer REFERENCES iam.users(id),
            created_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
            deleted_at timestamp,
            CONSTRAINT fk_{name}_parent FOREIGN KEY (tenant_id, parent_id)
                REFERENCES {parent} (tenant_id, id) ON DELETE RESTRICT
        )
    """))
    await db.execute(text(f"CREATE INDEX ix_{name}_parent ON {table} (tenant_id, parent_id)"))
    await db.execute(text(f"""
        CREATE UNIQUE INDEX uq_{name}_line ON {table} (tenant_id, parent_id, line_no)
        WHERE deleted_at IS NULL
    """))
    await backfill_details(db, tenant_id, form_id, base_name, field)


async def backfill_details(db, tenant_id, form_id, base_name, field, *, paused_new=False):
    parent = physical_table_sql(_validate_physical_table_name(tenant_id, base_name))
    table = physical_table_sql(detail_table_name(tenant_id, form_id, field["field_id"]))
    only_new = " AND p.mf_paused_row_version = 0" if paused_new else ""
    # Expand the original text inside PostgreSQL to preserve decimal precision.
    # A deleted parent hides its children. Their own deletion history is independent.
    await db.execute(text(f"""
        INSERT INTO {table}
            (tenant_id, parent_id, line_no, payload, created_by, updated_by, created_at, updated_at)
        SELECT p.tenant_id, p.id, item.pos, item.payload, p.created_by, p.updated_by, p.created_at, p.updated_at
        FROM {parent} p
        CROSS JOIN LATERAL jsonb_array_elements({embedded_array(field)})
            WITH ORDINALITY AS item(payload, pos)
        WHERE p.tenant_id = :tenant{only_new} ORDER BY p.id, item.pos
    """), {"tenant": tenant_id})


async def verify_detail_table(db, tenant_id, form_id, base_name, field, *, paused=False):
    """Reject a missing FK, a changed projection or a stale embedded copy before switching."""
    name = detail_table_name(tenant_id, form_id, field["field_id"])
    parent = physical_table_sql(_validate_physical_table_name(tenant_id, base_name))
    table = physical_table_sql(name)
    params = {"child": table, "parent": parent}
    valid = await db.scalar(text("""
        SELECT EXISTS (
            SELECT FROM pg_catalog.pg_constraint fk
            WHERE fk.conrelid = to_regclass(:child) AND fk.confrelid = to_regclass(:parent)
              AND fk.contype = 'f' AND fk.convalidated AND fk.confdeltype = 'r'
              AND (SELECT array_agg(a.attname::text ORDER BY k.pos)
                   FROM unnest(fk.conkey) WITH ORDINALITY k(num, pos)
                   JOIN pg_catalog.pg_attribute a ON a.attrelid = fk.conrelid AND a.attnum = k.num)
                  = ARRAY['tenant_id','parent_id']
              AND (SELECT array_agg(a.attname::text ORDER BY k.pos)
                   FROM unnest(fk.confkey) WITH ORDINALITY k(num, pos)
                   JOIN pg_catalog.pg_attribute a ON a.attrelid = fk.confrelid AND a.attnum = k.num)
                  = ARRAY['tenant_id','id']
        ) AND EXISTS (
            SELECT FROM pg_catalog.pg_index i
            WHERE i.indrelid = to_regclass(:child) AND i.indisunique AND i.indisvalid AND i.indisready
              AND i.indnkeyatts = 3 AND i.indexprs IS NULL
              AND btrim(pg_get_expr(i.indpred, i.indrelid, true), '() ') = 'deleted_at IS NULL'
              AND (SELECT array_agg(a.attname::text ORDER BY k.pos)
                   FROM unnest(i.indkey) WITH ORDINALITY k(num, pos)
                   JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.num
                   WHERE k.pos <= i.indnkeyatts) = ARRAY['tenant_id','parent_id','line_no']
        )
    """), params)
    columns = (await db.execute(text("""
        SELECT attname, format_type(atttypid, atttypmod)
        FROM pg_catalog.pg_attribute
        WHERE attrelid = to_regclass(:child) AND attgenerated = 's' AND NOT attisdropped
    """), params)).all()
    if not valid or dict(columns) != {detail_column_name(c["key"]): _TYPES[c["type"]] for c in field["columns"]}:
        raise DetailSchemaError("Missing or incompatible detail constraints or generated columns")
    # Check both directions, including parents with zero items and historical parents.
    # A zero version marks a parent inserted while paused. It may have
    # embedded lines but must not have *any* child history yet.
    existing = " AND p.mf_paused_row_version > 0" if paused else ""
    unexpected = " OR p.mf_paused_row_version = 0" if paused else ""
    drift = await db.scalar(text(f"""
        SELECT EXISTS (
            SELECT FROM {parent} p
            LEFT JOIN (
                SELECT parent_id, jsonb_agg(payload ORDER BY line_no) AS items,
                       min(line_no) = 1 AND max(line_no) = count(*) AS contiguous
                FROM {table} WHERE tenant_id = :tenant AND deleted_at IS NULL GROUP BY parent_id
            ) d ON d.parent_id = p.id
            WHERE p.tenant_id = :tenant{existing} AND (d.contiguous IS FALSE OR
                  {embedded_array(field)} IS DISTINCT FROM COALESCE(d.items, '[]'::jsonb))
        ) OR EXISTS (
            SELECT FROM {table} d LEFT JOIN {parent} p ON p.tenant_id = d.tenant_id AND p.id = d.parent_id
            WHERE d.tenant_id IS DISTINCT FROM :tenant OR p.id IS NULL{unexpected}
        )
    """), {"tenant": tenant_id})
    if drift:
        raise DetailSchemaError("Detail projection mismatch. Preserve both copies and reconcile before switching")
