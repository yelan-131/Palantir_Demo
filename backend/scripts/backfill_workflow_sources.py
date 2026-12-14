"""Identify historical workflow sources after the source-column migration.

Run from backend/ with python scripts/backfill_workflow_sources.py [--tenant-id N].
The default is read-only. Only --apply --tenant-id N may write, one batch at a
time. Rerun after resolving skips. Never provision a missing business table.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections import Counter
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database_domains import business_schema, physical_table_sql
from app.services.form_engine.naming import PHYSICAL_FORM_STORAGE_MODES, _validate_physical_table_name


class Skip(ValueError):
    """An explicit reason safe to include in a report without the source payload."""


def _identifier(value):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,9}", value):
        value = int(value)
    if type(value) is not int or not 1 <= value <= 2_147_483_647:
        raise Skip("invalid_identifier")
    return value


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_nonfinite(_value):
    raise ValueError("non-finite JSON number")


def _source(row):
    try:
        state = json.loads(row.workflow_state, object_pairs_hook=_unique_keys, parse_constant=_reject_nonfinite)
    except (ValueError, TypeError, RecursionError):
        raise Skip("invalid_state") from None
    if not isinstance(state, dict) or not isinstance(state.get("variables", {}), dict):
        raise Skip("invalid_state")
    variables = state.get("variables", {})
    resource_type = state.get("resource_type")
    if resource_type not in (None, "", "dynamic_record"):
        raise Skip("other_resource")
    if variables.get("tenant_id") is not None and _identifier(variables["tenant_id"]) != row.tenant_id:
        raise Skip("tenant_conflict")
    form_id = variables.get("form_id")
    if form_id is not None:
        form_id = _identifier(form_id)
    ids = {_identifier(value) for value in (variables.get("record_id"), state.get("resource_id"))
           if value is not None}
    if len(ids) > 1:
        raise Skip("record_id_conflict")
    if not ids:
        if resource_type == "dynamic_record":
            raise Skip("missing_record_id")
        raise Skip("form_only" if form_id else "standalone")
    if not form_id and (resource_type != "dynamic_record" or state.get("resource_id") is None):
        raise Skip("missing_form_id")
    return form_id, ids.pop(), variables.get("form_code")


async def _check_physical_table(db, table_name, tenant_id):
    try:
        _validate_physical_table_name(tenant_id, table_name)
    except (HTTPException, ValueError):
        raise Skip("invalid_table_name") from None
    if len(table_name) > 63:
        raise Skip("invalid_table_name")
    if db.get_bind().dialect.name == "postgresql":
        columns = await db.scalars(text("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = :schema AND table_name = :name
        """), {"schema": business_schema(), "name": table_name})
    else:
        columns = await db.scalars(text("SELECT name FROM pragma_table_info(:name)"), {"name": table_name})
    if not {"id", "tenant_id", "deleted_at", "source_dynamic_record_id"}.issubset(columns):
        raise Skip("missing_table_or_columns")
    owners = await db.scalar(text("""
        SELECT count(*) FROM forms WHERE tenant_id = :tenant AND table_name = :name
    """), {"tenant": tenant_id, "name": table_name})
    if owners != 1:
        raise Skip("ambiguous_table")


async def _resolve(db, row, forms, lock):
    if row.valid_tenant is None or row.tenant_id <= 0:
        raise Skip("unknown_tenant")
    if row.valid_workflow is None:
        raise Skip("unknown_workflow")
    form_id, record_id, form_code = _source(row)
    params = {"tenant": row.tenant_id, "record": record_id, "workflow": row.workflow_id}
    # A materialized form may still have its original dynamic rows. Check these
    # even for explicit references to detect old/new primary key collisions.
    dynamic = (await db.execute(text("""
        SELECT form_id, deleted_at FROM dynamic_records
        WHERE tenant_id = :tenant AND id = :record
    """ + lock), params)).first()
    legacy = form_id is None
    if legacy:
        if not dynamic:
            raise Skip("unverified_dynamic_record")
        form_id = _identifier(dynamic.form_id)
        bound = await db.scalar(text("""
            SELECT id FROM workflow_bindings
            WHERE tenant_id = :tenant AND workflow_id = :workflow AND form_id = :form
            LIMIT 1
        """ + lock), {**params, "form": form_id})
        if not bound:
            raise Skip("missing_binding")

    if form_id not in forms:
        form = (await db.execute(text("""
            SELECT code, storage_mode, table_name FROM forms WHERE tenant_id = :tenant AND id = :form
        """ + lock), {**params, "form": form_id})).first()
        if not form:
            raise Skip("unknown_form")
        if form.storage_mode in PHYSICAL_FORM_STORAGE_MODES and form.table_name:
            await _check_physical_table(db, form.table_name, row.tenant_id)
        elif form.storage_mode != "dynamic" or form.table_name:
            raise Skip("ambiguous_storage")
        forms[form_id] = form
    form = forms[form_id]
    if form_code is not None and form_code != form.code:
        raise Skip("form_code_conflict")
    if form.storage_mode == "dynamic":
        if not dynamic or dynamic.form_id != form_id:
            raise Skip("missing_or_foreign_record")
        record = dynamic
    else:
        if legacy or (dynamic and dynamic.form_id == form_id):
            raise Skip("materialized_source")
        table = physical_table_sql(form.table_name)
        records = (await db.execute(text(f"""
            SELECT id, deleted_at, source_dynamic_record_id FROM {table}
            WHERE tenant_id = :tenant AND (id = :record OR source_dynamic_record_id = :record)
        """ + lock), params)).all()
        if not records:
            raise Skip("missing_or_foreign_record")
        if len(records) != 1 or records[0].source_dynamic_record_id is not None:
            raise Skip("materialized_source")
        record = records[0]
    if record.deleted_at is not None:
        raise Skip("deleted_record")
    return form_id, record_id


async def _write(db, row, form_id, record_id):
    # Raw SQL intentionally bypasses TimestampMixin.onupdate. Never touch the
    # state text, the original modification time or another writer's source.
    changed = await db.scalar(text("""
        UPDATE workflow_instances SET form_id = :form, record_id = :record
        WHERE id = :id AND tenant_id = :tenant AND workflow_id = :workflow
          AND form_id IS NULL AND record_id IS NULL
          AND workflow_state = :state AND status = :status
        RETURNING id
    """), {"form": form_id, "record": record_id, "id": row.id, "tenant": row.tenant_id,
           "workflow": row.workflow_id, "state": row.workflow_state, "status": row.status})
    if changed is None:
        current = (await db.execute(text("""
            SELECT form_id, record_id FROM workflow_instances WHERE tenant_id = :tenant AND id = :id
        """), {"tenant": row.tenant_id, "id": row.id})).first()
        if current and (current.form_id is not None or current.record_id is not None):
            raise Skip("concurrent_source")
        raise Skip("concurrent_change")


def _validate(tenant_id, batch_size, apply):
    if apply and tenant_id is None:
        raise ValueError("--apply requires --tenant-id")
    if tenant_id is not None:
        _identifier(tenant_id)
    if not 1 <= batch_size <= 1000:
        raise ValueError("--batch-size must be between 1 and 1000")


async def backfill(sessions, *, tenant_id=None, batch_size=200, apply=False, on_skip=None):
    """Scan a bounded range of IDs. sessions is an async_sessionmaker."""
    _validate(tenant_id, batch_size, apply)
    skipped = Counter()
    scanned = eligible = 0
    async with sessions() as db:
        tenants = [tenant_id] if tenant_id else (await db.scalars(text("""
            SELECT DISTINCT tenant_id FROM workflow_instances
            WHERE form_id IS NULL AND record_id IS NULL ORDER BY tenant_id
        """))).all()
    for tenant in tenants:
        scope = "w.tenant_id = :tenant" if tenant is not None else "w.tenant_id IS NULL"
        async with sessions() as db:
            last = await db.scalar(text(f"SELECT max(id) FROM workflow_instances w WHERE {scope}"),
                                   {"tenant": tenant})
        if last is None:
            continue
        for operator in ("IN", "NOT IN"):
            cursor = 0
            while cursor < last:
                async with sessions() as db:
                    postgres = db.get_bind().dialect.name == "postgresql"
                    if postgres and not apply:
                        await db.execute(text("SET TRANSACTION READ ONLY"))
                    rows = (await db.execute(text(f"""
                        SELECT w.id, w.tenant_id, w.workflow_id, w.workflow_state, w.status,
                               t.id AS valid_tenant, d.id AS valid_workflow
                        FROM workflow_instances w
                        LEFT JOIN tenants t ON t.id = w.tenant_id
                        LEFT JOIN workflow_defs d ON d.id = w.workflow_id AND d.tenant_id = w.tenant_id
                        WHERE {scope} AND w.id > :cursor AND w.id <= :last
                          AND w.form_id IS NULL AND w.record_id IS NULL
                          AND w.status {operator} ('pending','in_progress','running','processing')
                        ORDER BY w.id LIMIT :size
                    """), {"tenant": tenant, "cursor": cursor, "last": last, "size": batch_size})).all()
                    forms = {}
                    for row in rows:
                        scanned += 1
                        try:
                            source = await _resolve(db, row, forms, " FOR SHARE" if postgres and apply else "")
                            if apply:
                                await _write(db, row, *source)
                            eligible += 1
                        except Skip as exc:
                            skipped[str(exc)] += 1
                            if on_skip:
                                on_skip({"tenant_id": tenant, "instance_id": row.id, "reason": str(exc)})
                    if apply:
                        await db.commit()
                    if len(rows) < batch_size:
                        break
                    cursor = rows[-1].id
    return {"mode": "apply" if apply else "dry-run", "tenant_id": tenant_id, "scanned": scanned,
            "eligible": eligible, "updated": eligible if apply else 0, "skipped": dict(skipped)}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", type=int, action="append", metavar="N")
    parser.add_argument("--batch-size", type=int, default=200)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="inspect only (default)")
    mode.add_argument("--apply", action="store_true", help="write verified source IDs for one tenant")
    args = parser.parse_args(argv)
    if args.tenant_id:
        if len(args.tenant_id) != 1:
            parser.error("specify only one --tenant-id")
        args.tenant_id = args.tenant_id[0]
    try:
        _validate(args.tenant_id, args.batch_size, args.apply)
    except ValueError as exc:
        parser.error(str(exc))
    return args


async def main(args):
    from app.database import AsyncSessionLocal, close_connections

    try:
        report = await backfill(AsyncSessionLocal, tenant_id=args.tenant_id, batch_size=args.batch_size,
                                apply=args.apply, on_skip=lambda item: print(json.dumps(item)))
        print(json.dumps(report, sort_keys=True))
    except SQLAlchemyError as exc:
        # SQLAlchemy errors may include the state as a bound parameter.
        raise SystemExit(f"{type(exc).__name__}: batch failed. Check migration and database access.") from None
    finally:
        await close_connections()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
