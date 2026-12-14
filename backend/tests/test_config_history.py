"""Synthetic histories. No service startup or application database is required."""
import json

import pytest
import pytest_asyncio
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from scripts import config_history as script


def args(kind="workflow"):
    return ["--tenant-id", "1", "--kind", kind, "--id", "42"]


@pytest_asyncio.fixture
async def database(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(path))
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE tenants (id INTEGER PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO tenants VALUES (1), (2)"))
            for name in ("forms", "component_pages", "workflow_defs"):
                await conn.execute(text(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY, tenant_id INTEGER)"))
                await conn.execute(text(f"INSERT INTO {name} VALUES (42,1), (43,2), (44,1), (45,3)"))
            for name, source in (
                ("workflow_def_versions", "workflow_id INTEGER, config TEXT, form_config TEXT"),
                ("form_versions", "form_id INTEGER, snapshot JSON"),
                ("component_page_versions", "page_id INTEGER, definition JSON"),
            ):
                publication = "" if name == "component_page_versions" else ", status TEXT DEFAULT 'active', published_at TEXT"
                await conn.execute(text(f"""CREATE TABLE {name} (
                    id INTEGER PRIMARY KEY, tenant_id INTEGER, version INTEGER,
                    published_by INTEGER DEFAULT 17, created_at TEXT DEFAULT '2026-01-01 10:00:00',
                    {source}{publication})"""))
        yield engine
    finally:
        await engine.dispose()


async def collect(engine, kind="workflow", tenant=1, parent=42, batch_size=1):
    async with engine.connect() as conn:
        return [item async for item in script.history(conn, tenant_id=tenant, kind=kind,
                                                       parent_id=parent, batch_size=batch_size)]


@pytest.mark.asyncio
async def test_workflow_includes_optional_form_config_and_keeps_scope(database):
    async with database.begin() as conn:
        await conn.execute(text("""
            INSERT INTO workflow_def_versions (tenant_id,workflow_id,version,config,form_config,published_at)
            VALUES (:tenant,:parent,:version,:config,:extra,'2026-02-01 12:00:00')
        """), [dict(tenant=t, parent=p, version=n, config=c, extra=e) for t, p, n, c, e in [
            (1,42,2,'{"private":1,"other":{"a":1,"b":2}}','{"private":"Secret"}'),
            (1,42,1,'{"private":true,"other":{"b":2,"a":1},"old":0}',None),
            (1,42,3,'{"private":1,"other":{"b":2,"a":1}}','{"private":"NewSecret"}'),
            (1,42,4,'{"private":1,"other":{"a":1,"b":2}}',None),
            (2,42,5,'{}',None), (1,43,6,'{}',None), (1,44,7,'{}',None),
            (1,99,8,'{}',None), (3,45,9,'{}',None),
        ]])
    statements = []
    event.listen(database.sync_engine, "before_cursor_execute",
                 lambda c, cursor, sql, *rest: statements.append(sql.strip().split()[0]))
    rows = await collect(database)
    assert rows == await collect(database, batch_size=64)
    assert [row["version"] for row in rows] == [1, 2, 3, 4]
    assert rows[0]["reason"] == "first_version" and rows[0]["changes"] is None
    assert rows[0]["published_at"] == "2026-02-01T12:00:00" and rows[0]["published_by"] == 17
    assert rows[1]["changes"] == dict(added=1, removed=1, changed=1)
    assert rows[2]["changes"] == dict(added=0, removed=0, changed=1)
    assert rows[3]["changes"] == dict(added=0, removed=1, changed=0)
    assert "private" not in json.dumps(rows) and "Secret" not in json.dumps(rows)
    for tenant, parent in [(2,42), (1,43), (1,99), (3,45)]:
        assert not await collect(database, tenant=tenant, parent=parent)
    assert set(statements) == {"SELECT"}


@pytest.mark.asyncio
async def test_never_diff_across_gaps_corruption_or_ambiguous_versions(database):
    async with database.begin() as conn:
        await conn.execute(text("""
            INSERT INTO workflow_def_versions (tenant_id,workflow_id,version,config,form_config)
            VALUES (1,42,:n,:body,:extra)
        """), [dict(n=n, body=body, extra=extra) for n, body, extra in [
            (2,'{}',None), (3,'{}','{"Secret":{"x":1,"x":0}}'), (4,'{}',None),
            (5,'[]',None), (6,'{"x":1e999}',None), (7,'{Secret',None), (8,'{}','null'),
            (9,'{}',None), (9,'{}',None), (10,'{}',None), (13,'{}',None), (14,'{}',None),
        ]])
    rows = await collect(database)
    assert [item["reason"] for item in rows] == [
        "missing_versions", "duplicate_key", "previous_invalid", "non_object", "invalid_json",
        "invalid_json", "non_object", "duplicate_version", "duplicate_version", "previous_invalid",
        "missing_versions", None,
    ]
    assert rows[0]["missing_before"] == 1 and rows[-2]["missing_before"] == 2
    assert all(item["changes"] is None for item in rows[:-1])
    assert rows[-1]["changes"] == dict(added=0, removed=0, changed=0)
    assert "Secret" not in json.dumps(rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,table,ref,document,status", [
    ("form", "form_versions", "form_id", "snapshot", "active"),
    ("page", "component_page_versions", "page_id", "definition", "published"),
])
async def test_cli_reads_legacy_columns_without_disclosing_keys(database, capsys, kind, table, ref, document, status):
    async with database.begin() as conn:
        await conn.execute(text(f"""
            INSERT INTO {table} (tenant_id,{ref},version,{document}) VALUES (1,42,:n,:body)
        """), [dict(n=1, body='{"private":"Secret"}'), dict(n=2, body='{"private":"NewSecret"}'),
               dict(n=3, body='{"private":1,"private":2}')])
    await script.main(script.parse_args(args(kind)))
    output = capsys.readouterr()
    assert "private" not in output.out + output.err and "Secret" not in output.out + output.err
    first, second, third = map(json.loads, output.out.splitlines())
    assert first["status"] == status and first["published_at"] == "2026-01-01T10:00:00"
    assert second["changes"] == dict(added=0, removed=0, changed=1)
    assert third["reason"] == "duplicate_key" and third["changes"] is None


@pytest.mark.asyncio
async def test_cli_missing_file_is_not_created_or_disclosed(tmp_path, monkeypatch):
    missing = tmp_path / "Secret.db"
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(missing))
    with pytest.raises(SystemExit) as exc:
        await script.main(script.parse_args(args()))
    assert not missing.exists() and "Secret" not in str(exc.value)


def test_only_one_explicit_scope():
    for bad in ([], args()[2:], args()[:-2], args("bad"), args() + ["--apply"],
                args() + ["--tenant-id", "2"], args() + ["--kind", "form"],
                args() + ["--id", "43"], args()[:-1] + ["0"], args()[:-1] + ["2147483648"]):
        with pytest.raises(SystemExit):
            script.parse_args(bad)


@pytest.mark.parametrize("mode", ["public", "domains"])
def test_postgres_uses_explicit_schemas_and_authoritative_columns(monkeypatch, mode):
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "postgresql")
    monkeypatch.setattr(settings, "DATABASE_SCHEMA_MODE", mode)
    for kind, (parent, table, _) in script.SOURCES.items():
        query = str(script._query(kind, True))
        schema = ("workflow" if kind == "workflow" else "studio") if mode == "domains" else "public"
        iam = "iam" if mode == "domains" else "public"
        assert f'"{schema}"."{parent}"' in query and f'"{schema}"."{table}"' in query
        assert f'"{iam}"."tenants"' in query and "_jsonb" not in query
