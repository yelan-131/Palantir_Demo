"""Verify scoped physical SQL without requiring a live PostgreSQL deployment."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.models.relational import Base, OntologyObject, OntologyObjectSource, Tenant
from app.services import records
from app.services.form_engine import physical, sequences


@pytest.fixture
def domain_form(monkeypatch):
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "postgresql")
    monkeypatch.setattr(settings, "DATABASE_SCHEMA_MODE", "domains")
    monkeypatch.setattr(settings, "FORM_DDL_ENABLED", False)
    return SimpleNamespace(tenant_id=3, id=41, model_id=None, storage_mode="physical_table",
                           table_name="t3_business_parts")


CODE = SimpleNamespace(field_name="part_no", field_type="code", archived=False)


class Catalog:
    """Capture generated SQL, retaining raw catalog identifiers separately."""

    def __init__(self, columns=(), indexes=()):
        self.columns = set(columns)
        self.indexes = set(indexes)
        self.statements = []

    def begin_nested(self):
        return nullcontext()

    async def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        self.statements.append((sql, params))
        if "information_schema.columns" in sql:
            return SimpleNamespace(all=lambda: [(name, "text") for name in self.columns])
        if "pg_indexes" in sql:
            return SimpleNamespace(scalars=lambda: self.indexes)
        if sql.startswith("CREATE TABLE"):
            self.columns.update({"id", "tenant_id", "deleted_at"})


@pytest.mark.asyncio
async def test_domain_provisioning_routes_catalog_ddl_and_references(monkeypatch, domain_form):
    monkeypatch.setattr(physical, "DB_TYPE", "postgresql")
    monkeypatch.setattr(settings, "FORM_DDL_ENABLED", True)
    guard = Mock(wraps=physical.require_form_ddl)
    monkeypatch.setattr(physical, "require_form_ddl", guard)
    db = Catalog()
    await physical._ensure_physical_form_table(db, domain_form, [CODE])
    await physical._physical_table_column_types(db, domain_form.table_name)
    ddl = [sql for sql, _ in db.statements if sql.startswith(("CREATE", "ALTER"))]
    assert guard.call_count == len(ddl) == 4
    assert 'CREATE TABLE IF NOT EXISTS "business"."t3_business_parts"' in ddl[0]
    assert 'REFERENCES "iam"."tenants"(id)' in ddl[0]
    assert ddl[0].count('REFERENCES "iam"."users"(id)') == 2
    assert 'ix_t3_business_parts_tenant_deleted_id ON "business"."t3_business_parts"' in ddl[1]
    assert 'ALTER TABLE "business"."t3_business_parts" ADD COLUMN part_no TEXT' in ddl[2]
    assert 'uq_t3_business_parts_part_no_code ON "business"."t3_business_parts"' in ddl[3]
    for sql, params in db.statements:
        if "information_schema.columns" in sql or "pg_indexes" in sql:
            assert ":schema" in sql and params["schema"] == "business"
            assert domain_form.table_name in params.values()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["table", "index", "column", "unique_index"])
async def test_missing_storage_requires_ddl_permission_before_mutation(monkeypatch, domain_form, missing):
    monkeypatch.setattr(physical, "DB_TYPE", "postgresql")
    guard = Mock(wraps=physical.require_form_ddl)
    monkeypatch.setattr(physical, "require_form_ddl", guard)
    db = Catalog(["id", "part_no"], ["ix_t3_business_parts_tenant_deleted_id", "uq_t3_business_parts_part_no_code"])
    if missing == "table":
        db.columns.clear()
    elif missing == "column":
        db.columns.remove("part_no")
    else:
        db.indexes.remove("ix_t3_business_parts_tenant_deleted_id" if missing == "index"
                          else "uq_t3_business_parts_part_no_code")
    with pytest.raises(HTTPException):
        await physical._ensure_physical_form_table(db, domain_form, [CODE])
    guard.assert_called_once()
    assert all(sql.startswith("SELECT") for sql, _ in db.statements)


@pytest.mark.asyncio
async def test_concurrent_provisioning_finishes_before_the_permission_check(monkeypatch, domain_form):
    monkeypatch.setattr(physical, "DB_TYPE", "postgresql")
    guard = Mock(wraps=physical.require_form_ddl)
    monkeypatch.setattr(physical, "require_form_ddl", guard)
    db = Catalog()
    execute = db.execute

    async def provision_while_waiting(statement, params=None):
        if "pg_advisory_xact_lock" in str(statement):
            db.columns.update({"id", "part_no"})
            db.indexes.update({"ix_t3_business_parts_tenant_deleted_id", "uq_t3_business_parts_part_no_code"})
        return await execute(statement, params)

    db.execute = provision_while_waiting
    await physical._ensure_physical_form_table(db, domain_form, [CODE])
    guard.assert_not_called()
    assert all(sql.startswith("SELECT") for sql, _ in db.statements)


@pytest.mark.asyncio
async def test_domain_table_collision_check_uses_the_business_namespace(domain_form):
    db = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(), scalar=AsyncMock(return_value=True),
    )
    with pytest.raises(HTTPException) as error:
        await physical.require_unused_form_table(db, domain_form.tenant_id, domain_form.table_name)
    assert error.value.status_code == 409
    assert db.scalar.await_args.args[1] == {"name": '"business"."t3_business_parts"'}


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_long_index_names_do_not_trigger_ddl_on_every_read(monkeypatch, domain_form, legacy):
    monkeypatch.setattr(physical, "DB_TYPE", "postgresql")
    monkeypatch.setattr(physical, "require_form_ddl", Mock(side_effect=AssertionError("unexpected DDL")))
    name = domain_form.table_name = "t3_business_" + "a" * 51
    indexes = [f"ix_{name}_tenant_deleted_id", f"uq_{name}_part_no_code"]
    stored = [index[:63] if legacy else physical._index_name(index, set()) for index in indexes]
    assert all(len(index) == 63 for index in stored)
    if not legacy:
        assert stored[1] != physical._index_name(f"uq_{name}_another_code", set())
    db = Catalog(["id", "part_no"], stored)
    await physical._ensure_physical_form_table(db, domain_form, [CODE])
    assert len(db.statements) == 2


@pytest.mark.asyncio
async def test_record_approval_and_counter_queries_avoid_unqualified_names(monkeypatch, domain_form):
    # SQLite attachments emulate the two namespaces. Decoy main tables ensure
    # an unqualified lookup does not silently succeed via SQLite's search order.
    monkeypatch.setattr(physical, "DB_TYPE", "sqlite")
    monkeypatch.setattr(records, "_ensure_physical_form_table", AsyncMock())
    monkeypatch.setattr(records, "change_audit", AsyncMock())
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with async_sessionmaker(engine).begin() as db:
            # Activating a draft also holds the tenant write lock and looks up
            # published ontology bindings. Keep the actual guard in this test.
            await db.run_sync(lambda session: Base.metadata.create_all(
                session.connection(), tables=[Tenant.__table__, OntologyObject.__table__, OntologyObjectSource.__table__],
            ))
            db.add(Tenant(id=3, name="Routing", slug="routing"))
            await db.flush()
            for sql in (
                "ATTACH DATABASE ':memory:' AS business",
                "ATTACH DATABASE ':memory:' AS audit",
                "CREATE TABLE t3_business_parts (decoy INTEGER)",
                "CREATE TABLE audit_logs (decoy INTEGER)",
                "CREATE TABLE form_code_sequences (decoy INTEGER)",
                """CREATE TABLE business.t3_business_parts (
                    id INTEGER, tenant_id INTEGER, record_status TEXT, part_no TEXT,
                    deleted_at TEXT, updated_at TEXT, updated_by INTEGER)""",
                """INSERT INTO business.t3_business_parts (id,tenant_id,record_status,part_no)
                   VALUES (7,3,'draft','P-021'), (8,4,'draft','P-099')""",
                "CREATE TABLE audit.audit_logs (tenant_id INTEGER, resource_id INTEGER, resource_type TEXT)",
                "INSERT INTO audit.audit_logs VALUES (3,7,'form_application:41')",
                """CREATE TABLE business.form_code_sequences (
                    tenant_id INTEGER, form_id INTEGER, field_name TEXT, period_key TEXT, next_value INTEGER,
                    updated_at TEXT, UNIQUE(tenant_id,form_id,field_name,period_key))""",
            ):
                await db.execute(text(sql))
            record = await records.read_raw(db, domain_form, 7, fields=[CODE])
            assert record["data"] == {"part_no": "P-021"}
            await records.set_record_status(db, domain_form, record, "pending", {"tenant_id": 3, "uid": 12})
            visible = [item["id"] async for item in records.iter_raw(
                db, domain_form, fields=[CODE], approval_statuses={"pending"},
            )]
            assert visible == [7]
            assert await sequences._code_value_exists(db, 3, domain_form, "part_no", "P-021")
            for expected in (22, 23):
                assert await sequences._allocate_code_sequence(
                    db, 3, domain_form, "part_no", {"datePattern": "none"},
                ) == expected
    finally:
        await engine.dispose()
