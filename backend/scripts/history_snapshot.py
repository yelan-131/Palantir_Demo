"""Shared read-only connection, schema resolution and scope for maintenance reports."""
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from app.core.database_domains import TABLE_DOMAINS


REVISIONS = {"0060_form_tenant_keys": "public", "0061_domain_schemas": "domains",
             "0062_config_documents": "domains"}


def valid_id(value):
    return type(value) is int and 1 <= value <= 2**31 - 1


def table_sql(name, layout):
    schema = {"sqlite": "main", "public": "public", "domains": TABLE_DOMAINS[name]}[layout]
    return f'"{schema}"."{name}"'


async def _start(conn):
    if conn.dialect.name == "sqlite":
        await conn.execute(text("BEGIN"))
        return "sqlite"
    if conn.dialect.name != "postgresql":
        raise ValueError("Unsupported database")
    for sql in ("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
                "SET LOCAL search_path = pg_catalog", "SET LOCAL row_security = off",
                "SET LOCAL lock_timeout = '3s'", "SET LOCAL statement_timeout = '60s'"):
        await conn.execute(text(sql))
    revision = (await conn.execute(text('SELECT version_num FROM "public"."alembic_version"'))).scalar_one()
    if revision not in REVISIONS:
        raise ValueError("Unsupported schema revision")
    return REVISIONS[revision]


def source_engine():
    if settings.DATABASE_BACKEND.lower() == "sqlite":
        path = Path(settings.SQLITE_DB_PATH or Path(__file__).resolve().parents[1] / "manufoundry.db")
        url = f"sqlite+aiosqlite:///{path.resolve().as_uri()}?mode=ro&uri=true"
    else:
        url = settings.DATABASE_URL
    return create_async_engine(url, hide_parameters=True)


@asynccontextmanager
async def snapshot(conn, tenant_id):
    """Resolve a single tenant inside the same snapshot used for every report query."""
    if not valid_id(tenant_id):
        raise ValueError("Invalid tenant ID")
    if conn.in_transaction():
        raise ValueError("A fresh connection is required")
    try:
        layout = await _start(conn)
        tenant = text(f'SELECT 1 FROM {table_sql("tenants", layout)} WHERE id = :tenant')
        if await conn.scalar(tenant, {"tenant": tenant_id}) != 1:
            raise ValueError("Tenant not found")
        yield layout
    finally:
        await conn.rollback()
