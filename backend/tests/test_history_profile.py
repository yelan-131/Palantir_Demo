"""Synthetic version and instance rows only. The application database is never opened."""
import json
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from scripts import history_profile as script, history_snapshot


@pytest_asyncio.fixture
async def database(tmp_path, monkeypatch):
    path = tmp_path / "inventory.db"
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(path))
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as conn:
            # Omit constraints to exercise legacy anomalies. No account tables,
            # JSONB columns or application-specific data are needed.
            for sql in (
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY)",
                "INSERT INTO tenants VALUES (1), (2), (3)",
                "CREATE TABLE workflow_defs (id INTEGER PRIMARY KEY, tenant_id INTEGER, version INTEGER)",
                "INSERT INTO workflow_defs VALUES (10,1,2), (11,2,3), (12,NULL,3), (13,1,7)",
                """CREATE TABLE workflow_def_versions (
                    tenant_id INTEGER, workflow_id INTEGER, version INTEGER, config TEXT, form_config TEXT,
                    created_at TEXT, published_at TEXT)""",
                """CREATE TABLE workflow_instances (
                    tenant_id INTEGER, workflow_id INTEGER, workflow_version INTEGER, status TEXT)""",
                "CREATE TABLE forms (id INTEGER PRIMARY KEY, tenant_id INTEGER)",
                "INSERT INTO forms VALUES (30,1), (31,2), (32,NULL), (33,1)",
                """CREATE TABLE form_versions (
                    tenant_id INTEGER, form_id INTEGER, version INTEGER, status TEXT,
                    snapshot TEXT, created_at TEXT, published_at TEXT)""",
                """CREATE TABLE component_pages (
                    id INTEGER PRIMARY KEY, tenant_id INTEGER, published_version INTEGER)""",
                "INSERT INTO component_pages VALUES (20,1,1), (21,2,2), (22,NULL,3), (23,1,0)",
                """CREATE TABLE component_page_versions (
                    tenant_id INTEGER, page_id INTEGER, version INTEGER, definition TEXT, created_at TEXT)""",
            ):
                await conn.execute(text(sql))
        yield engine
    finally:
        await engine.dispose()


async def collect(engine, tenant_id=1):
    async with engine.connect() as conn:
        result = await script.profile(conn, tenant_id=tenant_id)
        assert not conn.in_transaction()
        return result


@pytest.mark.asyncio
async def test_workflow_counts_body_bytes_pins_and_overlaps_once(database, capsys):
    config = '{"私有":"Secret"}'
    extra = '{"字段":false}'
    legacy = "broken\x00Secret"
    async with database.begin() as conn:
        await conn.execute(text("""
            INSERT INTO workflow_def_versions VALUES
            (1,10,1,:config,:extra,'2026-01-01',NULL),
            (1,10,2,'{}',NULL,'2026-01-01','2026-02-17'),
            (1,10,3,:legacy,NULL,'2026-02-10',NULL),
            (2,10,4,:config,NULL,'2026-02-10',NULL),
            (NULL,10,4,:config,NULL,'2026-02-10',NULL)
        """), dict(config=config, extra=extra, legacy=legacy))
        await conn.execute(text("""
            INSERT INTO workflow_instances VALUES
            (1,10,1,'pending'), (1,10,1,'approved'), (1,10,2,'rejected'),
            (1,10,4,'approved'), (1,13,3,'pending'), (1,10,0,'pending'),
            (1,10,NULL,'pending'), (2,10,3,'pending')
        """))
    statements = []
    event.listen(database.sync_engine, "before_cursor_execute",
                 lambda c, cursor, sql, *rest: statements.append(sql.strip().lower()))
    report = await collect(database)
    assert all(sql.startswith(("begin", "select", "with")) for sql in statements)
    assert not any("password" in sql or "published_by" in sql for sql in statements)
    assert report["workflow_instances"] == dict(total=7, unpinned=2, with_snapshot=3, missing_snapshot=2)
    old, new = report["by_month"]
    assert old["kind"] == new["kind"] == "workflow"
    assert (old["month"], new["month"]) == ("2026-01", "2026-02")
    assert old["body_bytes"] == len((config + extra).encode()) == old["flagged_bytes"]
    assert old["current_versions"] == 0 and old["referenced_versions"] == 1
    assert new["body_bytes"] == len(legacy.encode()) + 2
    assert new["current_versions"] == new["referenced_versions"] == new["flagged_versions"] == 1
    assert new["flagged_bytes"] == 2
    total = report["totals"]["workflow"]
    assert total["versions"] == 3 and total["referenced_versions"] == 2
    assert total["flagged_versions"] == 2 and total["body_bytes"] == old["body_bytes"] + new["body_bytes"]
    await script.main(script.parse_args(["--tenant-id", "1"]))
    capture = capsys.readouterr()
    assert "Secret" not in capture.out + capture.err
    assert json.loads(capture.out) == report


@pytest.mark.asyncio
async def test_current_form_follows_runtime_and_page_follows_publication_pointer(database):
    async with database.begin() as conn:
        await conn.execute(text("""
            INSERT INTO form_versions VALUES
            (1,30,1,'published','{}','2026-01-01',NULL),
            (1,30,2,'active','中文','2026-01-01','2026-02-01'),
            (1,30,3,'draft','{}','2026-03-01',NULL),
            (2,30,4,'published','{}','2026-03-01',NULL),
            (NULL,30,5,'active','{}','2026-03-01',NULL),
            (1,33,1,'published','{}','2026-03-01',NULL)
        """))
        await conn.execute(text("""
            INSERT INTO component_page_versions VALUES
            (1,20,1,'文','2026-02-01'), (1,20,2,'{}','2026-03-01'),
            (1,21,2,'{}','2026-03-01'), (1,22,3,'{}','2026-03-01'),
            (1,99,1,NULL,'2026-03-01'), (2,20,1,'{}','2026-03-01'),
            (1,23,0,'{}','Secret')
        """))
    report = await collect(database)
    form = report["totals"]["form"]
    assert form["versions"] == 4 and form["current_versions"] == 2
    assert form["flagged_bytes"] == len("中文{}".encode())
    assert [(r["month"], r["current_versions"]) for r in report["by_month"] if r["kind"] == "form"] == [
        ("2026-01", 0), ("2026-02", 1), ("2026-03", 1),
    ]
    page = report["totals"]["page"]
    assert page["versions"] == 6 and page["body_bytes"] == 11
    assert page["missing_parent"] == page["unowned_parent"] == page["foreign_parent"] == 1
    assert page["invalid_version"] == page["current_versions"] == 1
    assert page["flagged_versions"] == 5 and page["flagged_bytes"] == 9
    assert report["by_month"][-1]["month"] == "unknown" and "Secret" not in json.dumps(report)


@pytest.mark.asyncio
async def test_duplicate_pins_do_not_multiply_versions_or_instances(database):
    async with database.begin() as conn:
        await conn.execute(text("""
            INSERT INTO workflow_def_versions VALUES
            (1,10,5,'{}',NULL,'2026-01-01',NULL), (1,10,5,'{}',NULL,'2026-02-01',NULL),
            (1,11,3,'{}',NULL,NULL,NULL), (1,12,3,'{}',NULL,'2026-01-01',NULL),
            (1,13,6,'{}',NULL,NULL,NULL), (1,10,0,'{}',NULL,'2026-01-01',NULL)
        """))
        await conn.execute(text("""
            INSERT INTO workflow_instances VALUES
            (1,10,5,'approved'), (1,10,5,'pending'), (1,10,0,'pending')
        """))
    report = await collect(database)
    assert report["workflow_instances"] == dict(total=3, unpinned=1, with_snapshot=2, missing_snapshot=0)
    totals = report["totals"]["workflow"]
    assert totals["versions"] == totals["flagged_versions"] == 6
    assert totals["current_versions"] == 0 and totals["invalid_version"] == 1
    assert totals["duplicate_version"] == totals["referenced_versions"] == 2
    assert totals["foreign_parent"] == totals["unowned_parent"] == 1


@pytest.mark.asyncio
async def test_require_one_existing_positive_tenant_and_read_only_file(database, tmp_path, monkeypatch):
    for argv in ([], ["--tenant-id", "1", "--tenant-id", "2"], ["--tenant-id", "1", "--apply"],
                 ["--tenant", "3"], *[["--tenant-id", s] for s in ("0", "-1", "2147483648", "1.0", "1_0")]):
        with pytest.raises(SystemExit):
            script.parse_args(argv)
    for invalid in (True, None, -2, 0, "3", 3.0, 2**31, 99):
        with pytest.raises(ValueError):
            await collect(database, invalid)
    report = await collect(database, 3)
    assert not report["by_month"] and set(report["totals"]) == {"form", "workflow", "page"}
    assert not any(n for totals in report["totals"].values() for n in totals.values())
    missing = tmp_path / "Secret.db"
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(missing))
    with pytest.raises(SystemExit) as exc:
        await script.main(script.parse_args(["--tenant-id", "1"]))
    assert not missing.exists() and "Secret" not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("revision,layout", [*history_snapshot.REVISIONS.items(), ("future", None)])
async def test_pg_read_only_snapshot_uses_installed_schema_and_original_columns(revision, layout):
    conn = Mock()
    conn.execute = AsyncMock(return_value=Mock())
    conn.dialect.name = "postgresql"
    conn.execute.return_value.scalar_one.return_value = revision
    if layout is None:
        with pytest.raises(ValueError):
            await history_snapshot._start(conn)
        return
    assert await history_snapshot._start(conn) == layout
    sql = [str(call.args[0]) for call in conn.execute.await_args_list]
    assert sql[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert "SET LOCAL row_security = off" in sql and '"public"."alembic_version"' in sql[-1]
    for kind, (parent, table, _) in script.SOURCES.items():
        query = str(script._monthly_query(kind, layout))
        schema = ("workflow" if kind == "workflow" else "studio") if layout == "domains" else "public"
        assert f'"{schema}"."{parent}"' in query and f'"{schema}"."{table}"' in query
        assert "octet_length(" in query and "_jsonb" not in query and "password" not in query
    schema = "workflow" if layout == "domains" else "public"
    assert f'"{schema}"."workflow_instances"' in str(script._instance_query(layout))
