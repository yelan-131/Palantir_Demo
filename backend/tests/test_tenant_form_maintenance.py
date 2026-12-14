"""Exercise maintenance entry points against synthetic, in-memory tables only."""
import asyncio
import importlib.util
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.relational import Base, DynamicRecord, Form, FormField, FormLayout, FormVersion, Tenant


def load_script(name):
    path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


normalize = load_script("normalize_business_form_fields")
business = load_script("repair_business_interaction_forms")
dashboard = load_script("repair_dashboard_forms")


@asynccontextmanager
async def database(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tables = [m.__table__ for m in (Tenant, Form, FormField, FormLayout, FormVersion, DynamicRecord)]
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all, tables=tables)
        async with sessions.begin() as db:
            db.add_all([Tenant(id=i, name=f"Tenant {i}", slug=f"slug{i}") for i in (1, 2)])
        for module in (normalize, business, dashboard):
            monkeypatch.setattr(module, "AsyncSessionLocal", sessions)
        yield sessions, engine
    finally:
        await engine.dispose()


def form(idx, tenant, code, table=None):
    return Form(id=idx, tenant_id=tenant, code=code, name="original", config={"field": "planNo"},
                storage_mode="physical_table" if table else "dynamic", table_name=table)


def test_tenant_selection_is_explicit_and_preview_emits_only_reads(monkeypatch):
    for module in (business, dashboard, normalize):
        assert vars(module.parse_args(["--tenant-id", "2"])) == {"tenant_id": 2, "apply": False}
        assert module.parse_args(["--tenant-id", "2", "--apply"]).apply
        for args in ([], ["--apply"], ["--tenant-id", "0"], ["--tenant-id", "1", "--tenant-id", "2"],
                     ["--tenant-id", "1", "--apply", "--dry-run"]):
            with pytest.raises(SystemExit):
                module.parse_args(args)

    async def run():
        async with database(monkeypatch) as (sessions, engine):
            async with sessions.begin() as db:
                db.add_all([form(1, 2, "maintenance-order"), form(2, 2, "production-overview"),
                            form(3, 2, "production-plan-entry", "t2_business_plan")])
                await db.execute(text("CREATE TABLE t2_business_plan (tenant_id INTEGER, planno TEXT)"))
            statements = []
            event.listen(engine.sync_engine, "before_cursor_execute",
                         lambda conn, cursor, sql, *rest: statements.append(sql.strip().split()[0].upper()))
            for module in (business, dashboard, normalize):
                await module.main(2)
                with pytest.raises(ValueError, match="Unknown tenant"):
                    await module.main(3)
            assert set(statements) == {"SELECT"}

    asyncio.run(run())


def test_dynamic_repairs_keep_same_code_and_mislinked_rows_isolated(monkeypatch):
    async def run():
        async with database(monkeypatch) as (sessions, _):
            codes = ("production-plan-entry", "ai_material_master_form_5", "production-overview")
            async with sessions.begin() as db:
                for index, code in enumerate(codes):
                    db.add_all([form(10 + index, 1, code), form(20 + index, 2, code)])
                    # Old imports can contain tenant-inconsistent foreign keys.
                    db.add(DynamicRecord(tenant_id=1, form_id=20 + index, data={"keep": index}))
                db.add_all([form(30, 2, "maintenance-order", "t2_business_maintenance"),
                            form(31, 2, "inventory-impact", "t2_analysis_inventory")])
            for _ in range(2):
                await business.main(2, apply=True)
                await dashboard.main(2, apply=True)
            async with sessions() as db:
                for idx in (10, 11, 12, 30, 31):
                    untouched = await db.get(Form, idx)
                    assert untouched.config == {"field": "planNo"} and untouched.name == "original"
                    assert untouched.storage_mode == ("physical_table" if idx >= 30 else "dynamic")
                    for child in (DynamicRecord, FormField, FormLayout):
                        assert await db.scalar(select(child.id).where(child.form_id == idx)) is None
                assert (await db.get(Form, 20)).config["assemblyKind"] == "business"
                assert (await db.get(Form, 22)).config["assemblyKind"] == "analysis"
                expected = [business.BUSINESS_FORM_DEFINITIONS[codes[0]]["records"],
                            business.MATERIAL_MASTER_RECORDS, dashboard.DASHBOARD_DEFINITIONS[codes[2]]["records"]]
                for index, seed in enumerate(expected):
                    records = (await db.scalars(select(DynamicRecord).where(
                        DynamicRecord.form_id == 20 + index).order_by(DynamicRecord.id))).all()
                    assert [row.data for row in records if row.tenant_id == 1] == [{"keep": index}]
                    assert [row.data for row in records if row.tenant_id == 2] == seed
                for child in (FormField, FormLayout):
                    assert set(await db.scalars(select(child.tenant_id))) == {2}
                    assert set(await db.scalars(select(child.form_id))) == {20, 22}

    asyncio.run(run())


def test_normalization_updates_only_the_exclusive_owner(monkeypatch):
    async def run():
        async with database(monkeypatch) as (sessions, _):
            async with sessions.begin() as db:
                for tenant, table in ((1, "t1_business_plan"), (2, "business_plan")):
                    db.add(form(tenant, tenant, "production-plan-entry", table))
                    db.add(FormField(tenant_id=tenant, form_id=tenant, field_name="planNo", label="Plan"))
                    db.add(FormLayout(tenant_id=tenant, form_id=tenant, config={"field": "planNo"}))
                    db.add(FormVersion(tenant_id=tenant, form_id=tenant, version=1, snapshot={"field": "planNo"}))
                    await db.execute(text(f"CREATE TABLE {table} (tenant_id INTEGER, planno TEXT, plan_no TEXT)"))
                    await db.execute(text(f"INSERT INTO {table} VALUES (:tenant, 'old', NULL), (:tenant, 'b', 'b')"),
                                     {"tenant": tenant})
            await normalize.main(2, apply=True)
            await normalize.main(2, apply=True)
            async with sessions() as db:
                assert "planno" in await normalize.existing_columns(db, "t1_business_plan")
                assert "planno" not in await normalize.existing_columns(db, "business_plan")
                assert list(await db.scalars(text("SELECT plan_no FROM business_plan ORDER BY rowid"))) == ["old", "b"]
                for tenant, expected in ((1, "planNo"), (2, "plan_no")):
                    assert (await db.get(Form, tenant)).config["field"] == expected
                    assert await db.scalar(select(FormField.field_name).where(FormField.form_id == tenant)) == expected
                    for column in (FormLayout.config, FormVersion.snapshot):
                        assert (await db.scalar(select(column).where(column.class_.form_id == tenant)))["field"] == expected

    asyncio.run(run())


@pytest.mark.asyncio
async def test_normalization_refuses_to_discard_conflicts_and_dashboard_preserves_user_rows(monkeypatch):
    async with database(monkeypatch) as (sessions, _):
        async with sessions.begin() as db:
            db.add(form(1, 1, "production-plan-entry", "business_plan"))
            db.add(form(2, 1, "production-overview"))
            db.add(DynamicRecord(tenant_id=1, form_id=2, data={"source": "user"}))
            await db.execute(text("CREATE TABLE business_plan (tenant_id INTEGER, planno TEXT, plan_no TEXT)"))
            await db.execute(text("INSERT INTO business_plan VALUES (1, 'left', 'right')"))
        for apply in (False, True):
            with pytest.raises(ValueError, match="Conflicting values"):
                await normalize.main(1, apply=apply)
        await dashboard.main(1, apply=True)
        async with sessions() as db:
            assert (await db.execute(text("SELECT planno, plan_no FROM business_plan"))).one() == ("left", "right")
            assert (await db.scalars(select(DynamicRecord.data))).all() == [{"source": "user"}]


@pytest.mark.parametrize("case", ["shared", "legacy_config", "legacy_registry", "foreign_row",
                                  "null_row", "wrong_prefix", "platform_table"])
def test_unsafe_physical_mappings_abort_and_roll_back_prior_ddl(monkeypatch, case):
    async def run():
        async with database(monkeypatch) as (sessions, _):
            async with sessions.begin() as db:
                table = {"wrong_prefix": "t1_business_order", "platform_table": "users"}.get(case, "business_order")
                db.add(form(1, 2, "production-plan-entry", "t2_business_plan"))
                db.add(form(2, 2, "maintenance-order", table))
                if case == "shared":
                    db.add(form(3, 1, "maintenance-order", table))
                elif case == "legacy_config":
                    other = form(3, 1, "maintenance-order")
                    other.config = {"businessTable": table}
                    db.add(other)
                elif case == "legacy_registry":
                    await db.execute(text("CREATE TABLE form_physical_fields (part_table_name TEXT)"))
                    await db.execute(text("INSERT INTO form_physical_fields VALUES ('business_order')"))
                await db.execute(text("CREATE TABLE t2_business_plan (tenant_id INTEGER, planno TEXT)"))
                await db.execute(text(f"CREATE TABLE {table} (tenant_id INTEGER, orderno TEXT)"))
                if case in ("foreign_row", "null_row"):
                    await db.execute(text(f"INSERT INTO {table} VALUES (:tenant, 'untouched')"),
                                     {"tenant": 1 if case == "foreign_row" else None})
            with pytest.raises(ValueError, match="Shared|foreign|Invalid physical"):
                await normalize.main(2, apply=True)
            async with sessions() as db:
                assert "planno" in await normalize.existing_columns(db, "t2_business_plan")
                assert "orderno" in await normalize.existing_columns(db, table)
                assert (await db.get(Form, 1)).config == {"field": "planNo"}

    asyncio.run(run())
