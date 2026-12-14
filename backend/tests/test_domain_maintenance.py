"""Exercise maintenance plans using synthetic catalogs and in-memory source rows."""

import importlib.util
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.core import database_domains as domains


def load_script(name):
    path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


materialize = load_script("materialize_business_forms")
normalize = load_script("normalize_business_form_fields")
sync = load_script("sync_sqlite_to_postgres")


@pytest.fixture
def pg(monkeypatch):
    monkeypatch.setattr(domains.settings, "DATABASE_BACKEND", "postgresql")
    monkeypatch.setattr(domains.settings, "DATABASE_SCHEMA_MODE", "domains")
    monkeypatch.setattr(domains.settings, "FORM_DDL_ENABLED", "auto")
    db = MagicMock()
    db.get_bind.return_value.dialect.name = "postgresql"
    db.execute = AsyncMock(return_value=MagicMock())
    db.scalar = AsyncMock(return_value=None)
    return db


@pytest.mark.asyncio
async def test_form_maintenance_separates_registry_and_business_ddl(pg, monkeypatch):
    with pytest.raises(HTTPException):
        await materialize.matching_forms(pg, 1, apply=True, materialize=True)
    pg.execute.assert_not_awaited()
    monkeypatch.setattr(domains.settings, "FORM_DDL_ENABLED", True)
    with pytest.raises(ValueError, match="Unknown tenant"):
        await materialize.matching_forms(pg, 1, apply=True, physical=True)
    assert 'LOCK TABLE "studio"."forms"' in str(pg.execute.await_args.args[0])
    await materialize._create_table(pg, "t1_business_order", [])
    ddl, index = [str(call.args[0]) for call in pg.execute.await_args_list[-2:]]
    assert 'CREATE TABLE "business"."t1_business_order"' in ddl
    assert 'REFERENCES "iam"."tenants"' in ddl and 'REFERENCES "iam"."users"' in ddl
    assert 'ix_t1_business_order_tenant_deleted_id ON "business"."t1_business_order"' in index
    await normalize.existing_columns(pg, "t1_business_order")
    assert pg.execute.await_args.args[1] == {"schema": "business", "table_name": "t1_business_order"}
    await materialize._require_unused_name(pg, "t1_business_order", [])
    assert pg.scalar.await_args.args[1] == {"name": '"business"."t1_business_order"'}


def test_import_layout_uses_target_catalog_not_backend_config():
    catalog = [(schema, name) for name, schema in domains.TABLE_DOMAINS.items()]
    catalog += [("business", "t2_analysis_orders"), ("public", "alembic_version"),
                ("public", "audit_logs_backup")]
    assert sync.target_layout(catalog) == {**domains.TABLE_DOMAINS, "t2_analysis_orders": "business"}
    assert sync.target_layout([("public", "forms")]) == {"forms": "public"}
    for rows in ([("public", "forms"), ("studio", "forms")],
                 [("iam", "tenants"), ("public", "forms")],
                 [("workflow", "forms")], [("analytics", "t2_analysis_orders")]):
        with pytest.raises(ValueError):
            sync.target_layout(rows)


def test_import_requires_registered_physical_table_and_owned_rows():
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript("""
            CREATE TABLE forms (tenant_id INTEGER, storage_mode TEXT, table_name TEXT);
            INSERT INTO forms VALUES (2, 'physical_table', 't2_analysis_orders');
            CREATE TABLE t2_analysis_orders (id INTEGER, tenant_id INTEGER);
            INSERT INTO t2_analysis_orders VALUES (1, 2);
        """)
        targets = {"forms": "studio", "t2_analysis_orders": "business"}
        source = set(targets)
        sync.validate_physical_tables(conn, source, targets)
        with pytest.raises(ValueError, match="sets differ"):
            sync.validate_physical_tables(conn, source, {**targets, "business_extra": "business"})
        conn.execute("UPDATE t2_analysis_orders SET tenant_id=3")
        with pytest.raises(ValueError, match="foreign rows"):
            sync.validate_physical_tables(conn, source, targets)
        conn.execute("UPDATE forms SET tenant_id=3")
        with pytest.raises(ValueError, match="tenant namespace"):
            sync.validate_physical_tables(conn, source, targets)
        conn.execute("DELETE FROM forms")
        with pytest.raises(ValueError, match="Unregistered"):
            sync.validate_physical_tables(conn, source, targets)
        conn.executescript("""
            ALTER TABLE t2_analysis_orders RENAME TO analysis_orders;
            INSERT INTO forms VALUES (2, 'physical_table', 'analysis_orders'),
                                     (3, 'physical_table', 'analysis_orders');
            INSERT INTO analysis_orders VALUES (2, 2);
        """)
        shared = {"forms": "studio", "analysis_orders": "business"}
        sync.validate_physical_tables(conn, set(shared), shared)
        conn.execute("INSERT INTO forms VALUES (3, 'physical_table', 'analysis_orders')")
        with pytest.raises(ValueError, match="Duplicate"):
            sync.validate_physical_tables(conn, set(shared), shared)
    finally:
        conn.close()


def test_import_cross_schema_dependencies_and_restricted_truncate(monkeypatch):
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    targets = {"forms": "studio", "tenants": "iam", "form_physical_fields": "studio"}
    cur.fetchall.return_value = [
        ("studio", "forms", "iam", "tenants"),
        ("studio", "form_physical_fields", "studio", "forms"),
    ]
    dependencies = sync.postgres_fk_dependencies(conn, targets)
    source = {"forms", "tenants"}
    assert sync.insertion_order(source, dependencies) == ["tenants", "forms"]
    plan = sync.truncate_plan(source, dependencies)
    assert plan == set(targets)
    with pytest.raises(ValueError, match="Unmanaged dependency"):
        sync.truncate_plan(source, {**dependencies, "archive.old_forms": {"forms"}})

    monkeypatch.setattr(sync.psycopg2.extensions, "quote_ident", lambda name, _: f'"{name}"')
    for dry_run in (True, False):
        cur.reset_mock()
        cur.fetchone.return_value = (1,)
        with pytest.raises(ValueError, match="nonempty"):
            sync.prepare_truncate(cur, source, targets, plan, dry_run=dry_run)
        statements = [call.args[0].as_string(None) for call in cur.execute.call_args_list]
        assert not any("TRUNCATE" in statement for statement in statements)
        assert statements[0].startswith("SELECT" if dry_run else "LOCK")
    cur.fetchone.return_value = None
    sync.prepare_truncate(cur, source, targets, plan, dry_run=False)
    statement = cur.execute.call_args.args[0].as_string(None)
    assert statement.endswith("RESTART IDENTITY RESTRICT")
    assert 'ONLY "studio"."forms"' in statement and 'ONLY "iam"."tenants"' in statement


def test_import_qualifies_sequence_and_data_queries(monkeypatch):
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchall.return_value = [("id",)]
    monkeypatch.setattr(sync.psycopg2.extensions, "quote_ident", lambda name, _: f'"{name}"')
    sync.reset_sequences(conn, ["workflow_instances"], {"workflow_instances": "workflow"},
                         {"workflow_instances": 55})
    columns, reset = cur.execute.call_args_list
    assert columns.args[1] == ("workflow", "workflow_instances")
    assert reset.args[1] == ("workflow", "workflow_instances", "id", 55, 55)
    assert 'from "workflow"."workflow_instances"' in reset.args[0].as_string(None)
