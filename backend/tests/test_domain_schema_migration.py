"""Exercise revision 0061 in a disposable 0060 PostgreSQL baseline, rolling back each test."""
import importlib.util
import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0061_domain_schemas.py"
spec = importlib.util.spec_from_file_location("domain_schemas", path)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


@pytest.fixture
def conn():
    url = os.environ.get("BASELINE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires a disposable PostgreSQL 0060 baseline")
    parsed = sa.engine.make_url(url)
    if parsed.get_backend_name() != "postgresql" or not (parsed.database or "").startswith("baseline_verify_"):
        pytest.fail("Use a disposable baseline_verify_* PostgreSQL database")
    engine = sa.create_engine(parsed)
    try:
        with engine.connect() as db, Operations.context(MigrationContext.configure(db, opts={"database_schema_mode": "domains"})):
            sql = db.exec_driver_sql
            assert sql("SELECT current_database()").scalar().startswith("baseline_verify_")
            assert sql("SELECT version_num FROM public.alembic_version").scalars().all() == [migration.down_revision]
            sql("SET LOCAL lock_timeout = '3s'")
            # Use explicit IDs so rollback leaves even the baseline sequences unchanged.
            sql("INSERT INTO public.tenants(id,name,slug) VALUES "
                "(98001,'Alpha','domain-alpha'),(98002,'Beta','domain-beta')")
            try:
                yield db
            finally:
                db.rollback()
    finally:
        engine.dispose()


def _register(conn, form_id, tenant, table, *, moved=False, mode="physical_table"):
    schema = "studio" if moved else "public"
    conn.execute(sa.text(f"""
        INSERT INTO {schema}.forms (id, tenant_id, name, code, table_name, storage_mode)
        VALUES (:id, :tenant, :name, :code, :table, :mode)
    """), {"id": form_id, "tenant": tenant, "name": "Fixture", "code": f"domain-{form_id}",
           "table": table, "mode": mode})


def _physical(conn, name, *, moved=False):
    schema, iam = ("business", "iam") if moved else ("public", "public")
    conn.exec_driver_sql(f"""
        CREATE TABLE {schema}.{name} (
            id serial PRIMARY KEY,
            tenant_id integer NOT NULL REFERENCES {iam}.tenants(id),
            record_status varchar(50) DEFAULT 'active',
            created_by integer REFERENCES {iam}.users(id),
            updated_by integer REFERENCES {iam}.users(id),
            source_dynamic_record_id integer UNIQUE,
            deleted_at timestamp, created_at timestamp DEFAULT now(), updated_at timestamp DEFAULT now(),
            note text
        )
    """)
    conn.exec_driver_sql(f"CREATE INDEX ix_{name}_rows ON {schema}.{name}(tenant_id, deleted_at, id)")


def _objects(conn):
    # A row copy or an index rebuild changes the OID or physical file number.
    return {oid: (schema, name, kind, file_no) for oid, schema, name, kind, file_no in conn.exec_driver_sql("""
        SELECT c.oid, n.nspname, c.relname, c.relkind, c.relfilenode
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname NOT LIKE 'pg_%%' AND n.nspname <> 'information_schema'
          AND c.relkind IN ('r','i','S')
    """)}


def _references(conn):
    return set(conn.exec_driver_sql(
        "SELECT oid, conrelid, confrelid, conindid FROM pg_catalog.pg_constraint WHERE contype='f'"
    ))


def test_ordinary_upgrade_cannot_move_public_tables(conn):
    migration.op.get_context().opts["database_schema_mode"] = "public"
    with pytest.raises(RuntimeError, match="DATABASE_SCHEMA_MODE=domains"):
        migration.upgrade()
    assert conn.exec_driver_sql("SELECT to_regclass('public.forms') IS NOT NULL").scalar()
    assert not conn.exec_driver_sql("SELECT to_regnamespace('studio') IS NOT NULL").scalar()


def test_move_and_reverse_preserve_storage_links_and_new_forms(conn):
    from app.core.database_domains import DOMAIN_TABLES_V1

    sql = conn.exec_driver_sql
    targets = {name: schema for schema, tables in DOMAIN_TABLES_V1.items() for name in tables}
    assert len(DOMAIN_TABLES_V1) == 11 and len(targets) == 110
    assert set(sa.inspect(conn).get_table_names(schema="public")) == set(targets) | {"alembic_version"}
    for fid, tenant, name in (
        (98101, 98001, "t98001_business_orders"),
        (98102, 98002, "t98002_analysis_report"),
        (98103, 98001, "analysis_legacy"),
        (98104, 98002, "analysis_legacy"),
    ):
        if name not in targets:
            _physical(conn, name)
            targets[name] = "business"
        _register(conn, fid, tenant, name, mode="business_table" if name == "analysis_legacy" else "physical_table")
        sql(f"INSERT INTO public.{name}(tenant_id,note) VALUES ({tenant},'row-{fid}')")
    sql("CREATE TABLE public.business_unregistered_backup (id integer)")
    sql("INSERT INTO public.business_unregistered_backup VALUES (37)")
    before, fks = _objects(conn), _references(conn)
    migration.upgrade()
    moved = _objects(conn)
    assert _references(conn) == fks
    assert {oid: v[1:] for oid, v in moved.items()} == {oid: v[1:] for oid, v in before.items()}
    assert {name: ns for ns, name, kind, _ in moved.values() if kind == "r"} == {
        **targets, "alembic_version": "public", "business_unregistered_backup": "public",
    }
    assert sql("SELECT id FROM public.business_unregistered_backup").scalar() == 37
    assert sql("""SELECT f.id,b.note FROM studio.forms f JOIN business.analysis_legacy b USING(tenant_id)
                  JOIN iam.tenants t ON t.id=f.tenant_id WHERE f.table_name='analysis_legacy' ORDER BY f.id""").all() == [
        (98103, "row-98103"), (98104, "row-98104"),
    ]
    assert sql("SELECT pg_get_serial_sequence('business.analysis_legacy','id')").scalar().startswith("business.")
    assert sql("INSERT INTO business.analysis_legacy(tenant_id) VALUES (98001) RETURNING id").scalar() == 3
    assert sql("SELECT to_regclass('business.ix_analysis_legacy_rows') IS NOT NULL").scalar()

    new = "t98001_analysis_new"
    _physical(conn, new, moved=True)
    _register(conn, 98105, 98001, new, moved=True)
    sql(f"INSERT INTO business.{new}(tenant_id,note) VALUES (98001,'post-upgrade')")
    updated, new_fks = _objects(conn), _references(conn)
    migration.downgrade()
    assert _objects(conn) == {oid: ("public", *info[1:]) for oid, info in updated.items()}
    assert _references(conn) == new_fks
    assert not set(DOMAIN_TABLES_V1).intersection(sa.inspect(conn).get_schema_names())
    assert sql(f"SELECT note FROM public.{new}").scalar() == "post-upgrade"
    migration.upgrade()
    assert _objects(conn) == updated


@pytest.mark.parametrize("problem,expected", [
    ("schema", "Already existing"), ("missing", "Missing or unsupported"), ("view", "Missing or unsupported"),
    ("reserved", "Invalid physical"), ("unbound", "Invalid physical"),
    ("layout", "Unexpected physical"), ("owner", "Unregistered tenant"),
])
def test_upgrade_refuses_inconsistent_sources(conn, problem, expected):
    sql = conn.exec_driver_sql
    name = "t98001_business_check"
    if problem == "schema":
        sql("CREATE SCHEMA business")
    elif problem == "reserved":
        _register(conn, 98101, 98001, "users")
    elif problem == "unbound":
        _register(conn, 98101, 98001, None)
    else:
        _register(conn, 98101, 98001, name)
        if problem == "view":
            sql(f"CREATE VIEW public.{name} AS SELECT 1 AS id")
        elif problem == "layout":
            sql(f"CREATE TABLE public.{name}(id serial PRIMARY KEY)")
        elif problem == "owner":
            _physical(conn, name)
            sql(f"INSERT INTO public.{name}(tenant_id) VALUES (98002)")
    before = _objects(conn)
    with pytest.raises(RuntimeError, match=expected), conn.begin_nested():
        migration.upgrade()
    assert _objects(conn) == before
    assert sql("SELECT to_regnamespace('studio') IS NULL").scalar()


def test_downgrade_refuses_public_collisions_and_unknown_objects(conn):
    migration.upgrade()
    before = _objects(conn)
    for ddl, error, reason in (
        ("CREATE TABLE public.forms(id integer)", RuntimeError, "Destination already exists"),
        ("CREATE TABLE business.extra(id integer)", RuntimeError, "Unregistered module object"),
        ("CREATE SEQUENCE business.extra_seq", sa.exc.DBAPIError, "business"),
    ):
        with pytest.raises(error, match=reason), conn.begin_nested():
            conn.exec_driver_sql(ddl)
            migration.downgrade()
        assert _objects(conn) == before
        assert conn.exec_driver_sql("SELECT count(*) FROM iam.tenants WHERE id IN (98001,98002)").scalar() == 2
