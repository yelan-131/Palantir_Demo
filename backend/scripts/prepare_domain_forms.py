"""Check registered business tables before enabling traffic after migration 0061.

Run python -m scripts.prepare_domain_forms from backend/. Without --apply this
is read-only. With --apply the designer can add missing columns and indexes to
existing, exclusively registered tables in one transaction. Never creates tables.
"""
from __future__ import annotations

import argparse
import asyncio
import json

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.database_domains import domains_enabled, fixed_table_sql, physical_table_sql, require_form_ddl
from app.services.form_engine.physical import (
    _ensure_physical_form_table, domain_form_plan, verify_domain_forms,
)


async def _lock_target(db, change):
    """Pin the relation and reject a replacement, hidden rows or a foreign tenant."""
    form = change.form
    table = physical_table_sql(form.table_name)
    await db.execute(text(f"LOCK TABLE ONLY {table} IN ACCESS EXCLUSIVE MODE"))
    oid = await db.scalar(text("""
        SELECT c.oid FROM pg_catalog.pg_class c
        WHERE c.oid = pg_catalog.to_regclass(:name) AND c.relowner = CURRENT_USER::regrole
          AND NOT pg_catalog.row_security_active(c.oid)
          AND NOT EXISTS (SELECT FROM pg_catalog.pg_inherits h
                          WHERE h.inhparent = c.oid OR h.inhrelid = c.oid)
    """), {"name": table})
    if oid != change.oid:
        raise RuntimeError(f"Changed or restricted physical table for form {form.id}")
    foreign = await db.scalar(text(
        f"SELECT EXISTS (SELECT FROM {table} WHERE tenant_id IS DISTINCT FROM :tenant)"
    ), {"tenant": form.tenant_id})
    if foreign:
        raise RuntimeError(f"Unregistered tenant in physical table for form {form.id}")


async def prepare_domain_forms(sessions, *, apply: bool = False) -> dict:
    if not domains_enabled():
        raise RuntimeError("Requires PostgreSQL with DATABASE_SCHEMA_MODE=domains after migration 0061")
    async with sessions.begin() as db:
        if db.get_bind().dialect.name != "postgresql":
            raise RuntimeError("Requires PostgreSQL")
        if apply:
            require_form_ddl()
            await db.execute(text("SET LOCAL lock_timeout = '5s'"))
        else:
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        revisions = await db.scalar(text("SELECT array_agg(version_num::text) FROM public.alembic_version"))
        if revisions not in (["0061_domain_schemas"], ["0062_config_documents"]):
            raise RuntimeError("Expected Alembic revision 0061_domain_schemas or 0062_config_documents")
        if apply:
            # Prevent new bindings, draft edits and publications during preparation.
            registries = ", ".join(fixed_table_sql(name) for name in ("forms", "form_fields", "form_versions"))
            await db.execute(text(f"LOCK TABLE {registries} IN SHARE MODE"))
        plan = await domain_form_plan(db)
        if apply and plan:
            for change in plan:
                await _lock_target(db, change)
            for change in plan:
                await _ensure_physical_form_table(db, change.form, change.fields, allow_create=False)
            # IF NOT EXISTS can skip a name held by another relation. The code
            # index helper also tolerates legacy duplicates inside a savepoint.
            # Re-read actual columns, index flags and keys before committing.
            await verify_domain_forms(db)
    return {
        "mode": "apply" if apply else "dry-run",
        "ready": apply or not plan,
        "prepared": len(plan) if apply else 0,
        "changes": [
            {"form_id": item.form.id, "tenant_id": item.form.tenant_id, "table": item.form.table_name,
             "columns": item.missing_columns, "indexes": item.missing_indexes}
            for item in plan
        ],
    }


async def main(apply: bool) -> None:
    from app.database import AsyncSessionLocal, close_connections

    try:
        report = await prepare_domain_forms(AsyncSessionLocal, apply=apply)
        print(json.dumps(report, sort_keys=True))
        if not report["ready"]:
            raise SystemExit(1)
    except HTTPException as exc:
        raise SystemExit(exc.detail) from None
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except SQLAlchemyError as exc:
        raise SystemExit(f"{type(exc).__name__}: preparation failed. Check migration, privileges and locks.") from None
    finally:
        await close_connections()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", help="add verified missing columns and indexes")
    asyncio.run(main(parser.parse_args().apply))
