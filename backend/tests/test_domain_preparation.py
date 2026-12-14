"""Cutover checks against synthetic registry and catalog rows, without a database."""
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace as Row

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.services.form_engine import physical
from scripts.prepare_domain_forms import prepare_domain_forms

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def domains(monkeypatch):
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "postgresql")
    monkeypatch.setattr(settings, "DATABASE_SCHEMA_MODE", "domains")
    monkeypatch.setattr(settings, "FORM_DDL_ENABLED", True)
    monkeypatch.setattr(physical, "DB_TYPE", "postgresql")


def _index(table, name, keys, *, primary=False, unique=False):
    return Row(table_name=table, index_name=name, key_columns=keys,
               is_primary=primary, is_unique=unique, usable=True)


class Catalog:
    def __init__(self, count=1):
        self.forms, self.tables, self.indexes, self.sql = [], [], [], []
        self.revisions = ["0061_domain_schemas"]
        self.oid, self.foreign, self.duplicates = 101, False, False
        self.outcome = None
        for i in range(count):
            name = f"business_parts_{i}"
            self.forms.append(Row(id=i + 1, tenant_id=3, table_name=name, storage_mode="physical_table", fields=[
                {"field_name": "partNo", "field_type": "code"},
                {"field_name": "manual", "ui_config": {"encodingRule": {"enabled": False}}},
                {"field_name": "old", "field_type": "code", "archived": True},
            ]))
            self.tables.append(Row(table_name=name, table_oid=101 + i,
                                   columns=physical._SYSTEM_COLUMNS | {"part_no", "manual"}))
            self.indexes.extend([
                _index(name, name + "_pkey", ["id"], primary=True, unique=True),
                _index(name, f"ix_{name}_tenant_deleted_id", ["tenant_id", "deleted_at", "id"]),
                _index(name, f"uq_{name}_part_no_code", ["tenant_id", "part_no"], unique=True),
            ])

    @asynccontextmanager
    async def begin(self):
        try:
            yield self
        except Exception:
            self.outcome = "rollback"
            raise
        else:
            self.outcome = "commit"

    def get_bind(self):
        return Row(dialect=Row(name="postgresql"))

    def begin_nested(self):
        return nullcontext()

    async def scalar(self, statement, params=None):
        sql = str(statement)
        self.sql.append(sql)
        if "public.alembic_version" in sql:
            return self.revisions
        if "to_regclass" in sql:
            assert params["name"] == '"business"."business_parts_0"'
            return self.oid
        assert "tenant_id IS DISTINCT FROM" in sql and params == {"tenant": 3}
        return self.foreign

    async def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        self.sql.append(sql)
        if "LEFT JOIN LATERAL" in sql:
            assert 'FROM "studio"."forms" f' in sql and "status IN ('published', 'active')" in sql
            return Row(all=lambda: self.forms)
        if "AS table_oid" in sql or "AS key_columns" in sql:
            assert params == {"schema": "business", "names": list(dict.fromkeys(form.table_name for form in self.forms))}
            return self.tables if "AS table_oid" in sql else self.indexes
        if "information_schema.columns" in sql:
            return Row(all=lambda: [(key,) for key in self.tables[0].columns])
        if "pg_indexes" in sql:
            return Row(scalars=lambda: [idx.index_name for idx in self.indexes])
        if sql.startswith('ALTER TABLE "business"."business_parts_0" ADD COLUMN part_no'):
            self.tables[0].columns.add("part_no")
        elif sql.startswith("CREATE UNIQUE INDEX IF NOT EXISTS uq_business_parts_0_part_no_code"):
            if self.duplicates:
                raise IntegrityError(sql, {}, Exception("duplicate code"))
            self.indexes.append(_index("business_parts_0", "uq_business_parts_0_part_no_code",
                                       ["tenant_id", "part_no"], unique=True))
        else:
            assert sql.startswith(("SET ", "LOCK TABLE", "SELECT pg_advisory_xact_lock")), sql


async def test_runtime_check_batches_all_tables_without_ddl(monkeypatch):
    monkeypatch.setattr(settings, "FORM_DDL_ENABLED", False)
    db = Catalog(50)
    await physical.verify_domain_forms(db)
    assert len(db.sql) == 3 and all(sql.startswith("SELECT") for sql in db.sql)


async def test_wrong_revision_fails_before_maintenance_locks():
    db = Catalog()
    db.revisions = ["0060_form_tenant_keys"]
    with pytest.raises(RuntimeError, match="Expected Alembic revision"):
        await prepare_domain_forms(db, apply=True)
    assert not any(sql.startswith("LOCK") for sql in db.sql)


async def test_read_only_preview_reports_exact_plan_and_cannot_apply_without_privilege(monkeypatch):
    db = Catalog()
    db.tables[0].columns.remove("part_no")
    db.indexes.pop()
    monkeypatch.setattr(settings, "FORM_DDL_ENABLED", False)
    report = await prepare_domain_forms(db)
    assert report["mode"] == "dry-run" and not report["ready"]
    assert report["changes"] == [{"form_id": 1, "tenant_id": 3, "table": "business_parts_0",
                                  "columns": ["part_no"], "indexes": ["uq_business_parts_0_part_no_code"]}]
    assert "READ ONLY" in db.sql[0] and all(sql.startswith("SELECT") for sql in db.sql[1:])
    with pytest.raises(HTTPException):
        await prepare_domain_forms(db, apply=True)


@pytest.mark.parametrize("problem", ["missing", "unexpected", "duplicate", "namespace", "field_collision",
                                     "wrong_keys", "not_unique", "invalid", "shared"])
async def test_unrecognized_or_ambiguous_layout_never_changed(problem):
    db = Catalog()
    if problem == "missing":
        db.tables.clear()
    elif problem == "unexpected":
        db.tables[0].columns.remove("tenant_id")
    elif problem == "duplicate":
        db.forms.append(db.forms[0])
    elif problem == "namespace":
        db.forms[0].table_name = "t4_business_parts"
    elif problem == "field_collision":
        db.forms[0].fields.append({"field_name": "part_no"})
    elif problem == "wrong_keys":
        db.indexes[-1].key_columns.reverse()
    elif problem == "not_unique":
        db.indexes[-1].is_unique = False
    elif problem == "invalid":
        db.indexes[-1].usable = False
    elif problem == "shared":
        db.forms.append(Row(**{**vars(db.forms[0]), "id": 2, "tenant_id": 4}))
        db.indexes.pop()
    with pytest.raises(RuntimeError):
        await prepare_domain_forms(db, apply=True)
    assert db.outcome == "rollback"
    assert not any(sql.startswith(("ALTER", "CREATE")) for sql in db.sql)


async def test_apply_only_adds_missing_layout_and_is_idempotent():
    db = Catalog()
    db.tables[0].columns.remove("part_no")
    db.indexes.pop()
    report = await prepare_domain_forms(db, apply=True)
    assert report["ready"] and report["prepared"] == 1 and db.outcome == "commit"
    assert sum("AS table_oid" in sql for sql in db.sql) == 2
    assert (await prepare_domain_forms(db, apply=True))["prepared"] == 0
    assert sum(sql.startswith(("ALTER", "CREATE")) for sql in db.sql) == 2


@pytest.mark.parametrize(("key", "value", "error"), [
    ("oid", 102, "Changed or restricted"), ("foreign", True, "Unregistered tenant"),
    ("duplicates", True, "not ready"),
])
async def test_locked_target_and_post_ddl_checks_abort_whole_transaction(key, value, error):
    db = Catalog()
    db.indexes.pop()
    setattr(db, key, value)
    with pytest.raises(RuntimeError, match=error):
        await prepare_domain_forms(db, apply=True)
    assert db.outcome == "rollback"
    assert any(sql.startswith("CREATE UNIQUE") for sql in db.sql) == (key == "duplicates")


async def test_disappeared_table_must_not_be_recreated():
    db = Catalog()
    db.tables[0].columns.clear()
    with pytest.raises(RuntimeError, match="Missing or inaccessible"):
        await physical._ensure_physical_form_table(db, db.forms[0], allow_create=False)
    assert not any(sql.startswith("CREATE") for sql in db.sql)
