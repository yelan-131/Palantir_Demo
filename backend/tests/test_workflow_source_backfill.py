"""Only synthetic in-memory tables. No application database or schema bootstrap."""
import asyncio
import json
from collections import Counter
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from scripts import backfill_workflow_sources as script


@asynccontextmanager
async def database():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            for sql in (
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY)",
                "INSERT INTO tenants VALUES (1), (2)",
                "CREATE TABLE workflow_defs (id INTEGER PRIMARY KEY, tenant_id INTEGER)",
                "INSERT INTO workflow_defs VALUES (11, 1), (12, 1), (21, 2)",
                "CREATE TABLE workflow_bindings (id INTEGER, tenant_id INTEGER, workflow_id INTEGER, form_id INTEGER)",
                "INSERT INTO workflow_bindings VALUES (1,1,11,1), (2,2,12,1)",
                "CREATE TABLE forms (id INTEGER PRIMARY KEY, tenant_id INTEGER, code TEXT, storage_mode TEXT, table_name TEXT)",
                """INSERT INTO forms VALUES (1,1,'d','dynamic',NULL), (2,2,'d','dynamic',NULL),
                   (3,1,'p','physical_table','t1_business_purchase'), (4,1,'x','business_table','t2_business_other'),
                   (5,1,'y','physical_table','business_missing'), (6,1,'z','business_table','users')""",
                "CREATE TABLE dynamic_records (id INTEGER PRIMARY KEY, form_id INTEGER, tenant_id INTEGER, deleted_at TEXT)",
                "INSERT INTO dynamic_records VALUES (7,1,1,NULL), (8,2,2,NULL), (9,1,1,'deleted'), (10,3,1,NULL)",
                """CREATE TABLE t1_business_purchase (id INTEGER PRIMARY KEY, tenant_id INTEGER,
                   deleted_at TEXT, source_dynamic_record_id INTEGER)""",
                """INSERT INTO t1_business_purchase VALUES (7,1,NULL,NULL), (8,2,NULL,NULL), (9,1,'gone',NULL),
                   (10,1,NULL,NULL), (11,1,NULL,10), (12,1,NULL,13), (13,1,NULL,NULL)""",
                """CREATE TABLE workflow_instances (id INTEGER PRIMARY KEY, tenant_id INTEGER, workflow_id INTEGER,
                   workflow_state TEXT, status TEXT, form_id INTEGER, record_id INTEGER, updated_at TEXT DEFAULT 'old')""",
            ):
                await conn.execute(text(sql))
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def state(form=1, record=7, **extras):
    return {"resource_type": "dynamic_record", "resource_id": record,
            "variables": {"form_id": form, "record_id": record}, **extras}


async def add(db, idx, payload, *, tenant=1, workflow=11, status="pending", form=None, record=None):
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    await db.execute(text("""
        INSERT INTO workflow_instances (id,tenant_id,workflow_id,workflow_state,status,form_id,record_id)
        VALUES (:idx,:tenant,:workflow,:raw,:status,:form,:record)
    """), {"idx": idx, "tenant": tenant, "workflow": workflow, "raw": raw, "status": status,
           "form": form, "record": record})


async def snapshot(sessions):
    async with sessions() as db:
        rows = await db.execute(text("""
            SELECT id, form_id, record_id, workflow_state, status, updated_at FROM workflow_instances ORDER BY id
        """))
        return {row.id: tuple(row)[1:] for row in rows}


def test_cli_requires_explicit_apply_and_single_tenant():
    assert not script.parse_args([]).apply
    assert not script.parse_args(["--tenant-id", "1", "--dry-run"]).apply
    args = script.parse_args(["--tenant-id", "1", "--apply"])
    assert args.apply and args.tenant_id == 1
    for argv in [["--apply"], ["--apply", "--tenant-id", "0"], ["--batch-size", "0"],
                 ["--batch-size", "1001"], ["--app", "--tenant-id", "1"],
                 ["--dry-run", "--apply", "--tenant-id", "1"],
                 ["--apply", "--tenant-id", "1", "--tenant-id", "2"]]:
        with pytest.raises(SystemExit):
            script.parse_args(argv)
    with pytest.raises(ValueError, match="tenant-id"):
        asyncio.run(script.backfill(None, apply=True))


def test_dry_run_then_tenant_scoped_batches_are_idempotent():
    async def run():
        async with database() as sessions:
            async with sessions.begin() as db:
                await add(db, 1, state("1", "7"), status="approved")
                await add(db, 2, state(3, 7), status="in_progress")
                await add(db, 3, state(2, 8), tenant=2, workflow=21)
                await add(db, 4, state(variables={}))
                await add(db, 5, state(variables={"form_id": 1}), workflow=12)
                await add(db, 6, {"variables": {"form_id": 1, "record_id": 7}})
                await add(db, 7, state(3), form=1)
                await add(db, 8, state(3), form=1, record=7)
                await add(db, 9, state(), tenant=None)
            before = await snapshot(sessions)
            results = await script.backfill(sessions, batch_size=1)
            assert results == {"mode": "dry-run", "tenant_id": None, "scanned": 7, "eligible": 6,
                               "updated": 0, "skipped": {"unknown_tenant": 1}}
            assert await snapshot(sessions) == before
            report = await script.backfill(sessions, tenant_id=1, apply=True, batch_size=2)
            assert report["updated"] == 5 and not report["skipped"]
            after = await snapshot(sessions)
            for idx in (1, 2, 4, 5, 6):
                assert after[idx] == (3 if idx == 2 else 1, 7, *before[idx][2:])
            for idx in (3, 7, 8, 9):
                assert after[idx] == before[idx]
            assert (await script.backfill(sessions, tenant_id=1, apply=True))["updated"] == 0
            assert await snapshot(sessions) == after

    asyncio.run(run())


def test_unverified_sources_report_only_reason_and_ids():
    async def run():
        cases = [
            ("invalid_state", "not-json"),
            ("invalid_state", '{"variables": {}, "variables": {}}'),
            ("invalid_state", '{"variables": {"form_id": 1, "record_id": 7}, "x": NaN}'),
            ("invalid_state", {"variables": []}),
            ("other_resource", state(resource_type="equipment")),
            ("tenant_conflict", state(variables={"tenant_id": 2, "form_id": 1})),
            ("invalid_identifier", state(True)),
            ("invalid_identifier", state(record=7.0)),
            ("invalid_identifier", state(record="2147483648")),
            ("record_id_conflict", state(resource_id=8)),
            ("missing_record_id", state(record=None)),
            ("form_only", {"variables": {"form_id": 1}}),
            ("standalone", {"variables": {"secret": "private"}}),
            ("missing_form_id", {"resource_id": 7}),
            ("unknown_form", state(2, 8)),
            ("form_code_conflict", state(variables={"form_id": 1, "form_code": "wrong"})),
            ("missing_or_foreign_record", state(1, 8)),
            ("missing_or_foreign_record", state(3, 8)),
            ("deleted_record", state(1, 9)),
            ("deleted_record", state(3, 9)),
            ("materialized_source", state(3, 10)),
            ("materialized_source", state(3, 11)),
            ("materialized_source", state(3, 13)),
            ("invalid_table_name", state(4)),
            ("missing_table_or_columns", state(5)),
            ("invalid_table_name", state(6)),
            ("unverified_dynamic_record", state(variables={}, resource_id=12)),
            ("missing_binding", state(variables={})),
            ("unknown_workflow", state()),
        ]
        async with database() as sessions:
            async with sessions.begin() as db:
                for idx, (reason, payload) in enumerate(cases, 1):
                    workflow = {"missing_binding": 12, "unknown_workflow": 21}.get(reason, 11)
                    await add(db, idx, payload, workflow=workflow, status="approved" if idx == 1 else "pending")
            before = await snapshot(sessions)
            skipped = []
            report = await script.backfill(sessions, tenant_id=1, apply=True, on_skip=skipped.append, batch_size=4)
            assert report["updated"] == 0 and await snapshot(sessions) == before
            assert report["skipped"] == Counter(reason for reason, _ in cases)
            assert skipped[-1]["instance_id"] == 1  # actionable rows first
            assert sorted(skipped, key=lambda e: e["instance_id"]) == [
                {"tenant_id": 1, "instance_id": idx, "reason": reason} for idx, (reason, _) in enumerate(cases, 1)
            ]

    asyncio.run(run())


def test_state_or_source_changed_after_inspection_is_never_overwritten(monkeypatch):
    write = script._write

    async def race(db, row, *source):
        if row.id == 1:
            await db.execute(text("UPDATE workflow_instances SET workflow_state = '{}' WHERE id = 1"))
        else:
            await db.execute(text("UPDATE workflow_instances SET form_id = 3 WHERE id = 2"))
        await write(db, row, *source)

    monkeypatch.setattr(script, "_write", race)

    async def run():
        async with database() as sessions:
            async with sessions.begin() as db:
                await add(db, 1, state())
                await add(db, 2, state())
            report = await script.backfill(sessions, tenant_id=1, apply=True)
            assert report["skipped"] == {"concurrent_source": 1, "concurrent_change": 1}
            after = await snapshot(sessions)
            assert after[1][:3] == (None, None, "{}")
            assert after[2][:2] == (3, None)

    asyncio.run(run())


def test_interruption_rolls_back_only_current_batch_and_allows_restart(monkeypatch):
    write = script._write

    async def interrupt(db, row, *source):
        await write(db, row, *source)
        if row.id == 4:
            raise RuntimeError("interrupted")

    async def run():
        async with database() as sessions:
            async with sessions.begin() as db:
                for idx in range(1, 6):
                    await add(db, idx, state())
            with monkeypatch.context() as patch:
                patch.setattr(script, "_write", interrupt)
                with pytest.raises(RuntimeError, match="interrupted"):
                    await script.backfill(sessions, tenant_id=1, apply=True, batch_size=2)
            assert [value[:2] for value in (await snapshot(sessions)).values()] == [
                (1, 7), (1, 7), (None, None), (None, None), (None, None)
            ]
            report = await script.backfill(sessions, tenant_id=1, apply=True, batch_size=2)
            assert report["updated"] == 3
            assert all(row[:2] == (1, 7) for row in (await snapshot(sessions)).values())

    asyncio.run(run())
