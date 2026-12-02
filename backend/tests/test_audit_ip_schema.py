import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.database import _ensure_sqlite_audit_columns


MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0056_audit_ip_address.py"


def test_audit_ip_migration_keeps_existing_rows_and_is_idempotent():
    spec = importlib.util.spec_from_file_location("audit_ip_migration", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, action VARCHAR(50))"))
        connection.execute(text("INSERT INTO audit_logs (id, action) VALUES (1, 'old_event')"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            assert connection.execute(text("SELECT action, ip_address FROM audit_logs")).one() == ("old_event", None)
            column = next(column for column in inspect(connection).get_columns("audit_logs") if column["name"] == "ip_address")
            assert column["nullable"] and column["type"].length == 45
            connection.execute(text("UPDATE audit_logs SET ip_address = '2001:db8::1' WHERE id = 1"))
            migration.downgrade()
        assert connection.execute(text("SELECT id, action FROM audit_logs")).one() == (1, "old_event")
        assert {column["name"] for column in inspect(connection).get_columns("audit_logs")} == {"id", "action"}
    engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_audit_startup_adds_the_ip_column_without_backfilling_history():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, tenant_id INTEGER)"))
            await connection.execute(text("INSERT INTO audit_logs (id, tenant_id) VALUES (1, 1)"))
            await _ensure_sqlite_audit_columns(connection)
            await _ensure_sqlite_audit_columns(connection)
            row = (await connection.execute(text("SELECT id, tenant_id, ip_address FROM audit_logs"))).one()
            assert row == (1, 1, None)
    finally:
        await engine.dispose()
