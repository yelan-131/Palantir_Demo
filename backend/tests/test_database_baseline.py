"""Run only inside an explicitly disposable PostgreSQL copy of the migrated baseline."""
import importlib.util
import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def migration(name):
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


baseline = migration("0059_restore_baseline")
keys = migration("0060_form_tenant_keys")


@pytest.fixture
def conn():
    url = os.environ.get("BASELINE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires a disposable PostgreSQL baseline database")
    if not (sa.engine.make_url(url).database or "").startswith("baseline_verify_"):
        pytest.fail("Use a disposable baseline_verify_* database")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as db, Operations.context(MigrationContext.configure(db)):
            assert db.exec_driver_sql("SELECT current_database()").scalar().startswith("baseline_verify_")
            db.exec_driver_sql("SET LOCAL lock_timeout = '3s'")
            yield db  # Connection.close rolls back even the test DDL.
    finally:
        engine.dispose()


def column_state(conn, tables):
    return conn.execute(sa.text("""
        SELECT table_name, column_name, data_type, character_maximum_length, is_nullable, column_default
        FROM information_schema.columns WHERE table_schema='public' AND table_name = ANY(:names)
        ORDER BY table_name, ordinal_position
    """), {"names": tables}).all()


def test_missing_tables_timestamps_and_empty_config_converge_without_losing_rows(conn):
    sql = conn.exec_driver_sql
    missing = [*baseline.BUSINESS_TABLES, "ai_confirmation_tokens"]
    tables = [*missing, *baseline.TIMESTAMP_TABLES, "tenants"]
    before = column_state(conn, tables)
    sql("DROP TABLE " + ", ".join("public." + t for t in missing))
    for table in baseline.TIMESTAMP_TABLES:
        sql(f"ALTER TABLE public.{table} ALTER COLUMN created_at DROP NOT NULL, "
            "ALTER COLUMN updated_at DROP NOT NULL")
    sql("ALTER TABLE tenants ALTER COLUMN config DROP NOT NULL, ALTER COLUMN limits DROP NOT NULL")
    sql("""INSERT INTO tenants (id,name,slug,config,limits,updated_at)
           VALUES (9001,'One','one-test',NULL,'{"quota":0}','2020-01-02'),
                  (9002,'Two','two-test','{"active":false}',NULL,'2020-01-02')""")
    sql("ALTER TABLE system_settings ALTER COLUMN value TYPE json USING value::json")
    sql("""INSERT INTO system_settings (key,value) VALUES ('test.nested','{"literal":"中文","arr":[1,true]}')""")
    baseline.upgrade()
    baseline.upgrade()
    assert column_state(conn, tables) == before
    assert sql("SELECT config, limits, updated_at::date::text FROM tenants WHERE id>=9001 ORDER BY id").all() == [
        ({}, {"quota": 0}, "2020-01-02"), ({"active": False}, {}, "2020-01-02"),
    ]
    assert sql("SELECT value FROM system_settings WHERE key='test.nested'").scalar() == {
        "literal": "中文", "arr": [1, True],
    }
    inspector = sa.inspect(conn)
    for table, (_, suffix, _) in baseline.BUSINESS_TABLES.items():
        assert {idx["name"] for idx in inspector.get_indexes(table)} == {
            f"ix_{table}_tenant_id", f"ix_{table}_tenant_{suffix}",
        }
        assert "tenants" in {fk["referred_table"] for fk in inspector.get_foreign_keys(table)}
    assert sql("SELECT count(*) FROM warehouses").scalar() == 0
    sql("INSERT INTO warehouses (name,location,capacity,tenant_id) VALUES ('W','L',5,9001)")
    baseline.downgrade()
    assert sql("SELECT capacity FROM warehouses WHERE name='W'").scalar() == 5


@pytest.mark.parametrize("invalid", ["timestamp", "duplicate"])
def test_unrecoverable_values_abort_without_silent_fixes(conn, invalid):
    sql = conn.exec_driver_sql
    sql("ALTER TABLE system_settings ALTER COLUMN created_at DROP NOT NULL, "
        "ALTER COLUMN value TYPE json USING value::json")
    if invalid == "timestamp":
        sql("INSERT INTO system_settings (key,value,created_at) VALUES ('test.invalid','{}',NULL)")
    else:
        sql("""INSERT INTO system_settings (key,value) VALUES ('test.invalid','{"a":1,"a":2}')""")
    with pytest.raises(sa.exc.DBAPIError, match="created_at|Review system_settings"):
        with conn.begin_nested():
            baseline.upgrade()
    row = sql("SELECT value::text, created_at FROM system_settings WHERE key='test.invalid'").one()
    if invalid == "timestamp":
        assert row.created_at is None
    else:
        assert row[0] == '{"a":1,"a":2}'


def legacy_forms(conn, kind):
    sql = conn.exec_driver_sql
    sql("DROP INDEX public.uq_forms_tenant_table_name")
    sql("ALTER TABLE forms DROP CONSTRAINT forms_tenant_id_fkey, DROP CONSTRAINT ck_forms_table_owner, "
        "ALTER COLUMN tenant_id DROP NOT NULL")
    if kind in {"constraint", "both"}:
        sql("ALTER TABLE forms ADD CONSTRAINT forms_code_key UNIQUE(code)")
    if kind in {"index", "both"}:
        sql("CREATE UNIQUE INDEX ix_forms_code ON forms(code)")
    if kind == "constraint":
        sql("ALTER TABLE forms DROP CONSTRAINT uq_forms_tenant_code")
        sql("CREATE UNIQUE INDEX uq_forms_tenant_code ON forms(tenant_id,code)")
    sql("INSERT INTO tenants (id,name,slug) VALUES (9001,'One','one-test'),(9002,'Two','two-test')")
    sql("INSERT INTO forms (tenant_id,name,code,table_name) VALUES (9001,'Order','order','business_order')")


@pytest.mark.parametrize("kind", ["constraint", "index", "both"])
def test_codes_and_table_bindings_are_unique_within_each_tenant(conn, kind):
    legacy_forms(conn, kind)
    sql = conn.exec_driver_sql
    # Older dashboards can point at one legacy table, with rows filtered by tenant.
    sql("INSERT INTO forms (tenant_id,name,code,table_name) VALUES (9002,'Legacy','legacy','business_order')")
    keys.upgrade()
    keys.upgrade()
    keys.downgrade()
    with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
        sql("INSERT INTO forms (tenant_id,name,code) VALUES (9002,'Two','order')")
    keys.upgrade()
    sql("INSERT INTO forms (tenant_id,name,code,table_name) VALUES (9002,'Two','order','t9002_business_order')")
    for values in ("9001,'One','order',NULL", "9002,'Two','other','business_order'",
                   "9001,'Bad owner','other','t9002_business_new'",
                   "NULL,'Unknown','other',NULL", "9003,'Missing','other',NULL"):
        with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
            sql(f"INSERT INTO forms (tenant_id,name,code,table_name) VALUES ({values})")
    with pytest.raises(sa.exc.DBAPIError, match="cross-tenant duplicate"), conn.begin_nested():
        keys.downgrade()
    assert sql("SELECT table_name FROM forms WHERE code='order' ORDER BY tenant_id").scalars().all() == [
        "business_order", "t9002_business_order",
    ]


@pytest.mark.parametrize("bad_ddl", [
    "UPDATE forms SET tenant_id=NULL WHERE code='order'",
    "UPDATE forms SET tenant_id=9310 WHERE code='order'",
    "UPDATE forms SET table_name='t9002_business_order' WHERE code='order'",
    "CREATE TABLE code_ref(code varchar(100) REFERENCES forms(code))",
    "CREATE UNIQUE INDEX another_code_key ON forms(code)",
    "ALTER TABLE forms DROP CONSTRAINT uq_forms_tenant_code; CREATE INDEX uq_forms_tenant_code ON forms(code)",
])
def test_migration_refuses_unresolved_ownership_or_unsafe_keys(conn, bad_ddl):
    legacy_forms(conn, "index")
    conn.exec_driver_sql(bad_ddl)
    with pytest.raises(sa.exc.DBAPIError), conn.begin_nested():
        keys.upgrade()
    assert conn.exec_driver_sql("SELECT to_regclass('public.ix_forms_code') IS NOT NULL").scalar()
    assert conn.exec_driver_sql("SELECT to_regclass('public.uq_forms_tenant_table_name') IS NULL").scalar()


def test_schema_rehearsal_preserves_relations_and_moves_back(conn):
    """Exercise the actual preflight inventory in a disposable database, never production."""
    sql = conn.exec_driver_sql
    path = Path(__file__).resolve().parents[2] / "docs/design/database/preflight.sql"
    # Reuse the read-only inventory CTE instead of maintaining a second copy of 110 table names.
    query = path.read_text().split("WITH domains(target, names) AS", 1)[1].split("), expected AS", 1)[0]
    fixed = sql("WITH domains(target, names) AS" + query + ") SELECT name,target FROM assigned").all()
    from app.core.database_domains import DOMAIN_TABLES_V1

    targets = dict(fixed)
    assert targets == {name: domain for domain, names in DOMAIN_TABLES_V1.items() for name in names}
    assert len(targets) == len(fixed) == 110 and len(set(targets.values())) == 11
    assert set(targets) | {"alembic_version"} == set(sa.inspect(conn).get_table_names(schema="public"))
    sql("INSERT INTO tenants(id,name,slug) VALUES (9001,'Demo','schema-demo')")
    for table in ("t9001_business_sample", "analysis_legacy"):
        sql(f"CREATE TABLE public.{table} (id serial PRIMARY KEY, tenant_id integer REFERENCES public.tenants(id))")
        sql(f"INSERT INTO public.{table} (tenant_id) VALUES (9001)")
        sql(f"INSERT INTO public.forms (tenant_id, name, code, table_name, storage_mode) "
            f"VALUES (9001,'Test','{table}','{table}','physical_table')")
    for table, in sql("SELECT table_name FROM public.forms WHERE storage_mode='physical_table'"):
        assert table not in targets
        targets[table] = "business"

    def objects():
        return {oid: (schema, name, kind) for oid, schema, name, kind in sql("""
            SELECT c.oid,n.nspname,c.relname,c.relkind FROM pg_class c
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname NOT LIKE 'pg_%%' AND n.nspname <> 'information_schema'
            AND c.relkind IN ('r','i','S')
        """)}

    def references():
        return set(sql("SELECT oid,conrelid,confrelid FROM pg_constraint WHERE contype='f'"))

    initial = objects()
    fks = references()
    quote = conn.dialect.identifier_preparer.quote
    for domain in sorted(set(targets.values())):
        sql(f"CREATE SCHEMA {quote(domain)}")
    for table, domain in sorted(targets.items()):
        sql(f"ALTER TABLE public.{quote(table)} SET SCHEMA {quote(domain)}")
    moved = objects()
    assert set(initial) == set(moved) and references() == fks
    assert {name: schema for schema, name, kind in moved.values() if kind == "r"} == {
        **targets, "alembic_version": "public",
    }
    assert sql("SELECT count(*) FROM business.t9001_business_sample b "
               "JOIN iam.tenants t ON t.id=b.tenant_id WHERE t.id=9001").scalar() == 1
    assert sql("SELECT pg_get_serial_sequence('business.analysis_legacy','id')").scalar().startswith("business.")
    for table, domain in sorted(targets.items(), reverse=True):
        sql(f"ALTER TABLE {quote(domain)}.{quote(table)} SET SCHEMA public")
    for domain in sorted(set(targets.values())):
        sql(f"DROP SCHEMA {quote(domain)} RESTRICT")
    assert objects() == initial and references() == fks
    assert sql("SELECT tenant_id FROM public.t9001_business_sample").scalar() == 9001
