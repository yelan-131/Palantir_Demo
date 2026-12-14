"""Audit one tenant and group on PostgreSQL 16. Only --apply writes, one batch per transaction."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config_documents import (
    DOCUMENT_REVISION, DOCUMENTS_V1, GROUPS, same_document, verify_document_storage,
)
from app.core.database_domains import domains_enabled, fixed_table_sql


def _table(name):
    return fixed_table_sql(name) if domains_enabled() else f'public."{name}"'


def _batch_sql(table, name, installed):
    shadow = f"{name}_jsonb::text" if installed else "NULL::text"
    # Keep JSON text intact for duplicate-key detection. Casting a JSON column
    # directly to JSONB before checking it would erase those duplicates.
    return text(f"""
        WITH batch AS MATERIALIZED (
            SELECT id, {name}::text AS raw, {shadow} AS stored
            FROM {_table(table)}
            WHERE tenant_id=:tenant AND id>CAST(:after AS bigint) AND id<=:stop
            ORDER BY id LIMIT :size
        ), classified AS MATERIALIZED (
            SELECT *, CASE
                WHEN raw IS NULL THEN 'sql_null'
                WHEN btrim(raw, E' \n\t\r') = '' THEN 'blank'
                WHEN raw IS NOT JSON THEN 'invalid_json'
                WHEN raw IS NOT JSON OBJECT THEN 'not_object'
                WHEN NOT pg_input_is_valid(raw, 'jsonb') THEN 'unsupported'
                WHEN raw IS NOT JSON OBJECT WITH UNIQUE KEYS THEN 'duplicate_keys'
                ELSE 'valid'
            END AS kind FROM batch
        )
        SELECT id, kind, raw, stored,
               CASE WHEN kind='valid' THEN raw::jsonb::text END AS normalized
        FROM classified ORDER BY id
    """)


def _classify(row):
    if row.kind != "valid":
        return "mismatch" if row.stored is not None else row.kind
    try:
        raw = json.loads(row.raw)
        normalized = json.loads(row.normalized)
        if not same_document(raw, normalized):
            return "representation_change"
        if row.stored is None:
            return "pending"
        return "matched" if same_document(raw, json.loads(row.stored)) else "mismatch"
    except (ValueError, RecursionError):
        return "unsupported"


async def _begin(db, *, write):
    if not write:
        await db.execute(text("SET TRANSACTION READ ONLY"))
    await db.execute(text("SET LOCAL lock_timeout = '3s'"))
    await db.execute(text("SET LOCAL statement_timeout = '60s'"))
    await db.execute(text("SET LOCAL row_security = off"))


async def audit_documents(sessions, *, tenant_id, group, apply=False, batch_size=200):
    if group not in GROUPS or not 1 <= tenant_id <= 2_147_483_647 or not 1 <= batch_size <= 1000:
        raise ValueError("Select one tenant, one document group and a batch size between 1 and 1000")
    params = {"tenant": tenant_id, "size": batch_size}
    targets = {table: name for table, (owner, name) in DOCUMENTS_V1.items() if owner == group}
    async with sessions.begin() as db:
        if db.get_bind().dialect.name != "postgresql":
            raise ValueError("Requires PostgreSQL 16 or later")
        await _begin(db, write=False)
        if int(await db.scalar(text("SHOW server_version_num"))) < 160000:
            raise ValueError("Requires PostgreSQL 16 or later")
        revisions = (await db.scalars(text("SELECT version_num FROM public.alembic_version"))).all()
        allowed = {"0061_domain_schemas", DOCUMENT_REVISION} if domains_enabled() else {"0060_form_tenant_keys"}
        if len(revisions) != 1 or revisions[0] not in allowed:
            raise ValueError("Check database layout and Alembic revision")
        installed = revisions == [DOCUMENT_REVISION]
        if apply and not installed:
            raise ValueError("Apply requires migration 0062 in domains mode")
        if installed:
            await verify_document_storage(db, {group})
        if not await db.scalar(text(f"SELECT 1 FROM {_table('tenants')} WHERE id=:tenant"), params):
            raise ValueError("Unknown tenant")
        limits = {table: await db.scalar(text(
            f"SELECT max(id) FROM {_table(table)} WHERE tenant_id=:tenant"
        ), params) for table in targets}

    report = {"revision": revisions[0], "tenant_id": tenant_id, "group": group,
              "mode": "apply" if apply else "dry-run", "ready": installed, "tables": {}}
    for table, name in targets.items():
        query = _batch_sql(table, name, installed)
        params.update(after=-2_147_483_649, stop=limits[table])
        totals = Counter(total=0, filled=0)
        while params["stop"] is not None and params["after"] < params["stop"]:
            async with sessions.begin() as db:
                await _begin(db, write=apply)
                rows = (await db.execute(query, params)).all()
                if not rows:
                    break
                pending = []
                for row in rows:
                    status = _classify(row)
                    totals["total"] += 1
                    totals[status] += 1
                    if status == "pending":
                        pending.append(row.id)
                if apply and pending:
                    # Let the trigger derive the projection from the current source under
                    # the row lock. Never write old payloads or overwrite a concurrent fill.
                    result = await db.execute(text(f"""
                        UPDATE {_table(table)} SET {name}_jsonb=NULL
                        WHERE tenant_id=:tenant AND id=ANY(CAST(:ids AS integer[])) AND {name}_jsonb IS NULL
                        RETURNING {name}_jsonb = {name}::text::jsonb AS ready
                    """), {"tenant": tenant_id, "ids": pending})
                    written = result.scalars().all()
                    if not all(written):
                        raise RuntimeError("Projection not synchronized, current batch rolled back")
                    totals["filled"] += len(written)
                    totals["pending"] -= len(pending)
                    if len(written) != len(pending):
                        totals["concurrent_change"] += len(pending) - len(written)
                params["after"] = rows[-1].id
        report["tables"][table] = dict(totals)
        if totals["total"] != totals["matched"] + totals["filled"] + totals["sql_null"]:
            report["ready"] = False
    return report


async def main(args):
    from app.database import AsyncSessionLocal, close_connections

    try:
        result = await audit_documents(AsyncSessionLocal, **vars(args))
        print(json.dumps(result, sort_keys=True))
        if not result["ready"]:
            raise SystemExit(1)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
    except SQLAlchemyError as exc:
        raise SystemExit(f"{type(exc).__name__}: check revision, grants and locks, then rerun the preview") from None
    finally:
        await close_connections()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", required=True, type=int, action="append")
    parser.add_argument("--group", required=True, choices=GROUPS, action="append")
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if len(args.tenant_id) != 1 or len(args.group) != 1:
        parser.error("Specify exactly one tenant and one group")
    args.tenant_id, args.group = args.tenant_id[0], args.group[0]
    return args


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
