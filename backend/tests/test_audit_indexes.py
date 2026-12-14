"""Offline catalog tests and optional concurrent DDL on an explicitly disposable baseline."""
import os
import re
import unittest
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from scripts import audit_indexes as tool


def entry(spec, oid=100, **overrides):
    return {**dict(name=spec.name, oid=oid, table_oid=99, usable=True, columns=list(spec.columns),
                   options=list(spec.options), predicate=f"({spec.predicate})", marker=None), **overrides}


class Catalog:
    def __init__(self):
        self.stamps = ["0062_config_documents"]
        self.table = {"oid": 99, "can_apply": True}
        self.schema = "audit"
        self.objects = {}
        self.ddl = []
        self.locks = []
        self.busy = self.in_tx = self.previewed = False
        self.fail_on = None

    def is_in_transaction(self):
        return self.in_tx

    @asynccontextmanager
    async def transaction(self, *, readonly, isolation):
        assert readonly and isolation == "repeatable_read"
        self.previewed = self.in_tx = True
        try:
            yield
        finally:
            self.in_tx = False

    async def fetchval(self, sql):
        assert not self.in_tx and "advisory_" in sql
        self.locks.append("unlock" if "unlock" in sql else "lock")
        return not self.busy

    async def fetchrow(self, sql, schema):
        assert sql == tool._TABLE and schema == self.schema
        return self.table

    async def fetch(self, sql, *params):
        if "public.alembic_version" in sql:
            return [{"version_num": value} for value in self.stamps]
        assert sql == tool._CATALOG and params[:2] == (self.schema, self.table["oid"])
        return list(self.objects.values())

    async def execute(self, sql):
        assert not self.in_tx and self.locks[-1] == "lock"
        self.ddl.append(sql)
        spec = next(spec for spec in tool.INDEXES if f'"{spec.name}"' in sql)
        if spec.name == self.fail_on:
            raise RuntimeError("sensitive driver message")
        if sql.startswith("CREATE"):
            assert sql == spec.sql(self.schema) and spec.name not in self.objects
            self.objects[spec.name] = entry(spec, oid=1000 + len(self.ddl))
        elif sql.startswith("COMMENT"):
            assert f'ON INDEX "{self.schema}"."{spec.name}"' in sql
            self.objects[spec.name]["marker"] = tool._MARKER
        else:
            assert sql == spec.sql(self.schema, True) and self.objects[spec.name]["marker"] == tool._MARKER
            del self.objects[spec.name]

    async def run(self, **options):
        return await tool.maintain(self, schema_mode="public" if self.schema == "public" else "domains", **options)


class OfflineTests(unittest.IsolatedAsyncioTestCase):
    async def test_cli_and_preview_are_read_only_and_schema_pinned(self):
        self.assertEqual(vars(tool.parse_args([])), {"apply": False, "drop": False})
        self.assertEqual(vars(tool.parse_args(["--drop"])), {"apply": False, "drop": True})
        self.assertTrue(tool.parse_args(["--apply", "--drop"]).apply)
        for stamp, schema in [("0060_form_tenant_keys", "public"), ("0061_domain_schemas", "audit"),
                              ("0062_config_documents", "audit")]:
            db = Catalog()
            db.stamps, db.schema = [stamp], schema
            db.table["can_apply"] = False
            result = await db.run()
            self.assertTrue(db.previewed and not db.ddl and not db.locks)
            root, detail, resource = result["statements"]
            for command in result["statements"]:
                self.assertTrue(command.startswith("CREATE INDEX CONCURRENTLY "))
                self.assertIn(f'ON "{schema}"."audit_logs"', command)
            self.assertIn('"timestamp" DESC NULLS LAST, "id" DESC) WHERE parent_event_id IS NULL', root)
            self.assertIn('"parent_event_id", "id") WHERE parent_event_id IS NOT NULL', detail)
            self.assertIn('"resource_type", "resource_id", "id") WHERE resource_id IS NOT NULL', resource)
            self.assertFalse(result["can_apply"])

    async def test_idempotent_create_and_rollback_preserve_old_indexes(self):
        db = Catalog()
        root, detail, resource = tool.INDEXES
        old = {
            "ix_audit_logs_tenant_timestamp": entry(root, name="ix_audit_logs_tenant_timestamp",
                                                  columns=["tenant_id", "timestamp"], options=[0, 0], predicate=None),
            "ix_audit_logs_tenant_parent": entry(detail, name="ix_audit_logs_tenant_parent",
                                               columns=["tenant_id", "parent_event_id"], options=[0, 0], predicate=None),
            "ix_dba_history": entry(resource, name="ix_dba_history"),
        }
        db.objects.update(old)
        report = await db.run(apply=True)
        self.assertEqual(report["completed"], [root.name, detail.name])
        self.assertEqual(report["indexes"][resource.name]["state"], "external")
        self.assertFalse((await db.run(apply=True))["statements"])
        planned = await db.run(drop=True)
        self.assertEqual(planned["statements"], [root.sql("audit", True), detail.sql("audit", True)])
        self.assertEqual(len(db.ddl), 4)
        self.assertEqual((await db.run(drop=True, apply=True))["completed"], [root.name, detail.name])
        self.assertFalse((await db.run(drop=True, apply=True))["completed"])
        self.assertEqual(db.objects, old)
        self.assertEqual(db.locks, ["lock", "unlock"] * 4)

    async def test_never_claim_or_drop_an_equivalent_unmarked_index(self):
        db = Catalog()
        for spec in tool.INDEXES:
            db.objects[spec.name] = entry(spec)
        await db.run(apply=True)
        await db.run(apply=True, drop=True)
        self.assertFalse(db.ddl)

    async def test_name_collisions_fail_before_any_ddl_even_on_drop(self):
        for problem in (dict(usable=False), dict(table_oid=None), dict(table_oid=55),
                        dict(columns=["tenant_id"]), dict(options=[0, 0, 0, 3]), dict(predicate=None)):
            db = Catalog()
            first, _, last = tool.INDEXES
            db.objects[first.name] = entry(first, marker=tool._MARKER)
            db.objects[last.name] = entry(last, marker=tool._MARKER, **problem)
            for drop in (False, True):
                with self.subTest(problem=problem, drop=drop), self.assertRaises(tool.MaintenanceError):
                    await db.run(apply=True, drop=drop)
            self.assertEqual(db.locks, ["lock", "unlock"] * 2)
            self.assertFalse(db.ddl)

    async def test_refuses_wrong_schema_revision_table_connection_and_privileges(self):
        for key, value in (("stamps", ["0060_form_tenant_keys"]), ("stamps", []),
                           ("stamps", ["0061_domain_schemas", "0062_config_documents"]),
                           ("stamps", ["future"]), ("table", None), ("in_tx", True), ("busy", True),
                           ("table", {"oid": 99, "can_apply": False})):
            db = Catalog()
            setattr(db, key, value)
            with self.subTest(key=key, value=value), self.assertRaises(tool.MaintenanceError):
                await db.run(apply=True)
            self.assertFalse(db.ddl)
        with self.assertRaises(tool.MaintenanceError):
            await tool.maintain(Catalog(), schema_mode="unknown")

    async def test_interrupted_build_reports_progress_and_retries_only_pending(self):
        db = Catalog()
        first, second, last = tool.INDEXES
        db.fail_on = second.name
        with self.assertRaisesRegex(tool.MaintenanceError, "after 1 committed") as exc:
            await db.run(apply=True)
        self.assertNotIn("sensitive", str(exc.exception))
        self.assertEqual(set(db.objects), {first.name})
        self.assertEqual(db.locks, ["lock", "unlock"])
        db.fail_on = None
        self.assertEqual((await db.run(apply=True))["completed"], [second.name, last.name])


class PostgreSQLTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.environ.get("AUDIT_INDEX_TEST_DATABASE_URL"), "Requires a disposable baseline_verify_*")
    async def test_concurrent_create_and_drop(self):
        import asyncpg

        parsed = urlsplit(os.environ["AUDIT_INDEX_TEST_DATABASE_URL"])
        self.assertIn(parsed.scheme, {"postgresql", "postgresql+asyncpg", "postgresql+psycopg2"})
        self.assertRegex(parsed.path, r"^/baseline_verify_[a-zA-Z0-9_]+$")
        dsn = parsed._replace(scheme="postgresql").geturl()
        conn = await asyncpg.connect(dsn, server_settings={"search_path": "pg_catalog", "lock_timeout": "5s"})
        try:
            name = await conn.fetchval("SELECT current_database()")
            self.assertTrue(re.fullmatch(r"baseline_verify_[a-zA-Z0-9_]+", name) and "/" + name == parsed.path)
            stamp = await conn.fetchval("SELECT version_num FROM public.alembic_version")
            mode = "public" if stamp == "0060_form_tenant_keys" else "domains"
            preview = await tool.maintain(conn, schema_mode=mode)
            self.assertEqual(len(preview["statements"]), 3, "Use a clean baseline without the candidate indexes")
            self.assertTrue(preview["can_apply"])
            catalog = "SELECT indexrelid FROM pg_catalog.pg_index WHERE indrelid=$1 ORDER BY indexrelid"
            original = await conn.fetch(catalog, preview["table_oid"])
            try:
                built = await tool.maintain(conn, schema_mode=mode, apply=True)
                self.assertEqual(len(built["completed"]), 3)
                self.assertTrue(all(item["state"] == "managed" for item in built["indexes"].values()))
                self.assertFalse((await tool.maintain(conn, schema_mode=mode, apply=True))["statements"])
                self.assertEqual(len((await tool.maintain(conn, schema_mode=mode, drop=True))["statements"]), 3)
            finally:
                await tool.maintain(conn, schema_mode=mode, drop=True, apply=True)
            self.assertEqual(await conn.fetch(catalog, preview["table_oid"]), original)
        finally:
            await conn.close()
