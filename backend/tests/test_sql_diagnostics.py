"""Offline diagnostics and opt-in assertions against a disposable PG16 baseline."""
import json
import os
import re
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.services import sql_diagnostics as diagnostics


def _result(*rows):
    result = Mock()
    result.mappings.return_value.all.return_value = list(rows)
    result.mappings.return_value.one.return_value = rows[0] if rows else None
    return result


def _row(**overrides):
    row = dict(query_id="-9007199254740993", calls=4, total_ms=15, mean_ms=3.75,
               max_ms=4, hits=800, reads=200, temp_bytes=8192, n=22, all_ms=60)
    return {**row, **overrides}


@pytest.mark.asyncio
async def test_fingerprints_are_weighted_by_the_full_sample_and_omit_text():
    conn = AsyncMock()
    conn.exec_driver_sql.return_value = _result(_row(query="private"), _row(temp_bytes=0))
    db = AsyncMock()
    db.scalar.return_value = '"custom:stats"'
    db.connection.return_value = conn
    sample = await diagnostics._statements(db)
    sql = conn.exec_driver_sql.await_args.args[0]
    assert '"custom:stats".pg_stat_statements(false)' in sql
    assert "current_database()" in sql and "toplevel" in sql
    assert "pg_read_all_stats" in str(db.scalar.await_args.args[0])
    assert "private" not in json.dumps(sample)
    assert sample["count"] == 22 and sample["total_ms"] == 60
    first, second = sample["top"]
    assert first["query_id"] == "-9007199254740993"
    assert first["hit_percent"] == 80 and first["share_percent"] == 25
    assert "临时块" in first["advice"] and "命中" in second["advice"]


def test_no_shared_reads_or_elapsed_time_is_not_a_measured_zero_percent():
    item = diagnostics._fingerprint(_row(hits=0, reads=0, all_ms=0, total_ms=0))
    assert item["hit_percent"] is item["share_percent"] is None
    peak = diagnostics._fingerprint(_row(temp_bytes=0, reads=0, max_ms=200))
    frequent = diagnostics._fingerprint(_row(temp_bytes=0, reads=0, calls=1001))
    assert "峰值" in peak["advice"] and "高频" in frequent["advice"]


@pytest.mark.asyncio
async def test_no_extension_or_tracking():
    db = AsyncMock()
    db.scalar.return_value = None
    assert await diagnostics._statements(db) is None
    assert await diagnostics._indexes(db) is None
    db.connection.assert_not_awaited()


class _Session:
    def __init__(self, *rows):
        self.execute = AsyncMock(side_effect=[None] * 4 + list(rows))
        self.savepoints = 0

    @asynccontextmanager
    async def begin(self):
        yield

    @asynccontextmanager
    async def begin_nested(self):
        self.savepoints += 1
        yield


@pytest.mark.asyncio
async def test_isolated_read_only_samples_and_connection_loss(monkeypatch):
    error = DBAPIError(None, None, ValueError("private detail"))
    monkeypatch.setattr(diagnostics, "_statements", AsyncMock(side_effect=error))
    monkeypatch.setattr(diagnostics, "_indexes", AsyncMock(return_value={"items": []}))
    monkeypatch.setattr(diagnostics, "_replication", AsyncMock(return_value={"role": "primary"}))
    db = _Session()
    assert await diagnostics.diagnose(db) == dict(
        statements=None, indexes={"items": []}, replication={"role": "primary"})
    assert db.savepoints == 3
    commands = [str(call.args[0]) for call in db.execute.await_args_list]
    assert commands[:2] == ["SET TRANSACTION READ ONLY", "SET LOCAL search_path = pg_catalog, pg_temp"]
    assert "statement_timeout" in commands[2] and "lock_timeout" in commands[3]
    lost = DBAPIError(None, None, ValueError("lost"), connection_invalidated=True)
    monkeypatch.setattr(diagnostics, "_replication", AsyncMock(side_effect=lost))
    with pytest.raises(DBAPIError):
        await diagnostics.replication(_Session())


@pytest.mark.asyncio
async def test_limited_replication_is_unknown_and_not_healthy():
    db = _Session(_result(dict(standby=False, default_read_only=True, full_visibility=False)))
    status = await diagnostics.replication(db)
    assert db.savepoints == 1 and db.execute.await_count == 5
    assert not status["full_visibility"] and status["read_only"]
    assert status["connected"] is status["streaming"] is None
    assert status["replicas"] == []


@pytest.mark.asyncio
async def test_sender_counts_are_not_truncated_and_lag_can_be_unknown():
    db = _Session(
        _result(dict(standby=False, default_read_only=False, full_visibility=True)),
        _result(dict(state="catchup", sync_state="async", lag_bytes=None, application_name="private"),
                *[dict(state="streaming", sync_state="async", lag_bytes=10) for _ in range(18)]),
    )
    status = await diagnostics.replication(db)
    assert status["role"] == "primary" and not status["read_only"]
    assert status["connected"] == 19 and status["streaming"] == 18
    assert status["replicas"][0] == dict(state="catchup", sync_state="async", lag_bytes=None)
    assert "private" not in json.dumps(status)


@pytest.mark.asyncio
@pytest.mark.parametrize(("pause", "gap", "paused", "lag"), [
    ("not paused", 123, False, 123), ("paused", 0, True, 0),
    ("pause requested", None, None, None), (None, -1, None, None),
])
async def test_receiver_reports_only_replay_backlog(pause, gap, paused, lag):
    db = _Session(
        _result(dict(standby=True, default_read_only=False, full_visibility=True)),
        _result(dict(receiver="streaming", pause_state=pause, gap=gap, conninfo="private")),
    )
    status = await diagnostics.replication(db)
    assert status["role"] == "standby" and status["read_only"]
    assert status["receiver"] == "streaming" and "private" not in json.dumps(status)
    assert status["replay_lag_bytes"] == lag and status["paused"] is paused


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("PG_HEALTH_TEST") != "1", reason="Requires a disposable PG16 baseline")
async def test_postgres_catalog_and_index_protections():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.config import settings

    assert settings.DATABASE_BACKEND == "postgresql"
    assert re.fullmatch("baseline_verify_history_[a-z0-9_]+", settings.POSTGRES_DB)
    url = make_url(settings.DATABASE_URL)
    assert url.get_backend_name() == "postgresql" and url.database == settings.POSTGRES_DB
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine)
    try:
        async with sessions() as db:
            assert await db.scalar(text("SELECT current_database()")) == settings.POSTGRES_DB
            path = await db.scalar(text("SHOW search_path"))
            enabled = await db.scalar(text("""
                SELECT current_setting('pg_stat_statements.track', true) <> 'none'
                   AND EXISTS (SELECT FROM pg_extension WHERE extname = 'pg_stat_statements')
                   AND pg_has_role('pg_read_all_stats', 'USAGE')
            """))
            # Fixture identifiers are generated here. All DDL and data roll back.
            name = f"d_{uuid4().hex}"
            table = f"public.{name}"
            await db.execute(text(f"CREATE TABLE {table} (a int PRIMARY KEY, b int UNIQUE, c int)"))
            await db.execute(text(f"INSERT INTO {table} SELECT i,i,i FROM generate_series(1,90000) i"))
            for suffix, spec in (
                ("first", "(c)"), ("second", "(c)"), ("desc", "(c DESC)"),
                ("included", "(c) INCLUDE (b)"), ("pair", "(c,b)"),
                ("partial", "(c) WHERE c > 0"), ("expr", "((c + 1))"),
            ):
                await db.execute(text(f"CREATE INDEX {name}_{suffix} ON {table} {spec}"))
            await db.execute(text(f"ALTER TABLE {table} CLUSTER ON {name}_desc"))
            await db.execute(text(f"CREATE TABLE {table}_p (a int) PARTITION BY RANGE(a)"))
            await db.execute(text(f"CREATE TABLE {table}_leaf PARTITION OF {table}_p DEFAULT"))
            for suffix in ("ix", "iy"):
                await db.execute(text(f"CREATE INDEX {name}_{suffix} ON {table}_leaf (a)"))
            sample = await diagnostics._indexes(db)
            items = [item for item in sample["items"] if item["table"].startswith(name)]
            duplicates = [r for r in items if r["kind"] == "duplicate"]
            assert [(r["index"], r["peer"]) for r in duplicates] == [
                (name + "_second", name + "_first")]
            unused = {r["index"] for r in items if r["kind"] == "unused"}
            assert unused == {name + "_included", name + "_pair"}
            assert all(r["bytes"] > 0 and r["advice"] for r in items)
            await db.rollback()

            await db.execute(text("SELECT pg_sleep(0.01) /* private_marker */"))
            await db.commit()
            result = await diagnostics.diagnose(db)
            assert not db.in_transaction()
            assert await db.scalar(text("SHOW search_path")) == path
            assert "private_marker" not in json.dumps(result)
            assert result["indexes"] is not None
            assert result["replication"]["role"] == "primary"
            assert result["replication"]["read_only"] is False
            if enabled:
                assert result["statements"]["count"] > 0
                top = result["statements"]["top"]
                assert all(r["calls"] > 0 and isinstance(r["query_id"], str) for r in top)
                assert [r["total_ms"] for r in top] == sorted((r["total_ms"] for r in top), reverse=True)
            else:
                assert result["statements"] is None
    finally:
        await engine.dispose()
