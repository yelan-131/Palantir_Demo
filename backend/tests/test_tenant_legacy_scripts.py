"""Exercise maintenance helpers on synthetic SQLite rows, without invoking the importer."""
import importlib.util
from pathlib import Path
import sqlite3

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.relational import Base, Form, FormVersion, Tenant


def load_script(name):
    path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


repair = load_script("repair_config_text_encoding")
sync = load_script("sync_sqlite_to_postgres")


def test_repair_requires_one_tenant_and_explicit_apply():
    for argv in ([], ["--apply"], ["--tenant-id", "0"], ["--tenant-id", "1", "--tenant-id", "2"],
                 ["--tenant-id", "1", "--form-id", "0"], ["--tenant-id", "1", "--app"]):
        with pytest.raises(SystemExit):
            repair.parse_args(argv)
    assert not repair.parse_args(["--tenant-id", "1"]).apply
    args = repair.parse_args(["--tenant-id", "1", "--form-id", "12", "--apply"])
    assert (args.tenant_id, args.form_id, args.apply) == (1, 12, True)


@pytest.mark.asyncio
async def test_repair_previews_then_updates_only_the_selected_form_and_its_own_versions():
    code = "ai_material_master_form_5"
    payload = {"label": "????", "field": r"已有\u4e2d\u6587"}
    fixed = {"label": "业务信息", "field": "已有中文"}
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            for tenant_id in (1, 2):
                db.add(Tenant(id=tenant_id, name=str(tenant_id), slug=str(tenant_id)))
                db.add(Form(id=tenant_id * 10, tenant_id=tenant_id, code=code, name="Form", config=payload))
                db.add(FormVersion(id=tenant_id, tenant_id=tenant_id, form_id=tenant_id * 10,
                                   version=1, snapshot=payload, impact_report=payload))
            # Both the version's tenant and its parent form must match.
            db.add(FormVersion(id=3, tenant_id=1, form_id=20, version=2, snapshot=payload))
            db.add(FormVersion(id=4, tenant_id=2, form_id=10, version=2, snapshot=payload))
        async with sessions.begin() as db:
            report = await repair.repair(db, tenant_id=1, form_id=10)
            assert report["mode"] == "dry-run"
            assert report["changed_forms"] == report["changed_versions"] == 1
            assert not db.dirty
            with pytest.raises(ValueError, match="selected tenant"):
                await repair.repair(db, tenant_id=1, form_id=20, apply=True)
        async with sessions.begin() as db:
            assert (await db.get(Form, 10)).config == payload
            await repair.repair(db, tenant_id=1, apply=True)
            assert (await db.get(Form, 10)).config["label"] == "????"
            await repair.repair(db, tenant_id=1, form_id=10, apply=True)
        async with sessions() as db:
            assert (await db.get(Form, 10)).config == fixed
            own = await db.get(FormVersion, 1)
            assert own.snapshot == own.impact_report == fixed
            assert (await db.get(Form, 20)).config == payload
            for version_id in (2, 3, 4):
                assert (await db.get(FormVersion, version_id)).snapshot == payload
            assert (await repair.repair(db, tenant_id=1, form_id=10))["changed_versions"] == 0
    finally:
        await engine.dispose()


WORKFLOW_COLUMNS = {"id", "tenant_id", "form_id", "record_id"}


@pytest.fixture
def source():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript("""
            CREATE TABLE forms (id INTEGER PRIMARY KEY, tenant_id INTEGER, code TEXT);
            INSERT INTO forms VALUES (10, 1, 'order'), (20, 2, 'order');
            CREATE TABLE workflow_instances (id INTEGER PRIMARY KEY, tenant_id INTEGER,
                                             form_id INTEGER, record_id INTEGER);
            INSERT INTO workflow_instances VALUES (1, 1, NULL, NULL), (2, 1, 10, NULL),
                (3, 1, 10, 31), (4, 2, 20, 31);
        """)
        yield conn
    finally:
        conn.close()


def test_import_accepts_shared_codes_but_never_guesses_a_form_owner(source):
    source.executescript("CREATE TABLE tenants (id INTEGER PRIMARY KEY); INSERT INTO tenants VALUES (1),(2);")
    sync.validate_form_owners(source)
    source.execute("INSERT INTO forms VALUES (30,2,'order')")
    with pytest.raises(ValueError, match="Duplicate"):
        sync.validate_form_owners(source)
    for owner in (None, 999):
        source.execute("UPDATE forms SET tenant_id=? WHERE id=30", (owner,))
        with pytest.raises(ValueError, match="missing form tenants"):
            sync.validate_form_owners(source)


def test_workflow_copy_preserves_unlinked_and_form_only_rows(source):
    sync.validate_workflow_sources(source, WORKFLOW_COLUMNS)
    rows = source.execute("SELECT * FROM workflow_instances ORDER BY id").fetchall()
    kept = sync.filter_legacy_orphans("workflow_instances", rows, list(WORKFLOW_COLUMNS),
                                      {"forms": sync.valid_ids(source, "forms")})
    assert [row["id"] for row in kept] == [1, 2, 3, 4]
    with pytest.raises(ValueError, match="lacks record_id"):
        sync.validate_workflow_sources(source, WORKFLOW_COLUMNS - {"record_id"})


@pytest.mark.parametrize("tenant, form, record", [(1, 20, 31), (2, 10, None), (None, 10, 31),
                                                   (1, 999, 31), (1, None, 31)])
def test_workflow_copy_rejects_invalid_links_instead_of_discarding_them(source, tenant, form, record):
    source.execute("INSERT INTO workflow_instances VALUES (5, ?, ?, ?)", (tenant, form, record))
    with pytest.raises(ValueError, match="foreign form|requires form_id"):
        sync.validate_workflow_sources(source, WORKFLOW_COLUMNS)
    assert source.execute("SELECT count(*) FROM workflow_instances").fetchone()[0] == 5


def test_workflow_copy_accepts_a_source_database_without_new_columns(source):
    source.executescript("""
        DROP TABLE workflow_instances;
        CREATE TABLE workflow_instances (id INTEGER PRIMARY KEY, tenant_id INTEGER, workflow_state TEXT);
        INSERT INTO workflow_instances VALUES (8, 1, '{}');
    """)
    sync.validate_workflow_sources(source, WORKFLOW_COLUMNS)
    unassigned = source.execute("SELECT NULL AS tenant_id").fetchone()
    assert sync.source_value(unassigned, "tenant_id", {}, table="workflow_instances") is None
