"""Logical storage and retention scopes on a disposable read-only SQLite source."""
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine

from app.services.database_inventory import collect_inventory
from scripts.audit_inventory import inventory
from scripts.retention_policy import Policy


AS_OF = date(2026, 12, 13)
RULES = Policy(1, 1, False, 3, 36, 2, ("2023-02",))


@pytest_asyncio.fixture
async def source(tmp_path):
    path = tmp_path / "counts.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE tenants(id INTEGER PRIMARY KEY);
            INSERT INTO tenants VALUES (1), (2), (3);
            CREATE TABLE audit_logs(id INTEGER PRIMARY KEY, tenant_id INTEGER, parent_event_id INTEGER,
                timestamp TEXT, old_values TEXT, new_values TEXT);
            INSERT INTO audit_logs VALUES
                (1, 1, NULL, '2022-01-31 23:59:59.999999', '发布', NULL),
                (2, 1, 1, '2026-12-13', NULL, '🍎'),
                (3, 1, 1, NULL, 'A', 'B'),
                (4, 1, NULL, '2023-02-01', NULL, NULL),
                (5, 1, NULL, '2026-08-01', NULL, 'cold-value'),
                (6, 1, NULL, '2026-09-01', '热', NULL),
                (7, 1, NULL, NULL, 'undated', NULL),
                (8, 1, 7, '2026-06-01', 'orphan', NULL),
                (9, 1, 10, '2026-02-01', 'foreign-parent', NULL),
                (10, 2, NULL, '2026-11-01', 'foreign-secrets', NULL),
                (11, 2, 1, NULL, NULL, 'another-secret'),
                (12, NULL, 1, NULL, 'unowned', NULL);
            CREATE TABLE workflow_defs(id INTEGER, tenant_id INTEGER, version INTEGER);
            CREATE TABLE workflow_def_versions(tenant_id INTEGER, workflow_id INTEGER, version INTEGER,
                config TEXT, form_config TEXT, created_at TEXT, published_at TEXT);
            CREATE TABLE workflow_instances(tenant_id INTEGER, workflow_id INTEGER, workflow_version INTEGER);
            INSERT INTO workflow_defs VALUES (1, 1, 2);
            INSERT INTO workflow_def_versions VALUES
                (1, 1, 1, '历史', NULL, '2020-01-01', NULL),
                (1, 1, 2, '当前', '{}', '2026-10-01', NULL),
                (2, 1, 2, 'foreign-body', NULL, '2019-01-01', NULL);
            INSERT INTO workflow_instances VALUES (1, 1, 1), (2, 1, 1);
            CREATE TABLE forms(id INTEGER, tenant_id INTEGER);
            CREATE TABLE form_versions(tenant_id INTEGER, form_id INTEGER, version INTEGER, status TEXT,
                snapshot TEXT, created_at TEXT, published_at TEXT);
            CREATE TABLE component_pages(id INTEGER, tenant_id INTEGER, published_version INTEGER);
            CREATE TABLE component_page_versions(tenant_id INTEGER, page_id INTEGER, version INTEGER,
                definition TEXT, created_at TEXT);
        """)
    engine = create_async_engine(f"sqlite+aiosqlite:///{path.as_uri()}?mode=ro&uri=true")
    try:
        async with engine.connect() as conn:
            yield conn
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_tenant_body_bytes_include_unassigned_events_in_one_snapshot(source):
    statements = []
    event.listen(source.sync_connection, "before_cursor_execute",
                 lambda c, cur, sql, *rest: statements.append(sql.strip().lower()))
    report = await collect_inventory(source, 1, RULES, AS_OF)
    assert statements.count("begin") == 1 and not source.in_transaction()
    assert report["engine"] == report["layout"] == "sqlite"
    assert report["audit_count"] == 9
    assert report["undated_roots"] == 1 and report["unresolved_details"] == 2
    assert report["audit_bytes"] == len("发布🍎ABcold-value热undatedorphanforeign-parent".encode())
    assert report["months"] == [
        dict(month="2026-09", tier="hot", roots=1, details=0, body_bytes=3),
        dict(month="2026-08", tier="cold", roots=1, details=0, body_bytes=10),
        dict(month="2023-02", tier="held", roots=1, details=0, body_bytes=0),
        dict(month="2022-01", tier="review", roots=1, details=2, body_bytes=12),
    ]
    workflow = report["history"]["totals"]["workflow"]
    assert workflow["versions"] == workflow["protected_versions"] == 2
    assert workflow["protected_bytes"] == len("历史当前{}".encode())
    assert report["history"]["workflow_instances"]["total"] == 1
    assert all(s not in json.dumps(report) for s in ("cold-value", "foreign-", "another-secret"))
    # Maintenance checks also include incoming malformed links. The tenant view must exclude them.
    assert (await inventory(source, 1))["unresolved_details"] == 4


@pytest.mark.asyncio
async def test_empty_unknown_and_conflicting_tenants(source):
    empty = await collect_inventory(source, 3, replace(RULES, tenant_id=3), AS_OF)
    assert empty["months"] == [] and empty["audit_count"] == empty["audit_bytes"] == 0
    with pytest.raises(ValueError, match="mismatch"):
        await collect_inventory(source, 2, RULES, AS_OF)
    with pytest.raises(ValueError, match="Tenant not found"):
        await collect_inventory(source, 4, replace(RULES, tenant_id=4), AS_OF)
    with pytest.raises(ValueError, match="tenant ID"):
        await collect_inventory(source, True, RULES, AS_OF)
    assert not source.in_transaction()
    async with source.begin():
        with pytest.raises(ValueError, match="fresh connection"):
            await collect_inventory(source, 1, RULES, AS_OF)
        assert source.in_transaction()
