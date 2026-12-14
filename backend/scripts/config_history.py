"""Read-only JSON Lines history of a single tenant-owned configuration.

From backend/ run python -m scripts.config_history --tenant-id 3 --kind workflow --id 42.
Only consecutive, valid versions have change counts. A missing optional workflow
form_config contributes no keys. Pages use their publication row creation time.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from app.core.config_documents import DOCUMENTS_V1, same_document
from app.core.database_domains import domains_enabled, fixed_table_sql

SOURCES = {
    "workflow": ("workflow_defs", "workflow_def_versions", "workflow_id"),
    "form": ("forms", "form_versions", "form_id"),
    "page": ("component_pages", "component_page_versions", "page_id"),
}
STATUSES = {"draft", "published", "active", "archived", "inactive", "disabled", "deprecated"}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", type=int, required=True, action="append")
    parser.add_argument("--kind", choices=SOURCES, required=True, action="append")
    parser.add_argument("--id", type=int, required=True, action="append")
    args = parser.parse_args(argv)
    if any(len(values) != 1 for values in vars(args).values()):
        parser.error("Specify a single tenant, kind and parent ID")
    args.tenant_id, args.kind, args.id = args.tenant_id[0], args.kind[0], args.id[0]
    if not all(1 <= number <= 2**31 - 1 for number in (args.tenant_id, args.id)):
        parser.error("IDs must be positive 32-bit integers")
    return args


def _query(kind, postgres):
    def relation(name):
        if not postgres:
            return f'"main"."{name}"'
        return fixed_table_sql(name) if domains_enabled() else f'"public"."{name}"'

    parent, table, foreign_key = SOURCES[kind]
    _, column = DOCUMENTS_V1[table]
    status = "'published'" if kind == "page" else "v.status"
    timestamp = "v.created_at" if kind == "page" else "COALESCE(v.published_at, v.created_at)"
    extra = ", CAST(v.form_config AS TEXT)" if kind == "workflow" else ""
    # Text preserves duplicate keys in JSON columns and legacy workflow strings.
    return text(f"""
        SELECT v.version, {timestamp} AS published_at, {status} AS status, v.published_by,
               count(*) OVER (PARTITION BY v.version) AS copies, CAST(v.{column} AS TEXT){extra}
        FROM {relation(parent)} p
        JOIN {relation('tenants')} t ON t.id = p.tenant_id
        JOIN {relation(table)} v ON v.{foreign_key} = p.id AND v.tenant_id = p.tenant_id
        WHERE p.tenant_id = :tenant AND p.id = :parent
        ORDER BY v.version, v.id
    """)


class DuplicateKey(ValueError):
    pass


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise DuplicateKey
    return obj


def _documents(columns):
    keys = {}
    for slot, raw in enumerate(columns):
        if slot == 1 and raw is None:
            continue
        try:
            obj = json.loads(raw, object_pairs_hook=_unique)
            json.dumps(obj, allow_nan=False)  # Reject non-finite numbers, including 1e999.
        except DuplicateKey:
            return None, "duplicate_key"
        except (ValueError, TypeError, RecursionError):
            return None, "invalid_json"
        if not isinstance(obj, dict):
            return None, "non_object"
        # Equal key names in workflow config and form_config are independent.
        keys.update({(slot, key): value for key, value in obj.items()})
    return keys, None


def _changes(before, after):
    return dict(added=len(after.keys() - before.keys()), removed=len(before.keys() - after.keys()),
                changed=sum(not same_document(before[k], after[k]) for k in before.keys() & after.keys()))


async def history(conn, *, tenant_id, kind, parent_id, batch_size=64):
    postgres = conn.dialect.name == "postgresql"
    if postgres:
        await conn.execute(text("SET TRANSACTION READ ONLY"))
    elif conn.dialect.name != "sqlite":
        raise ValueError("Unsupported database")
    previous, number = None, 0
    async with conn.stream(_query(kind, postgres), {"tenant": tenant_id, "parent": parent_id},
                           execution_options={"yield_per": batch_size}) as rows:
        async for row in rows:
            if type(row.version) is not int or row.version < 1:
                raise ValueError("Invalid version number")
            current, reason = _documents(row[5:])
            if row.copies > 1:
                current, reason = None, "duplicate_version"
            missing = max(0, row.version - number - 1)
            if missing:
                reason = reason or "missing_versions"
            elif previous is None:
                reason = reason or ("previous_invalid" if number else "first_version")
            try:
                stamp = datetime.fromisoformat(str(row.published_at)).isoformat()
            except ValueError:
                stamp = None
            yield dict(tenant_id=tenant_id, kind=kind, id=parent_id, version=row.version,
                       published_at=stamp, status=row.status if row.status in STATUSES else "unknown",
                       published_by=row.published_by if type(row.published_by) is int else None,
                       missing_before=missing, reason=reason,
                       changes=None if reason else _changes(previous, current))
            previous, number = current, row.version


async def main(args):
    try:
        if settings.DATABASE_BACKEND.lower() == "sqlite":
            path = Path(settings.SQLITE_DB_PATH or Path(__file__).resolve().parents[1] / "manufoundry.db")
            url = f"sqlite+aiosqlite:///{path.resolve().as_uri()}?mode=ro&uri=true"
        else:
            url = settings.DATABASE_URL
        engine = create_async_engine(url, hide_parameters=True)
        try:
            found = False
            async with engine.connect() as conn:
                async for item in history(conn, tenant_id=args.tenant_id, kind=args.kind, parent_id=args.id):
                    print(json.dumps(item))
                    found = True
            if not found:
                raise SystemExit("No version history found for this tenant and object")
        finally:
            await engine.dispose()
    except Exception:
        # Driver errors can include connection details, SQL values or raw documents.
        raise SystemExit("History unavailable. Check schema, version numbers and read access.") from None


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
