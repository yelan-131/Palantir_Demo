"""Plan audit log indexes on PostgreSQL with the configured database and schema mode.

Run python -m scripts.audit_indexes from backend/. Add --apply to build concurrently.
Use --drop to preview rollback and --drop --apply to remove only verified tool indexes.
Concurrent DDL commits each statement independently. Inspect any interrupted build
before retrying. Do not overlap this operation with migrations or manual index DDL.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass

_LAYOUTS = {
    "public": ("public", {"0060_form_tenant_keys"}),
    "domains": ("audit", {"0061_domain_schemas", "0062_config_documents"}),
}
_MARKER = "manufoundry.scripts.audit_indexes.v1"
_LOCK = "hashtextextended('manufoundry.scripts.audit_indexes', 0)"


class MaintenanceError(RuntimeError):
    """A diagnostic safe to print without a DSN, SQL parameters or audit contents."""


@dataclass(frozen=True)
class Index:
    name: str
    columns: tuple[str, ...]
    predicate: str
    # PostgreSQL B-tree indoption bits: DESC=1, NULLS FIRST=2. Defaults are ASC NULLS LAST.
    options: tuple[int, ...]

    def sql(self, schema, drop=False):
        if drop:
            return f'DROP INDEX CONCURRENTLY "{schema}"."{self.name}"'
        direction = {0: "", 1: " DESC NULLS LAST", 3: " DESC"}
        keys = ", ".join(f'"{name}"{direction[opt]}' for name, opt in zip(self.columns, self.options, strict=True))
        return (f'CREATE INDEX CONCURRENTLY "{self.name}" ON "{schema}"."audit_logs" '
                f'USING btree ({keys}) WHERE {self.predicate}')

    def matches(self, row, table_oid):
        return (row["table_oid"] == table_oid and row["usable"]
                and tuple(row["columns"]) == self.columns and tuple(row["options"]) == self.options
                and (row["predicate"] or "").strip("() ") == self.predicate)


INDEXES = (
    Index("ix_audit_logs_root_time_id", ("tenant_id", "timestamp", "id"),
          "parent_event_id IS NULL", (0, 1, 3)),
    Index("ix_audit_logs_detail_parent_id", ("tenant_id", "parent_event_id", "id"),
          "parent_event_id IS NOT NULL", (0, 0, 0)),
    Index("ix_audit_logs_resource_history_id", ("tenant_id", "resource_type", "resource_id", "id"),
          "resource_id IS NOT NULL", (0, 0, 0, 0)),
)

# All reads are catalog-only apart from the Alembic stamp. Require the expected
# ordinary table, key types and ID primary key, independent of the login's search_path.
_TABLE = """
    SELECT t.oid, pg_has_role(t.relowner, 'USAGE') AND has_schema_privilege(n.oid, 'CREATE') AS can_apply
    FROM pg_catalog.pg_class t JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = $1 AND t.relname = 'audit_logs' AND t.relkind = 'r'
      AND t.relpersistence = 'p' AND NOT t.relispartition
      AND NOT EXISTS (SELECT FROM pg_catalog.pg_inherits WHERE inhrelid = t.oid OR inhparent = t.oid)
      AND (SELECT count(*) FROM pg_catalog.pg_attribute a
           WHERE a.attrelid = t.oid AND NOT a.attisdropped AND (
               (a.attname IN ('id','tenant_id','resource_id','parent_event_id') AND a.atttypid = 'int4'::regtype)
               OR (a.attname = 'timestamp' AND a.atttypid = 'timestamp'::regtype)
               OR (a.attname = 'resource_type' AND a.atttypid = 'varchar'::regtype))) = 6
      AND EXISTS (SELECT FROM pg_catalog.pg_index i JOIN pg_catalog.pg_attribute a
                  ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
                  WHERE i.indrelid = t.oid AND i.indisprimary AND i.indisvalid
                    AND i.indnkeyatts = 1 AND a.attname = 'id')
"""

# Include any object occupying a target name, even on a different table. An
# invalid, non-default or constraint-backed index is never adopted or removed.
_CATALOG = """
    SELECT c.oid, c.relname AS name, i.indrelid AS table_oid,
           obj_description(c.oid, 'pg_class') AS marker,
           ARRAY(SELECT a.attname::text FROM unnest(i.indkey) WITH ORDINALITY AS k(num, pos)
                 JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.num
                 ORDER BY k.pos) AS columns,
           i.indoption::smallint[] AS options, pg_get_expr(i.indpred, i.indrelid, true) AS predicate,
           c.relkind = 'i' AND am.amname = 'btree' AND c.reloptions IS NULL
             AND i.indisvalid AND i.indisready AND i.indislive AND NOT i.indisunique
             AND NOT i.indisprimary AND NOT i.indisexclusion AND NOT i.indisreplident AND NOT i.indisclustered
             AND i.indexprs IS NULL AND i.indnatts = i.indnkeyatts
             AND NOT EXISTS (
                 SELECT FROM generate_series(0, i.indnkeyatts - 1) k(pos)
                 JOIN pg_catalog.pg_opclass op ON op.oid = i.indclass[k.pos]
                 JOIN pg_catalog.pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[k.pos]
                 WHERE NOT op.opcdefault OR op.opcnamespace <> 'pg_catalog'::regnamespace
                    OR i.indcollation[k.pos] <> a.attcollation)
             AND NOT EXISTS (SELECT FROM pg_catalog.pg_constraint WHERE conindid = c.oid)
             AND NOT EXISTS (SELECT FROM pg_catalog.pg_depend WHERE classid = 'pg_class'::regclass
                             AND objid = c.oid AND deptype = 'e') AS usable
    FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    LEFT JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
    LEFT JOIN pg_catalog.pg_am am ON am.oid = c.relam
    WHERE n.nspname = $1 AND (i.indrelid = $2 OR c.relname::text = ANY($3::text[]))
    ORDER BY c.relname
"""


async def _inspect(conn, mode):
    if mode not in _LAYOUTS:
        raise MaintenanceError("Unsupported database schema mode")
    schema, allowed = _LAYOUTS[mode]
    stamps = await conn.fetch("SELECT version_num FROM public.alembic_version")
    if len(stamps) != 1 or stamps[0]["version_num"] not in allowed:
        raise MaintenanceError("Expected public/0060 or domains/0061 or 0062. Check the schema mode and revision")
    table = await conn.fetchrow(_TABLE, schema)
    if not table:
        raise MaintenanceError(f"Missing or incompatible {schema}.audit_logs")
    rows = await conn.fetch(_CATALOG, schema, table["oid"], [spec.name for spec in INDEXES])
    states = {}
    for spec in INDEXES:
        row = next((r for r in rows if r["name"] == spec.name), None)
        if row is not None and not spec.matches(row, table["oid"]):
            raise MaintenanceError(f"Conflicting or invalid {schema}.{spec.name}. Inspect it before retrying")
        if row is None:
            # An equivalent DBA-managed index can already serve this query.
            row = next((r for r in rows if spec.matches(r, table["oid"])), None)
        if row is None:
            states[spec.name] = {"state": "missing"}
        else:
            ours = row["name"] == spec.name and row["marker"] == _MARKER
            states[spec.name] = dict(state="managed" if ours else "external", name=row["name"],
                                     oid=row["oid"], unmarked=row["marker"] is None)
    return dict(schema=schema, revision=stamps[0]["version_num"], table_oid=table["oid"],
                can_apply=table["can_apply"], indexes=states)


async def _run(conn, mode, apply, drop):
    before = await _inspect(conn, mode)
    schema = before["schema"]
    wanted = "managed" if drop else "missing"
    todo = [spec for spec in INDEXES if before["indexes"][spec.name]["state"] == wanted]
    report = dict(mode="apply" if apply else "dry-run", action="drop" if drop else "create",
                  **before, statements=[spec.sql(schema, drop) for spec in todo], completed=[])
    if not apply or not todo:
        return report
    if not before["can_apply"]:
        raise MaintenanceError("Run maintenance as the audit table owner with CREATE on the target schema")
    previous = before
    for spec in todo:
        try:
            if await _inspect(conn, mode) != previous:
                raise MaintenanceError("Catalog changed during maintenance")
            await conn.execute(spec.sql(schema, drop))
            after = await _inspect(conn, mode)
            if any(after[k] != before[k] for k in ("revision", "table_oid", "can_apply")):
                raise MaintenanceError("The schema, audit table or privileges changed")
            if any(state != previous["indexes"][name] for name, state in after["indexes"].items()
                   if name != spec.name):
                raise MaintenanceError("An unrelated maintenance target changed during DDL")
            state = after["indexes"][spec.name]
            if drop:
                if state["state"] == "managed" or state.get("name") == spec.name:
                    raise MaintenanceError("Index still present after drop")
            else:
                if state.get("name") != spec.name or not state["unmarked"]:
                    raise MaintenanceError("Unexpected index after creation")
                await conn.execute(f'COMMENT ON INDEX "{schema}"."{spec.name}" IS \'{_MARKER}\'')
                marked = await _inspect(conn, mode)
                state.update(state="managed", unmarked=False)
                if marked != after:
                    raise MaintenanceError("Index ownership verification failed")
            previous = after
            report["completed"].append(spec.name)
        except Exception:
            raise MaintenanceError(
                f"Stopped at {schema}.{spec.name} after {len(report['completed'])} committed indexes. "
                "Inspect concurrent builds, invalid or unmarked indexes and locks before retrying"
            ) from None
    report["indexes"] = previous["indexes"]
    return report


async def maintain(conn, *, schema_mode, apply=False, drop=False):
    """Use a dedicated asyncpg connection, never a transaction-pooled session."""
    if conn.is_in_transaction():
        raise MaintenanceError("Concurrent audit index maintenance requires a fresh connection")
    if not apply:
        async with conn.transaction(readonly=True, isolation="repeatable_read"):
            return await _run(conn, schema_mode, False, drop)
    if not await conn.fetchval(f"SELECT pg_try_advisory_lock({_LOCK})"):
        raise MaintenanceError("Another audit index maintenance session is active")
    try:
        return await _run(conn, schema_mode, True, drop)
    finally:
        await conn.fetchval(f"SELECT pg_advisory_unlock({_LOCK})")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", help="execute the plan with concurrent DDL")
    parser.add_argument("--drop", action="store_true", help="plan the removal of verified tool indexes")
    return parser.parse_args(argv)


async def main(args):
    from app.config import settings

    if settings.DATABASE_BACKEND.lower() not in {"postgresql", "auto"}:
        raise SystemExit("Audit index maintenance requires PostgreSQL")
    try:
        from app.core.postgres_client import open_writer

        conn = await open_writer(
            settings,
            server_settings={"search_path": "pg_catalog", "application_name": "mf_audit_indexes", "lock_timeout": "5s"},
        )
        try:
            result = await maintain(conn, schema_mode=settings.DATABASE_SCHEMA_MODE, **vars(args))
        finally:
            await conn.close()
    except MaintenanceError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit("Cannot complete audit maintenance. Check connection, schema and owner privileges") from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
