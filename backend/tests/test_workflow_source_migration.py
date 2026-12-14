import importlib.util
from io import StringIO
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import create_async_engine

from app.models.relational import Base


MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0058_workflow_source_keys.py"
INSTANCES = "workflow_instances"
APPROVALS = "workflow_approvals"
CHECK = "ck_workflow_instance_source"
SOURCE_INDEX = "ix_workflow_instances_source_status"
APPROVAL_INDEX = "ix_workflow_approvals_instance_id_id"
OLD_INDEX = "ix_workflow_instances_tenant_status_id"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("workflow_source_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn():
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            yield connection
    finally:
        engine.dispose()


def _legacy_tables(conn):
    sql = conn.exec_driver_sql
    sql("PRAGMA foreign_keys=ON")
    sql("""CREATE TABLE workflow_instances (
           id INTEGER PRIMARY KEY, tenant_id INTEGER, status TEXT, workflow_state TEXT)""")
    sql(f"CREATE INDEX {OLD_INDEX} ON workflow_instances (tenant_id, status, id)")
    sql("""CREATE TABLE workflow_approvals (
           id INTEGER PRIMARY KEY, instance_id INTEGER NOT NULL REFERENCES workflow_instances(id))""")
    sql("INSERT INTO workflow_instances VALUES (9, 2, 'pending', ?)", ('{"variables":{"form_id":3,"record_id":7}}',))
    sql("INSERT INTO workflow_approvals VALUES (11, 9)")


def _assert_schema(conn):
    inspector = sa.inspect(conn)
    columns = {c["name"]: c for c in inspector.get_columns(INSTANCES)}
    for key in ("form_id", "record_id"):
        column = columns[key]
        assert isinstance(column["type"], sa.Integer)
        assert column["nullable"] and column["default"] is None
    assert [c["name"] for c in inspector.get_check_constraints(INSTANCES)].count(CHECK) == 1
    for table, index, keys in (
        (INSTANCES, SOURCE_INDEX, ["tenant_id", "record_id", "form_id", "status"]),
        (APPROVALS, APPROVAL_INDEX, ["instance_id", "id"]),
    ):
        idx = next(idx for idx in inspector.get_indexes(table) if idx["name"] == index)
        assert not idx["unique"] and idx["column_names"] == keys


def test_upgrade_preserves_history_and_downgrade_keeps_approvals(conn, migration):
    _legacy_tables(conn)
    sql = conn.exec_driver_sql
    original = sql("SELECT * FROM workflow_instances").one()
    migration.upgrade()
    migration.upgrade()
    _assert_schema(conn)
    assert sql("SELECT * FROM workflow_instances").one() == (*original, None, None)
    with pytest.raises(sa.exc.IntegrityError, match=CHECK):
        sql("UPDATE workflow_instances SET record_id = 7")
    sql("UPDATE workflow_instances SET form_id = 3")
    sql("UPDATE workflow_instances SET record_id = 7")
    migration.downgrade()
    assert sql("SELECT * FROM workflow_instances").one() == original
    assert sql("SELECT * FROM workflow_approvals").one() == (11, 9)
    assert sql("PRAGMA foreign_keys").scalar() == 1
    assert sql("PRAGMA foreign_key_check").all() == []
    inspector = sa.inspect(conn)
    assert {idx["name"] for idx in inspector.get_indexes(INSTANCES)} == {OLD_INDEX}
    assert inspector.get_indexes(APPROVALS) == []
    assert inspector.get_check_constraints(INSTANCES) == []
    migration.upgrade()
    _assert_schema(conn)


@pytest.mark.parametrize("existing", [("form_id",), ("record_id",), ("form_id", "record_id")])
def test_upgrade_completes_partial_schema_without_replacing_values(conn, migration, existing):
    _legacy_tables(conn)
    sql = conn.exec_driver_sql
    for column in existing:
        sql(f"ALTER TABLE workflow_instances ADD COLUMN {column} INTEGER")
    if "form_id" in existing:
        sql("UPDATE workflow_instances SET form_id = 12")
    if len(existing) == 2:
        sql("UPDATE workflow_instances SET record_id = 15")
        sql(f"CREATE INDEX {SOURCE_INDEX} ON workflow_instances (tenant_id, record_id, form_id, status)")
    migration.upgrade()
    _assert_schema(conn)
    assert sql("SELECT form_id, record_id FROM workflow_instances").one() == (
        12 if "form_id" in existing else None, 15 if len(existing) == 2 else None,
    )
    assert sql("SELECT * FROM workflow_approvals").one() == (11, 9)
    with pytest.raises(sa.exc.IntegrityError, match=CHECK):
        sql("UPDATE workflow_instances SET form_id = NULL, record_id = 7")


def test_inconsistent_partial_source_is_not_repaired_by_guessing_or_deleting(conn, migration):
    _legacy_tables(conn)
    sql = conn.exec_driver_sql
    sql("ALTER TABLE workflow_instances ADD COLUMN form_id INTEGER")
    sql("ALTER TABLE workflow_instances ADD COLUMN record_id INTEGER")
    sql("UPDATE workflow_instances SET record_id = 15")
    original = sql("SELECT * FROM workflow_instances").one()
    with pytest.raises(sa.exc.IntegrityError, match=CHECK):
        migration.upgrade()
    assert sql("SELECT * FROM workflow_instances").one() == original
    assert sql("SELECT * FROM workflow_approvals").one() == (11, 9)
    assert sql("PRAGMA defer_foreign_keys").scalar() == 0
    assert not sa.inspect(conn).has_table("_alembic_tmp_workflow_instances")


@pytest.mark.asyncio
async def test_sqlite_startup_upgrades_legacy_database_without_backfill():
    from app.database import _ensure_sqlite_workflow_source_columns

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(_legacy_tables)
            await _ensure_sqlite_workflow_source_columns(connection)
            await _ensure_sqlite_workflow_source_columns(connection)
            await connection.run_sync(_assert_schema)
            rows = await connection.exec_driver_sql("SELECT id, form_id, record_id FROM workflow_instances")
            assert rows.one() == (9, None, None)
            with pytest.raises(sa.exc.IntegrityError, match=CHECK):
                await connection.exec_driver_sql("UPDATE workflow_instances SET record_id = 7")
    finally:
        await engine.dispose()


def test_model_baseline_already_contains_migration_objects(conn, migration):
    Base.metadata.create_all(conn)
    _assert_schema(conn)
    version = conn.exec_driver_sql("PRAGMA schema_version").scalar()
    migration.upgrade()
    assert conn.exec_driver_sql("PRAGMA schema_version").scalar() == version
    migration.downgrade()
    assert {"form_id", "record_id"}.isdisjoint(c["name"] for c in sa.inspect(conn).get_columns(INSTANCES))
    migration.upgrade()
    _assert_schema(conn)


def test_postgresql_offline_ddl_only_changes_structure(migration):
    output = StringIO()
    context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    with Operations.context(context):
        migration.upgrade()
        migration.downgrade()
    ddl = output.getvalue()
    assert "ADD COLUMN form_id INTEGER;" in ddl
    assert "ADD COLUMN record_id INTEGER;" in ddl
    assert f"ADD CONSTRAINT {CHECK} CHECK (record_id IS NULL OR form_id IS NOT NULL)" in ddl
    assert f"CREATE INDEX {SOURCE_INDEX} ON workflow_instances (tenant_id, record_id, form_id, status)" in ddl
    assert f"CREATE INDEX {APPROVAL_INDEX} ON workflow_approvals (instance_id, id)" in ddl
    assert ddl.index(f"DROP CONSTRAINT {CHECK}") < ddl.index("DROP COLUMN record_id")
    assert "UPDATE " not in ddl and "DELETE " not in ddl
