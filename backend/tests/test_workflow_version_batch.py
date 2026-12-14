"""Pinned workflow versions in the read-only inbox, on synthetic SQLite tables."""

from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import JSON, event, literal, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core import config_documents
from app.services.workflow_views import _configs_for_instances


def instance(i, version, *, tenant=1, workflow=10):
    return SimpleNamespace(id=i, tenant_id=tenant, workflow_id=workflow, workflow_version=version)


@pytest_asyncio.fixture
async def database():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    selects = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def collect(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append((statement, parameters))

    try:
        async with async_sessionmaker(engine)() as db:
            # No shadow or unrelated ORM columns. Omit the uniqueness constraint
            # so legacy duplicate rows can exercise first-usable-snapshot handling.
            await db.execute(text("""
                CREATE TABLE workflow_def_versions (
                    id INTEGER PRIMARY KEY, tenant_id INTEGER, workflow_id INTEGER,
                    version INTEGER, config TEXT
                )
            """))
            yield db, selects
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_exact_tenant_workflow_version_keys_are_deduplicated(database):
    db, selects = database
    await db.execute(text("""
        INSERT INTO workflow_def_versions VALUES
            (1, 1, 10, 1, '{"steps": [2,1], "enabled": false, "priority": 0}'),
            (2, 1, 10, 2, '{"old": true}'),
            (3, 2, 10, 1, '{"otherTenant": true}'),
            (4, 2, 11, 2, '{"stage": "review"}'),
            (5, 1, 11, 2, '{"otherWorkflow": true}')
    """))
    rows = [instance(1, 1), instance(2, 1), instance(3, 2, tenant=2, workflow=11)]
    configs = await _configs_for_instances(db, rows, {})
    assert configs[1] == configs[2] == {"steps": [2, 1], "enabled": False, "priority": 0}
    assert configs[3] == {"stage": "review"}
    assert len(selects) == 1
    sql, binds = selects[0]
    assert " IN (VALUES " in sql
    assert binds == (1, 10, 1, 2, 11, 2)


@pytest.mark.asyncio
async def test_unversioned_instances_skip_query_and_only_use_own_tenant_definition(database):
    db, selects = database
    definitions = {10: SimpleNamespace(tenant_id=1, config='{"live":true}')}
    rows = [
        instance(1, None), instance(2, 0), instance(3, None, tenant=2), instance(4, 0, workflow=11),
    ]
    assert await _configs_for_instances(db, rows, definitions) == {
        1: {"live": True}, 2: {"live": True}, 3: {}, 4: {},
    }
    assert not selects


@pytest.mark.asyncio
async def test_empty_malformed_and_non_object_snapshots_preserve_legacy_fallback(database):
    db, _ = database
    await db.execute(text("""
        INSERT INTO workflow_def_versions VALUES
            (1, 1, 10, 1, '{}'), (2, 1, 10, 2, '{invalid'),
            (3, 1, 10, 3, '[]'), (4, 1, 10, 4, 'null'),
            (5, 1, 10, 5, 'false'), (6, 1, 10, 5, '{"first": true}'),
            (7, 1, 10, 5, '{"later": true}'), (8, 2, 10, 6, '{"foreign": true}')
    """))
    definitions = {10: SimpleNamespace(tenant_id=1, config='{"live":true}')}
    rows = [instance(i, i) for i in range(1, 7)] + [instance(7, 7, tenant=2)]
    assert await _configs_for_instances(db, rows, definitions) == {
        1: {}, 2: {}, 3: {"live": True}, 4: {"live": True},
        5: {"first": True}, 6: {"live": True}, 7: {},
    }


@pytest.mark.asyncio
async def test_three_binds_per_distinct_key_are_batched_before_the_sqlite_limit(database):
    db, selects = database
    await db.execute(text("""INSERT INTO workflow_def_versions VALUES
        (1, 1, 10, 1, '{"v": 1}'), (2, 1, 10, 601, '{"v": 601}')
    """))
    rows = [instance(i, i) for i in range(1, 602)] + [instance(602, 1)]
    result = await _configs_for_instances(db, rows, {})
    assert len(result) == 602
    assert result[1] == result[602] == {"v": 1}
    assert result[601] == {"v": 601}
    assert [len(binds) for _, binds in selects] == [900, 900, 3]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["compare", "jsonb"])
async def test_optional_projection_verifies_in_the_same_query(database, monkeypatch, mode):
    db, selects = database
    await db.execute(text("""INSERT INTO workflow_def_versions VALUES
        (55, 1, 10, 3, '{"first": 0,"second": false}')
    """))
    # Substitute a typed SQL literal for the PostgreSQL-only expression.
    shadow = {"second": False, "first": 0}
    monkeypatch.setattr(config_documents, "document_read_mode",
                        lambda area: mode if area == "workflow" else "legacy")
    monkeypatch.setattr(config_documents, "shadow_column", lambda _: literal(shadow, type_=JSON))
    verified = []
    verify_document = config_documents.verified_document

    def verify(original, candidate, read_mode, **context):
        assert list(original) == ["first", "second"] and list(candidate) == ["second", "first"]
        assert read_mode == mode
        assert context == {"table": "workflow_def_versions", "row_id": 55, "tenant_id": 1}
        verified.append(verify_document(original, candidate, read_mode, **context))
        return verified[-1]

    monkeypatch.setattr(config_documents, "verified_document", verify)
    result = await _configs_for_instances(db, [instance(1, 3), instance(2, 3)], {})
    assert len(selects) == len(verified) == 1
    assert result[1] is result[2] is verified[0]
    assert list(result[1]) == (["second", "first"] if mode == "jsonb" else ["first", "second"])


@pytest.mark.asyncio
async def test_shadow_type_drift_retains_original_snapshot(database, monkeypatch):
    db, _ = database
    await db.execute(text("""INSERT INTO workflow_def_versions VALUES
        (56, 1, 10, 3, '{"priority": 0}')
    """))
    monkeypatch.setattr(config_documents, "document_read_mode", lambda area: "jsonb")
    monkeypatch.setattr(config_documents, "shadow_column",
                        lambda _: literal({"priority": False}, type_=JSON))
    result = await _configs_for_instances(
        db, [instance(1, 3)], {10: SimpleNamespace(tenant_id=1, config='{"priority":9}')},
    )
    assert result[1]["priority"] == 0 and type(result[1]["priority"]) is int
