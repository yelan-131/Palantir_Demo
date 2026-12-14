"""Preview or switch one published physical form on PostgreSQL 16 after revision 0062.

Run python -m scripts.manage_form_details --tenant-id 3 --form-id 42 from backend/.
Add --apply to commit, or --revert to preview pausing detail storage. Both directions
verify the original arrays. Never drop child tables, discard history or overwrite drift.
"""
from __future__ import annotations

import argparse
import asyncio
import json

from fastapi import HTTPException
from sqlalchemy import text

from app.core.config_documents import DOCUMENT_REVISION
from app.core.database_domains import domains_enabled, physical_table_sql, require_form_ddl
from app.services import field_uniqueness
from app.services.form_engine.detail_schema import (
    ACTIVE, MARKERS, PAUSED, RESERVED_COLUMNS, DetailSchemaError,
    backfill_details, create_detail_table, detail_config, detail_shape, detail_table_name, verify_detail_table,
)
from app.services.form_engine.naming import PHYSICAL_FORM_STORAGE_MODES, _physical_column_name
from app.services.form_engine.physical import _domain_table_catalog
from app.services.workflow_views import ACTIONABLE_INSTANCE_STATUSES
from scripts import assess_form_details as assessment


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", type=int, action="append", required=True)
    parser.add_argument("--form-id", type=int, action="append", required=True)
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--revert", action="store_true")
    args = parser.parse_args(argv)
    if len(args.tenant_id) != 1 or len(args.form_id) != 1:
        parser.error("Specify exactly one tenant and one form")
    args.tenant_id, args.form_id = args.tenant_id[0], args.form_id[0]
    try:
        assessment._check_args(args.tenant_id, args.form_id, args.batch_size)
    except assessment.AssessmentError as exc:
        parser.error(str(exc))
    return args


async def _prepare(db, tenant_id, apply):
    if db.get_bind().dialect.name != "postgresql" or not domains_enabled():
        raise DetailSchemaError("Requires PostgreSQL with DATABASE_SCHEMA_MODE=domains")
    require_form_ddl()
    if not apply:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    await db.execute(text("SET LOCAL row_security = off"))
    await db.execute(text("SET LOCAL lock_timeout = '5s'"))
    if await db.scalar(text("SELECT current_setting('server_version_num')::int")) < 160000:
        raise DetailSchemaError("PostgreSQL 16 or later is required for JSON validation")
    versions = await db.scalar(text("SELECT array_agg(version_num::text) FROM public.alembic_version"))
    if versions != [DOCUMENT_REVISION]:
        raise DetailSchemaError("Expected Alembic revision 0062_config_documents")
    if not await db.scalar(text("""
        SELECT has_schema_privilege('business','CREATE') AND NOT rolsuper AND NOT rolbypassrls
        FROM pg_catalog.pg_roles WHERE rolname = current_user
    """)):
        raise DetailSchemaError("Run as the designer that owns the registered physical table")
    if apply:
        await field_uniqueness.lock(db, tenant_id)
        await db.execute(text("""
            LOCK TABLE studio.forms, studio.form_versions, studio.form_fields,
                       workflow.workflow_instances, workflow.workflow_bindings IN SHARE MODE
        """))
        await db.execute(text("LOCK TABLE studio.form_physical_tables IN SHARE ROW EXCLUSIVE MODE"))


async def _layout(db, name, apply):
    table = physical_table_sql(name)
    if apply:
        await db.execute(text(f"LOCK TABLE ONLY {table} IN ACCESS EXCLUSIVE MODE"))
    tables, indexes = await _domain_table_catalog(db, [name])
    owned = await db.scalar(text("""
        SELECT relowner = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user)
               AND NOT relrowsecurity AND relpersistence = 'p'
        FROM pg_catalog.pg_class WHERE oid = to_regclass(:table)
    """), {"table": table})
    usable = [i for i in indexes[name].values() if i.usable]
    if not owned or name not in tables or not any(i.is_primary and i.key_columns == ["id"] for i in usable):
        raise DetailSchemaError("Expected an ordinary designer-owned table with an ID primary key")
    return set(tables[name].columns), usable


async def _registration(db, form, params):
    args = {**params, "base": form.table_name}
    if await db.scalar(text("SELECT count(*) FROM studio.forms WHERE table_name = :base"), args) != 1:
        raise DetailSchemaError("The physical parent must be exclusive to this form and tenant")
    rows = (await db.execute(text("""
        SELECT id, tenant_id, form_id, base_table_name, status, schema_version, part_count, config::text AS config
        FROM studio.form_physical_tables WHERE form_id = :form OR base_table_name = :base
    """), args)).all()
    if not rows:
        return None
    row = rows[0]
    if (len(rows) != 1 or row.tenant_id != params["tenant"] or row.form_id != params["form"]
            or row.base_table_name != form.table_name or row.status not in MARKERS
            or not 1 <= row.schema_version <= form.version):
        raise DetailSchemaError("Conflicting physical table registration")
    return row


async def _check_approvals(db, parent, params):
    # Also cover legacy instances created before form_id was dual-written.
    blocked = await db.scalar(text(f"""
        WITH candidates AS (
            SELECT form_id, workflow_id, CASE WHEN workflow_state IS JSON OBJECT WITH UNIQUE KEYS
                   THEN CAST(workflow_state AS jsonb) END AS state
            FROM workflow.workflow_instances
            WHERE tenant_id = :tenant AND status = ANY(CAST(:statuses AS text[]))
        )
        SELECT EXISTS (
            SELECT FROM candidates i
            WHERE i.form_id = :form OR i.state #>> '{{variables,form_id}}' = CAST(:form AS integer)::text
               OR (i.form_id IS NULL AND i.state #>> '{{variables,form_id}}' IS NULL AND EXISTS (
                    SELECT FROM workflow.workflow_bindings b WHERE b.tenant_id = :tenant
                      AND b.workflow_id = i.workflow_id AND b.form_id = :form))
        ) OR EXISTS (
            SELECT FROM {parent} WHERE tenant_id = :tenant AND deleted_at IS NULL
              AND lower(record_status) IN ('pending','running','in_progress','processing','submitted','reviewing')
        )
    """), {**params, "statuses": sorted(ACTIONABLE_INSTANCE_STATUSES)})
    if blocked:
        raise DetailSchemaError("Resolve open approvals for this form before switching detail storage")


async def _measure(db, parent, projection, details, tenant_id, batch_size):
    counts = [assessment._counts() for _ in details]
    # Validate actual JSONB input as well as the business rules. Valid JSON text
    # can contain escape sequences or numbers PostgreSQL cannot store in JSONB.
    compatible = " AND ".join(f"({col} IS NULL OR pg_input_is_valid({col}, 'jsonb'))" for col in projection)
    # Exhausting an asyncpg cursor can leave an active portal that blocks
    # ALTER TABLE in the same transaction. Fetch bounded pages instead.
    active = deleted = 0
    cursor = None
    while True:
        rows = (await db.execute(text(f"""
            SELECT id, deleted_at IS NOT NULL, {compatible}, {', '.join(projection)}
            FROM {parent} WHERE tenant_id = :tenant AND (CAST(:cursor AS int) IS NULL OR id > :cursor)
            ORDER BY id LIMIT :size
        """), {"tenant": tenant_id, "cursor": cursor, "size": batch_size})).all()
        for row in rows:
            if not row[2] or not all(assessment._measure(metric, field, raw, True)
                                     for metric, field, raw in zip(counts, details, row[3:])):
                raise DetailSchemaError("Invalid embedded details. Review scripts.assess_form_details")
            deleted += int(row[1])
            active += int(not row[1])
        if len(rows) < batch_size:
            break
        cursor = rows[-1].id
    return dict(active=active, deleted=deleted, detail_rows=sum(c["array_items"] for c in counts))


async def _preflight(db, parent, columns, indexes, row, config, params, apply):
    tenant, form = params["tenant"], params["form"]
    unique = any(i.is_unique and i.key_columns == ["tenant_id", "id"] for i in indexes)
    markers = columns & RESERVED_COLUMNS
    if row is None:
        if markers:
            raise DetailSchemaError("Unregistered parent version columns")
    else:
        if (markers != set(MARKERS[row.status]) or not unique or row.part_count != len(config["fields"])
                or detail_shape(assessment._decode(row.config)) != detail_shape(config)):
            raise DetailSchemaError("Registered parent or published detail shape has changed")
        version, schema = MARKERS[row.status]
        valid = await db.scalar(text(f"""
            SELECT count(*) = 2 FROM pg_catalog.pg_attribute
            WHERE attrelid = to_regclass(:parent) AND NOT attisdropped AND attnotnull AND atthasdef
              AND ((attname = '{version}' AND atttypid = 'bigint'::regtype)
                OR (attname = '{schema}' AND atttypid = 'integer'::regtype))
        """), {"parent": parent})
        minimum = 0 if row.status == PAUSED else 1
        if not valid or await db.scalar(text(f"SELECT EXISTS (SELECT FROM {parent} WHERE {version} < {minimum} OR {schema} < 1)")):
            raise DetailSchemaError("Invalid parent version columns")
    for field in config["fields"]:
        name = detail_table_name(tenant, form, field["field_id"])
        if row:
            _, child_indexes = await _layout(db, name, apply)
            if not any(i.key_columns == ["tenant_id", "parent_id"] for i in child_indexes):
                raise DetailSchemaError("Missing detail parent index")
            await verify_detail_table(db, tenant, form, row.base_table_name, field, paused=row.status == PAUSED)
        elif await db.scalar(text("SELECT to_regclass(:child) IS NOT NULL"), {"child": physical_table_sql(name)}):
            raise DetailSchemaError("Unregistered detail table name already in use")
    return unique


async def _activate(db, form, parent, config, params, unique):
    tenant, owner = params["tenant"], params["form"]
    await db.execute(text(f"""
        ALTER TABLE {parent} ADD COLUMN mf_row_version bigint NOT NULL DEFAULT 1,
          ADD COLUMN mf_schema_version integer NOT NULL DEFAULT {form.version}
    """))
    if not unique:
        await db.execute(text(f"CREATE UNIQUE INDEX uq_mf_p_{tenant}_{owner} ON {parent} (tenant_id, id)"))
    for field in config["fields"]:
        await create_detail_table(db, tenant, owner, form.table_name, field)
        await verify_detail_table(db, tenant, owner, form.table_name, field)
    await db.execute(text("""
        INSERT INTO studio.form_physical_tables
            (tenant_id, form_id, base_table_name, part_count, schema_version, status, config)
        VALUES (:tenant, :form, :base, :count, :version, :status, CAST(:config AS json))
    """), {**params, "base": form.table_name, "count": len(config["fields"]), "version": form.version,
           "status": ACTIVE, "config": json.dumps(config, allow_nan=False)})


async def _switch(db, row, parent, params, version, target, config):
    if target == ACTIVE:
        for field in config["fields"]:
            await backfill_details(db, params["tenant"], params["form"], row.base_table_name, field, paused_new=True)
    # Preserve all IDs, historical lines and old versions across a pause. A
    # client carrying an old optimistic version must reload after resumption.
    for old, new in zip(MARKERS[row.status], MARKERS[target]):
        await db.execute(text(f"ALTER TABLE {parent} RENAME COLUMN {old} TO {new}"))
    if target == ACTIVE:
        await db.execute(text(f"""
            ALTER TABLE {parent} ALTER COLUMN mf_row_version SET DEFAULT 1,
                                 ALTER COLUMN mf_schema_version SET DEFAULT {version}
        """))
        await db.execute(text(f"""
            UPDATE {parent} SET mf_row_version = mf_row_version + 1,
                mf_schema_version = CASE WHEN mf_row_version = 0 THEN :version ELSE mf_schema_version END
            WHERE tenant_id = :tenant
        """), {**params, "version": version})
        for field in config["fields"]:
            await verify_detail_table(db, params["tenant"], params["form"], row.base_table_name, field)
    else:
        # Only new parents get zero. Existing identities are never guessed
        # from array positions, even when the embedded values look similar.
        await db.execute(text(f"ALTER TABLE {parent} ALTER COLUMN mf_paused_row_version SET DEFAULT 0"))
    result = await db.execute(text("""
        UPDATE studio.form_physical_tables SET status = :target, updated_at = CURRENT_TIMESTAMP
        WHERE tenant_id = :tenant AND form_id = :form AND id = :id AND status = :expected
    """), {**params, "target": target, "id": row.id, "expected": row.status})
    if result.rowcount != 1:
        raise DetailSchemaError("Concurrent detail registration change")


async def manage_form_details(sessions, *, tenant_id, form_id, apply=False, revert=False, batch_size=200):
    assessment._check_args(tenant_id, form_id, batch_size)
    params = {"tenant": tenant_id, "form": form_id}
    target = PAUSED if revert else ACTIVE
    async with sessions.begin() as db:
        await _prepare(db, tenant_id, apply)
        form, fields, details = await assessment._publication(db, True, params)
        if form.storage_mode not in PHYSICAL_FORM_STORAGE_MODES or not details or form.version < 1:
            raise DetailSchemaError("Expected a published physical parent with editable tables")
        parent, projection, _ = await assessment._source(db, True, params, form, fields, details)
        if any(_physical_column_name(f.field_name) in RESERVED_COLUMNS for f in fields):
            raise DetailSchemaError("A published field collides with parent version columns")
        row = await _registration(db, form, params)
        if not row and revert:
            raise DetailSchemaError("No detail registration to pause")
        columns, indexes = await _layout(db, form.table_name, apply)
        if await db.scalar(text(f"SELECT EXISTS (SELECT FROM {parent} WHERE tenant_id IS DISTINCT FROM :tenant)"), params):
            raise DetailSchemaError("Foreign or missing tenant in physical parent")
        await _check_approvals(db, parent, params)
        config = detail_config(details)
        counts = await _measure(db, parent, projection, details, tenant_id, batch_size)
        unique = await _preflight(db, parent, columns, indexes, row, config, params, apply)
        previous = row.status if row else None
        if apply and not row:
            await _activate(db, form, parent, config, params, unique)
        elif apply and previous != target:
            await _switch(db, row, parent, params, form.version, target, config)
    return dict(mode="apply" if apply else "dry-run", tenant_id=tenant_id, form_id=form_id,
                published_version=form.version, previous=previous, target=target,
                changed=apply and previous != target, fields=len(details), **counts)


async def main(args):
    from app.database import AsyncSessionLocal, close_connections

    try:
        print(json.dumps(await manage_form_details(AsyncSessionLocal, **vars(args)), sort_keys=True))
    except (DetailSchemaError, assessment.AssessmentError) as exc:
        raise SystemExit(str(exc)) from None
    except HTTPException:
        raise SystemExit("Check designer DDL settings and physical identifiers") from None
    except Exception:
        raise SystemExit("Detail operation failed. Check privileges, locks, registration and embedded data") from None
    finally:
        await close_connections()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
