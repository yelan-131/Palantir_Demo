"""Exercise the maintenance transaction on synthetic, in-memory forms."""
from datetime import datetime
import importlib.util
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.relational import Base, DynamicRecord, Form, FormField, Tenant


path = Path(__file__).resolve().parents[2] / "scripts" / "materialize_business_forms.py"
spec = importlib.util.spec_from_file_location("materialize_business_forms", path)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


@pytest_asyncio.fixture
async def sessions():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory.begin() as db:
            db.add_all([Tenant(id=i, slug=str(i), name=f"Tenant {i}") for i in (1, 2)])
        yield factory
    finally:
        await engine.dispose()


def form(fid, tenant, code="alert-center", **kwargs):
    kwargs.setdefault("config", {"assemblyKind": "business"})
    return Form(id=fid, tenant_id=tenant, code=code, name=code, status="published", **kwargs)


def field(fid, tenant, name):
    return FormField(form_id=fid, tenant_id=tenant, field_name=name, label=name, field_type="string")


def test_explicit_tenant_and_apply_are_required_to_write():
    for args in ([], ["--apply"], ["--tenant-id", "0"], ["--tenant-id", "1", "--tenant-id", "2"]):
        with pytest.raises(SystemExit):
            script.parse_args(args)
    assert not script.parse_args(["--tenant-id", "1"]).apply
    assert script.parse_args(["--tenant-id", "2", "--apply"]).apply


@pytest.mark.asyncio
async def test_same_code_preview_copy_and_repeat_preserve_ids_and_isolate_tenants(sessions):
    async with sessions.begin() as db:
        for tenant in (1, 2):
            fid = 10 * tenant
            db.add_all([
                form(fid, tenant), field(fid, tenant, "alert_id"),
                DynamicRecord(id=fid + 1, tenant_id=tenant, form_id=fid, data={"alertId": f"A{tenant}"}),
            ])
        db.add_all([
            field(10, 2, "foreign_field"),
            DynamicRecord(id=15, form_id=10, tenant_id=2, data={"alertId": "foreign"}),
            DynamicRecord(id=16, form_id=10, tenant_id=1, data={"alertId": "deleted"}, deleted_at=datetime.now()),
        ])
    async with sessions.begin() as db:
        plan = await script.materialize(db, 1)
        assert plan == [{"form_id": 10, "code": "alert-center", "table": "t1_business_alert_center", "records": 1}]
        assert not await db.scalar(text("SELECT 1 FROM sqlite_master WHERE name='t1_business_alert_center'"))
        assert (await db.get(Form, 10)).storage_mode == "dynamic"
    async with sessions.begin() as db:
        assert await script.materialize(db, 1, apply=True) == plan
        assert (await db.get(Form, 20)).table_name is None
        assert (await db.get(Form, 10)).config["businessTable"] == "t1_business_alert_center"
        assert (await db.execute(text(
            "SELECT id, tenant_id, source_dynamic_record_id, alert_id FROM t1_business_alert_center"
        ))).all() == [(11, 1, 11, "A1")]
        assert "foreign_field" not in (await db.scalars(text(
            "SELECT name FROM pragma_table_info('t1_business_alert_center')"
        ))).all()
        await db.execute(text("UPDATE t1_business_alert_center SET alert_id='edited' WHERE id=11"))
    async with sessions.begin() as db:
        assert await script.materialize(db, 1, apply=True) == []
    async with sessions.begin() as db:
        await script.materialize(db, 2, apply=True)
        assert await db.scalar(text("SELECT alert_id FROM t2_business_alert_center")) == "A2"
        assert await db.scalar(text("SELECT alert_id FROM t1_business_alert_center")) == "edited"
        assert (await db.get(DynamicRecord, 11)).data == {"alertId": "A1"}
        # Even the deleted row's ID must not be claimed by a new record.
        assert await db.scalar(text(
            "INSERT INTO t1_business_alert_center (tenant_id) VALUES (1) RETURNING id"
        )) == 17


@pytest.mark.asyncio
async def test_deleted_only_source_does_not_reuse_ids(sessions):
    async with sessions.begin() as db:
        db.add_all([
            form(10, 1), DynamicRecord(id=90, tenant_id=1, form_id=10, data={}, deleted_at=datetime.now()),
            DynamicRecord(id=99, tenant_id=2, form_id=10, data={}),
        ])
    async with sessions.begin() as db:
        plan = await script.materialize(db, 1, apply=True)
        assert plan[0]["records"] == 0
        assert await db.scalar(text(
            "INSERT INTO t1_business_alert_center (tenant_id) VALUES (1) RETURNING id"
        )) == 91


@pytest.mark.asyncio
async def test_legacy_and_explicit_bindings_are_not_reassigned(sessions):
    async with sessions.begin() as db:
        db.add_all([
            form(10, 1, storage_mode="business_table", table_name="business_alert_center"),
            form(11, 1, "other", table_name="business_other"),
            form(12, 1, "legacy", config={"businessTable": "business_legacy"}),
            form(13, 1, "monthly", config={"assemblyKind": "dashboard"}),
            DynamicRecord(id=51, tenant_id=1, form_id=13, data={}),
        ])
        await db.execute(text("CREATE TABLE business_alert_center(id INTEGER PRIMARY KEY)"))
        await db.execute(text("INSERT INTO business_alert_center VALUES (45)"))
    async with sessions.begin() as db:
        result = await script.materialize(db, 1, apply=True)
        assert [target["table"] for target in result] == ["t1_analysis_monthly"]
        assert (await db.get(Form, 10)).table_name == "business_alert_center"
        assert (await db.get(Form, 11)).table_name == "business_other"
        assert (await db.get(Form, 12)).storage_mode == "dynamic"
        assert await db.scalar(text("SELECT id FROM business_alert_center")) == 45


@pytest.mark.asyncio
@pytest.mark.parametrize("collision", ["table", "view", "other_tenant", "normalized", "metadata", "reserved"])
async def test_occupied_or_ambiguous_names_stop_the_whole_plan(sessions, collision):
    async with sessions.begin() as db:
        db.add_all([form(10, 1, "first"), form(11, 1, "a-b")])
        if collision == "table":
            await db.execute(text("CREATE TABLE t1_business_a_b (id INTEGER)"))
            await db.execute(text("INSERT INTO t1_business_a_b VALUES (55)"))
        elif collision == "view":
            await db.execute(text("CREATE VIEW t1_business_a_b AS SELECT 1 AS id"))
        elif collision == "other_tenant":
            db.add(form(12, 2, "bound", table_name="t1_business_a_b", storage_mode="physical_table"))
        elif collision == "normalized":
            db.add(form(13, 1, "a_b"))
        elif collision == "metadata":
            await db.execute(text("CREATE TABLE form_physical_fields(part_table_name TEXT)"))
            await db.execute(text("INSERT INTO form_physical_fields VALUES ('t1_business_a_b')"))
        else:
            db.add(field(11, 1, "tenantId"))
    for apply in (False, True):
        with pytest.raises(ValueError, match="already|Multiple forms|conflicting"):
            async with sessions.begin() as db:
                await script.materialize(db, 1, apply=apply)
    async with sessions() as db:
        assert (await db.get(Form, 10)).storage_mode == (await db.get(Form, 11)).storage_mode == "dynamic"
        assert not await db.scalar(text("SELECT 1 FROM sqlite_master WHERE name='t1_business_first'"))
        if collision == "table":
            assert await db.scalar(text("SELECT id FROM t1_business_a_b")) == 55


@pytest.mark.asyncio
async def test_failed_copy_rolls_back_new_tables_and_bindings(sessions):
    async with sessions.begin() as db:
        db.add_all([
            form(10, 1, "first"), form(11, 1, "second"),
            FormField(form_id=11, tenant_id=1, field_name="due", label="Due", field_type="date"),
            DynamicRecord(tenant_id=1, form_id=11, data={"due": "invalid"}),
        ])
    with pytest.raises(ValueError):
        async with sessions.begin() as db:
            await script.materialize(db, 1, apply=True)
    async with sessions() as db:
        assert not await db.scalar(text("SELECT 1 FROM sqlite_master WHERE name LIKE 't1_business_%'"))
        assert (await db.get(Form, 10)).table_name is None
