"""Offline checks plus a real, opt-in lock wait in a disposable database."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
import re
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.services import postgres_health as health


class SampleSession:
    def __init__(self):
        self.commands = []
        self.savepoints = 0

    @asynccontextmanager
    async def begin(self):
        yield

    @asynccontextmanager
    async def begin_nested(self):
        self.savepoints += 1
        yield

    async def execute(self, sql):
        self.commands.append(str(sql))


@pytest.mark.asyncio
async def test_unavailable_probe_does_not_leak_errors_or_hide_other_samples(monkeypatch):
    async def failed(db, ms):
        raise DBAPIError(None, None, ValueError("private details"))

    async def working(db, ms):
        return {"ms": ms}

    monkeypatch.setattr(health, "_PROBES", {"storage": failed, "indexes": working})
    db = SampleSession()
    assert await health.collect_postgres_health(db, 125) == {"storage": None, "indexes": {"ms": 125}}
    assert db.savepoints == 2
    assert db.commands[:2] == ["SET TRANSACTION READ ONLY", "SET LOCAL search_path = pg_catalog, pg_temp"]
    assert any("statement_timeout" in sql for sql in db.commands)
    assert any("lock_timeout" in sql for sql in db.commands)


@pytest.mark.asyncio
async def test_invalidated_connection_cannot_yield_a_partial_report(monkeypatch):
    async def disconnected(db, ms):
        raise DBAPIError(None, None, ValueError("lost"), connection_invalidated=True)

    monkeypatch.setattr(health, "_PROBES", {"locks": disconnected})
    with pytest.raises(DBAPIError):
        await health.collect_postgres_health(SampleSession(), 10)


@pytest.mark.asyncio
async def test_disabled_statistics_are_unavailable():
    class Disabled:
        async def scalar(self, query):
            return None

    assert await health._statements(Disabled(), 10) is None
    assert await health._slow(Disabled(), 10) is None
    assert await health._indexes(Disabled(), 10) is None
    assert health._ranked([], "waiting") == {"count": 0, "waiting": []}
    assert health._ranked([{"n": 20, "pid": 100}], "waiting") == {"count": 20, "waiting": [{"pid": 100}]}


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("PG_HEALTH_TEST") != "1", reason="Requires a disposable PostgreSQL baseline")
async def test_catalog_and_concurrent_wait_in_postgres():
    from app.config import settings
    from app.core.database_domains import DOMAIN_SEARCH_PATH, domains_enabled
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    assert settings.DATABASE_BACKEND == "postgresql"
    assert re.fullmatch("baseline_verify_history_[a-z0-9_]+", settings.POSTGRES_DB)
    # Each pytest coroutine has its own loop. Do not reuse pooled connections from other tests.
    _engine = create_async_engine(
        settings.DATABASE_URL,
        connect_args={"server_settings": {"search_path": DOMAIN_SEARCH_PATH}} if domains_enabled() else {},
    )
    AsyncSessionLocal = async_sessionmaker(_engine)
    try:
        async with AsyncSessionLocal() as db:
            assert await db.scalar(text("SELECT current_database()")) == settings.POSTGRES_DB
            path = await db.scalar(text("SHOW search_path"))
            before = await health._indexes(db, 10)
            # All fixture DDL is rolled back. Stronger indexes must never be candidates.
            table = f"public.h_{uuid4().hex}"
            await db.execute(text(f"CREATE TABLE {table} (a int PRIMARY KEY, b int UNIQUE, c int)"))
            await db.execute(text(f"CREATE INDEX ON {table} (c)"))
            after = await health._indexes(db, 10)
            assert after["total"] == before["total"] + 3
            assert after["unused_count"] == before["unused_count"] + 1
            await db.rollback()
            # Complete an independent slow statement before taking the live-lock snapshot.
            await db.execute(text("SELECT pg_sleep(0.08), current_database()"))
            await db.commit()

        async with AsyncSessionLocal() as owner, AsyncSessionLocal() as waiter, AsyncSessionLocal() as db:
            owner_pid = await owner.scalar(text("SELECT pg_backend_pid()"))
            waiter_pid = await waiter.scalar(text("SELECT pg_backend_pid()"))
            await owner.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": owner_pid})
            await waiter.execute(text("SET LOCAL statement_timeout = '10s'"))
            pending = asyncio.create_task(waiter.execute(
                text("SELECT pg_advisory_xact_lock(:key) /* private_marker */"), {"key": owner_pid}))
            try:
                for _ in range(100):
                    if await owner.scalar(text("SELECT :owner = ANY(pg_blocking_pids(:waiter))"),
                                          {"owner": owner_pid, "waiter": waiter_pid}):
                        break
                    await asyncio.sleep(0.01)
                await owner.execute(text("SELECT pg_sleep(0.05)"))
                sample = await health.collect_postgres_health(db, 10)
                assert not db.in_transaction()
                assert await db.scalar(text("SHOW search_path")) == path
                assert "private_marker" not in json.dumps(sample)
                assert sample["connections"]["database"] >= 3
                assert sample["storage"]["database_bytes"] > 0
                assert sample["indexes"]["total"] == before["total"]
                assert any(r["pid"] == waiter_pid and r["elapsed_ms"] >= 10 for r in sample["slow"]["running"])
                assert any(r["pid"] == waiter_pid and owner_pid in r["blockers"] and r["wait_ms"] > 0
                           for r in sample["locks"]["waiting"])
                enabled = await db.scalar(text("""
                    SELECT current_setting('pg_stat_statements.track', true) <> 'none'
                      AND EXISTS (SELECT FROM pg_extension WHERE extname = 'pg_stat_statements')
                """))
                if enabled:
                    assert sample["statements"]["count"] > 0
                    assert all(isinstance(r["query_id"], str) and r["mean_ms"] >= 10
                               for r in sample["statements"]["top"])
                else:
                    assert sample["statements"] is None
            finally:
                await owner.rollback()
                await pending
    finally:
        await _engine.dispose()


@pytest.mark.asyncio
async def test_table_lock_does_not_hide_database_size():
    class Locked(SampleSession):
        async def scalar(self, sql):
            return 8192

        async def execute(self, sql):
            raise DBAPIError(None, None, ValueError("timeout"))

    assert await health._storage(Locked(), 10) == {
        "database_bytes": 8192, "table_bytes": None, "index_bytes": None, "largest": None,
    }


@pytest.mark.asyncio
async def test_incomplete_visibility_is_not_reported_as_zero(monkeypatch):
    async def limited(db, ms):
        return dict(full_visibility=False, active=0)

    async def forbidden(db, ms):
        pytest.fail("partial application queries cannot represent all database roles")

    monkeypatch.setattr(health, "_PROBES", {"connections": limited, "slow": forbidden, "statements": forbidden})
    result = await health.collect_postgres_health(SampleSession(), 10)
    assert result["connections"]["active"] is result["slow"] is result["statements"] is None
