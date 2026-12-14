"""Synthetic records only. Exercise actual read-only SQL and streamed batches."""
import json

import pytest
import pytest_asyncio
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from scripts import assess_form_details as script


def field(id_=42, name="orderLines", **overrides):
    return {"id": id_, "field_name": name, "field_type": "json", "control_type": "field",
            "ui_config": {"controlType": "editable-table", "typeSettings": {
                "columns": [{"key": "qty", "type": "number", "label": "Secret", "required": True}],
                "maxRows": 2,
            }}, **overrides}


async def publish(db, form, fields, *, tenant=1, version=2, status="active"):
    snapshot = {"form": {"id": form, "tenant_id": tenant}, "fields": fields}
    await db.execute(text("""
        INSERT INTO form_versions (form_id, tenant_id, version, status, snapshot)
        VALUES (:form, :tenant, :version, :status, :snapshot)
    """), dict(form=form, tenant=tenant, version=version, status=status, snapshot=json.dumps(snapshot)))


@pytest_asyncio.fixture
async def sessions(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(path))
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "sqlite")
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    factory = async_sessionmaker(engine)
    try:
        async with factory.begin() as db:
            for sql in (
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY)",
                "INSERT INTO tenants VALUES (1), (2)",
                "CREATE TABLE forms (id INTEGER PRIMARY KEY, tenant_id INTEGER, storage_mode TEXT, table_name TEXT)",
                """INSERT INTO forms VALUES (1,1,'dynamic',NULL), (2,1,'physical_table','business_orders'),
                    (3,2,'business_table','business_orders'), (4,1,'dynamic',NULL)""",
                """CREATE TABLE form_versions (id INTEGER PRIMARY KEY, form_id INTEGER, tenant_id INTEGER,
                   version INTEGER, status TEXT, snapshot TEXT)""",
                """CREATE TABLE dynamic_records (id INTEGER PRIMARY KEY, tenant_id INTEGER, form_id INTEGER,
                   data TEXT, deleted_at TEXT)""",
                """CREATE TABLE business_orders (id INTEGER PRIMARY KEY, tenant_id INTEGER, deleted_at TEXT,
                   source_dynamic_record_id INTEGER, record_status TEXT, created_by INTEGER, updated_by INTEGER,
                   created_at TEXT, updated_at TEXT, order_lines TEXT)""",
            ):
                await db.execute(text(sql))
            for form in (1, 2, 3):
                await publish(db, form, [
                    field(), field(43, "old", archived=True),
                    field(44, "readonly", ui_config={"controlType": "readonly-table"}),
                    field(45, "uploads", ui_config={"controlType": "upload"}),
                ], tenant=2 if form == 3 else 1)
            await publish(db, 1, [], version=1, status="published")
            await publish(db, 1, [], version=3, status="draft")
            await publish(db, 1, [], version=4, tenant=2)
            await db.execute(text("""
                INSERT INTO dynamic_records (tenant_id,form_id,data,deleted_at)
                VALUES (:tenant,:form,:data,:deleted)
            """), [dict(tenant=1, form=1, data=data, deleted=deleted) for data, deleted in [
                ('{"orderLines":[{"qty":1},{"qty":2}]}', None), ('{"orderLines":[]}', None),
                ('{}', None), ('{"orderLines":[{"qty":true}]}', None),
                ('{"orderLines":"[]"}', None), ('{"orderLines":[{"qty":1,"qty":2}]}', None),
                ('not JSON Secret', None), ('{"orderLines":[{"qty":2}]}', "gone"),
            ]] + [dict(tenant=t, form=f, data="Secret", deleted=None) for t, f in [(2, 1), (1, 2), (1, 4)]])
            await db.execute(text("""
                INSERT INTO business_orders (tenant_id, order_lines, deleted_at) VALUES
                (1, :a, NULL), (1, :b, 'gone'), (1, NULL, NULL), (1, 'Secret', NULL),
                (1, :c, NULL), (2, :d, NULL)
            """), {"a": '[{"qty":2}]', "b": '[{"unknown":"Secret"}]',
                   "c": '[{"qty":1},{"qty":2},{"qty":3}]', "d": '[{"qty":5},{"qty":8}]'})
        yield factory
    finally:
        await engine.dispose()


def test_cli_rejects_missing_repeated_or_unsafe_scope():
    args = ["--tenant-id", "1", "--form-id", "2"]
    assert script.parse_args(args).batch_size == 200
    for bad in ([], args[:2], args[2:], args + ["--apply"], args + ["--form-id", "2"],
                args + ["--tenant-id", "2"], args + ["--batch-size", "1001"], args[:-1] + ["0"]):
        with pytest.raises(SystemExit):
            script.parse_args(bad)


@pytest.mark.asyncio
async def test_dynamic_reads_one_publication_and_tenant_in_read_only_batches(sessions):
    statements = []
    event.listen(sessions.kw["bind"].sync_engine, "before_cursor_execute",
                 lambda c, cursor, statement, *args: statements.append(statement.strip().split()[0]))
    report = await script.assess_form_details(sessions, tenant_id=1, form_id=1, batch_size=1)
    assert report == await script.assess_form_details(sessions, tenant_id=1, form_id=1, batch_size=100)
    assert set(statements) == {"SELECT", "BEGIN"}
    assert report["published_version"] == 2 and "Secret" not in json.dumps(report)
    assert report["records"]["active"] == {"total": 7, "invalid_payloads": 2, "with_issues": 4}
    assert report["records"]["deleted"] == {"total": 1, "invalid_payloads": 0, "with_issues": 0}
    detail, = report["fields"]
    assert detail["field_id"] == 42 and detail["deleted"]["array_items"] == 1
    assert detail["active"] == dict(missing_or_null=1, empty_arrays=1, nonempty_arrays=2,
                                    array_items=3, max_rows=2, invalid_json=0, not_array=1, invalid_arrays=1)
    assert report["pilot_blockers"] == ["requires_physical_parent", "review_invalid_records"]


@pytest.mark.asyncio
async def test_multiple_invalid_fields_count_the_parent_once(sessions):
    async with sessions.begin() as db:
        await publish(db, 4, [field(required=True), field(46, "otherLines")])
        await db.execute(text("UPDATE dynamic_records SET data=:data WHERE form_id=4"),
                         {"data": '{"orderLines":[],"otherLines":[{"qty":false}]}'})
    report = await script.assess_form_details(sessions, tenant_id=1, form_id=4)
    assert report["records"]["active"] == {"total": 1, "with_issues": 1, "invalid_payloads": 0}
    assert [f["active"]["invalid_arrays"] for f in report["fields"]] == [1, 1]


@pytest.mark.asyncio
async def test_shared_table_is_scoped_and_legacy_dynamic_copies_are_ignored(sessions):
    report = await script.assess_form_details(sessions, tenant_id=1, form_id=2, batch_size=2)
    assert report["records"]["active"] == {"total": 4, "invalid_payloads": 0, "with_issues": 2}
    assert report["records"]["deleted"]["with_issues"] == 1
    detail, = report["fields"]
    assert detail["active"]["array_items"] == 4 and detail["active"]["max_rows"] == 3
    assert detail["active"]["invalid_arrays"] == detail["active"]["invalid_json"] == 1
    assert detail["deleted"]["invalid_arrays"] == 1 and "Secret" not in json.dumps(report)
    other = await script.assess_form_details(sessions, tenant_id=2, form_id=3)
    assert other["records"]["active"]["total"] == 1 and other["fields"][0]["active"]["array_items"] == 2
    assert other["pilot_blockers"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "DELETE FROM forms WHERE id=2",
    "UPDATE forms SET tenant_id=2 WHERE id=2",
    "DELETE FROM form_versions WHERE form_id=2",
    "UPDATE forms SET table_name='t2_business_orders' WHERE id=2",
    "UPDATE forms SET table_name='dynamic_records' WHERE id=2",
    "UPDATE forms SET storage_mode='dynamic' WHERE id=2",
    "INSERT INTO forms VALUES (5,1,'business_table','business_orders')",
    "DROP TABLE business_orders",
    "ALTER TABLE business_orders RENAME COLUMN order_lines TO other",
])
async def test_missing_or_ambiguous_source_is_refused_without_provisioning(sessions, change):
    async with sessions.begin() as db:
        await db.execute(text(change))
    with pytest.raises(script.AssessmentError):
        await script.assess_form_details(sessions, tenant_id=1, form_id=2)
    if change.startswith("DROP"):
        async with sessions() as db:
            assert not await db.scalar(text("SELECT 1 FROM sqlite_master WHERE name='business_orders'"))


@pytest.mark.asyncio
async def test_published_ambiguity_and_no_details(sessions):
    async with sessions.begin() as db:
        await publish(db, 2, [field(), field(43, "order_lines")], version=3)
        await publish(db, 4, [field(42, "upload", ui_config={"controlType": "upload"})])
    with pytest.raises(script.AssessmentError, match="Ambiguous"):
        await script.assess_form_details(sessions, tenant_id=1, form_id=2)
    report = await script.assess_form_details(sessions, tenant_id=1, form_id=4)
    assert "no_editable_tables" in report["pilot_blockers"] and report["fields"] == []


@pytest.mark.asyncio
async def test_cli_sqlite_database_must_already_exist(sessions, tmp_path, monkeypatch, capsys):
    args = script.parse_args(["--tenant-id", "1", "--form-id", "2"])
    await script.main(args)
    output = capsys.readouterr().out
    assert json.loads(output)["mode"] == "read-only" and "Secret" not in output
    path = tmp_path / "absent.db"
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(path))
    with pytest.raises(SystemExit):
        await script.main(args)
    assert not path.exists()


@pytest.mark.parametrize("mode", ["public", "domains"])
def test_postgres_names_never_use_search_path(monkeypatch, mode):
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "postgresql")
    monkeypatch.setattr(settings, "DATABASE_SCHEMA_MODE", mode)
    studio, business = ("studio", "business") if mode == "domains" else ("public", "public")
    assert script._relation("form_versions", True) == f'"{studio}"."form_versions"'
    assert script._relation("dynamic_records", True) == f'"{business}"."dynamic_records"'
    assert script._relation("business_orders", True, physical=True) == f'"{business}"."business_orders"'
