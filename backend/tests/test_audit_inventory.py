"""An isolated audit inventory with no payload or account columns."""
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from scripts.audit_inventory import inventory


@pytest.mark.asyncio
async def test_inventory_scopes_batches_and_separates_unresolved_links():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE tenants (id INTEGER PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO tenants VALUES (1), (2), (3)"))
            await conn.execute(text("""CREATE TABLE audit_logs (
                id INTEGER PRIMARY KEY, tenant_id INTEGER, parent_event_id INTEGER, timestamp TEXT
            )"""))
            await conn.execute(text("""INSERT INTO audit_logs VALUES
                (1, 1, NULL, '2024-02-29T23:59:59.999999'),
                (2, 1, 1, '2024-03-01'),
                (3, 1, 1, NULL),
                (4, 1, NULL, '2024-02-02 01:02:03'),
                (5, 1, NULL, '2025-01-01'),
                (6, 1, NULL, NULL),
                (7, 1, NULL, '2025-02-29'),
                (8, 1, NULL, 'invalid'),
                (9, 1, NULL, '2026-03-01 24:00:00'),
                (10, 2, NULL, '2020-12-01'),
                (11, 2, 10, NULL),
                (12, 1, 6, '2024-01-01'),
                (13, 1, 7, NULL),
                (14, 1, 99, NULL),
                (15, 1, 2, NULL),
                (16, 1, 10, NULL),
                (17, 2, 1, NULL),
                (18, NULL, 2, NULL)
            """))
        async with engine.connect() as conn:
            assert await inventory(conn, 1) == dict(
                layout="sqlite", undated_roots=4, unresolved_details=7,
                months={"2024-02": {"roots": 2, "details": 2}, "2025-01": {"roots": 1, "details": 0}},
            )
            assert await inventory(conn, 2) == dict(
                layout="sqlite", undated_roots=0, unresolved_details=2,
                months={"2020-12": {"roots": 1, "details": 1}},
            )
            assert await inventory(conn, 3) == dict(
                layout="sqlite", undated_roots=0, unresolved_details=0, months={},
            )
            with pytest.raises(ValueError, match="Tenant not found"):
                await inventory(conn, 4)
            assert not conn.in_transaction()
    finally:
        await engine.dispose()
