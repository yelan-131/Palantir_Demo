from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json, execute_values

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from fastapi import HTTPException

from app.core.database_domains import DOMAIN_TABLES_V1, TABLE_DOMAINS
from app.services.form_engine.naming import PHYSICAL_FORM_STORAGE_MODES, _validate_physical_table_name


SKIP_TABLES = {"alembic_version", "spatial_ref_sys"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Overwrite PostgreSQL demo data from a local SQLite database.")
    parser.add_argument("--sqlite", required=True, help="Path to source SQLite database.")
    parser.add_argument("--pg-host", default="postgres")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--pg-db", default="manufoundry")
    parser.add_argument("--pg-user", default="manufoundry")
    parser.add_argument("--pg-password", default="manufoundry123")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def qident(name: str) -> sql.Identifier:
    return sql.Identifier(name)


def sqlite_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
    ).fetchall()
    return {row[0] for row in rows} - SKIP_TABLES


def target_layout(rows) -> dict[str, str]:
    """Resolve the actual target independently of the source process's backend setting."""
    result = {}
    for schema, table in rows:
        if table in SKIP_TABLES:
            continue
        domain = TABLE_DOMAINS.get(table)
        if domain is None:
            if not re.fullmatch(r"(?:t[1-9][0-9]*_)?(?:business|analysis)_[a-z][a-z0-9_]*", table):
                continue  # Never select unmapped objects, including public backups.
            domain = "business"
        if schema not in {"public", domain} or table in result:
            raise ValueError(f"Ambiguous or misplaced PostgreSQL table: {schema}.{table}")
        result[table] = schema
    if "public" in result.values() and set(result.values()) != {"public"}:
        raise ValueError("Mixed public and domain tables. Finish the migration before importing.")
    return result


def postgres_tables(conn) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select n.nspname, t.relname
            from pg_catalog.pg_class t
            join pg_catalog.pg_namespace n on n.oid = t.relnamespace
            where n.nspname = any(%s) and t.relkind in ('r', 'p')
            """,
            (["public", *DOMAIN_TABLES_V1],),
        )
        return target_layout(cur.fetchall())


def sqlite_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f'pragma table_info("{table}")').fetchall()]


def postgres_columns(conn, table: str, schema: str) -> dict[str, dict[str, str | bool | None]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select column_name, data_type, is_nullable, column_default
            from information_schema.columns
            where table_schema = %s and table_name = %s
            order by ordinal_position
            """,
            (schema, table),
        )
        return {
            name: {
                "data_type": data_type,
                "nullable": is_nullable == "YES",
                "default": column_default,
            }
            for name, data_type, is_nullable, column_default in cur.fetchall()
        }


def postgres_fk_dependencies(conn, tables: dict[str, str]) -> dict[str, set[str]]:
    dependencies = {table: set() for table in tables}
    with conn.cursor() as cur:
        cur.execute(
            """
            select cn.nspname, c.relname, pn.nspname, p.relname
            from pg_catalog.pg_constraint fk
            join pg_catalog.pg_class c on c.oid = fk.conrelid
            join pg_catalog.pg_namespace cn on cn.oid = c.relnamespace
            join pg_catalog.pg_class p on p.oid = fk.confrelid
            join pg_catalog.pg_namespace pn on pn.oid = p.relnamespace
            where fk.contype = 'f' and fk.conrelid <> fk.confrelid
            """
        )
        for child_schema, child, parent_schema, parent in cur.fetchall():
            if tables.get(parent) != parent_schema:
                continue
            key = child if tables.get(child) == child_schema else f"{child_schema}.{child}"
            dependencies.setdefault(key, set()).add(parent)
    return dependencies


def truncate_plan(tables: set[str], dependencies: dict[str, set[str]]) -> set[str]:
    """Find referencing tables explicitly. Target-only dependents must be empty."""
    plan = set(tables)
    while extra := {child for child, parents in dependencies.items() if parents & plan} - plan:
        if any("." in child for child in extra):
            raise ValueError(f"Unmanaged dependency on imported tables: {sorted(extra)}")
        plan.update(extra)
    return plan


def insertion_order(tables: set[str], dependencies: dict[str, set[str]]) -> list[str]:
    remaining = set(tables)
    ordered: list[str] = []

    while remaining:
        ready = sorted(table for table in remaining if not (dependencies[table] & remaining))
        if not ready:
            # Cycles are uncommon in this demo schema. Keep the remaining order stable
            # and let the database surface any truly invalid relationship.
            ordered.extend(sorted(remaining))
            break
        ordered.extend(ready)
        remaining.difference_update(ready)
    return ordered


def convert_value(value: Any, data_type: str) -> Any:
    if value is None:
        return None
    if data_type == "boolean":
        return bool(value)
    if data_type in {"json", "jsonb"}:
        if isinstance(value, str):
            try:
                return Json(json.loads(value))
            except json.JSONDecodeError:
                return Json(value)
        return Json(value)
    return value


def source_value(row: sqlite3.Row, column: str, target_column: dict[str, str | bool | None], *, table: str) -> Any:
    if column == "tenant_id":
        value = row[column] if column in row.keys() else None
        if table in {"forms", "workflow_instances"}:
            return value
        return 1 if value is None else value
    return convert_value(row[column], str(target_column["data_type"]))


def valid_ids(sqlite_conn: sqlite3.Connection, table: str) -> set[Any]:
    if table not in sqlite_tables(sqlite_conn):
        return set()
    return {row[0] for row in sqlite_conn.execute(f'select "id" from "{table}"').fetchall()}


def filter_legacy_orphans(table: str, rows: list[sqlite3.Row], columns: list[str], parent_ids: dict[str, set[Any]]) -> list[sqlite3.Row]:
    # Workflow sources are optional and explicitly checked before truncation.
    if table in {"forms", "workflow_instances"} or "form_id" not in columns:
        return rows
    form_ids = parent_ids.get("forms", set())
    if not form_ids:
        return rows
    return [row for row in rows if row["form_id"] is None or row["form_id"] in form_ids]


def validate_form_owners(conn: sqlite3.Connection) -> None:
    """Do not let the legacy default tenant assign an owner to an unscoped form."""
    if not conn.execute("SELECT 1 FROM forms LIMIT 1").fetchone():
        return
    if "tenant_id" not in sqlite_columns(conn, "forms") or "tenants" not in sqlite_tables(conn):
        raise ValueError("Cannot verify tenant ownership of forms")
    if conn.execute("""
        SELECT 1 FROM forms f LEFT JOIN tenants t ON t.id=f.tenant_id
        WHERE t.id IS NULL OR t.id<=0 OR f.code IS NULL OR trim(f.code)='' LIMIT 1
    """).fetchone():
        raise ValueError("Resolve missing form tenants or codes before importing")
    if conn.execute("SELECT 1 FROM forms GROUP BY tenant_id,code HAVING count(*)>1 LIMIT 1").fetchone():
        raise ValueError("Duplicate form codes within a tenant")


def validate_workflow_sources(conn: sqlite3.Connection, target_columns: set[str]) -> None:
    """Refuse an unsafe copy rather than dropping workflow instances or their source keys."""
    columns = set(sqlite_columns(conn, "workflow_instances"))
    for column in ("form_id", "record_id"):
        if column in columns and column not in target_columns and conn.execute(
            f"SELECT 1 FROM workflow_instances WHERE {column} IS NOT NULL LIMIT 1"
        ).fetchone():
            raise ValueError(f"Target workflow_instances lacks {column}. Run migrations before importing.")

    if "record_id" in columns:
        missing_form = "AND form_id IS NULL" if "form_id" in columns else ""
        if conn.execute(
            f"SELECT 1 FROM workflow_instances WHERE record_id IS NOT NULL {missing_form} LIMIT 1"
        ).fetchone():
            raise ValueError("Workflow record_id requires form_id")
    if "form_id" not in columns or not conn.execute(
        "SELECT 1 FROM workflow_instances WHERE form_id IS NOT NULL LIMIT 1"
    ).fetchone():
        return  # Pre-0058, standalone or pending backfill. Keep every instance.

    if ("tenant_id" not in columns or "tenant_id" not in target_columns
            or "tenant_id" not in sqlite_columns(conn, "forms")):
        raise ValueError("Cannot verify tenant ownership of workflow sources")
    invalid = conn.execute("""
        SELECT w.id FROM workflow_instances w
        WHERE w.form_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM forms f WHERE f.id = w.form_id AND f.tenant_id = w.tenant_id
        ) LIMIT 1
    """).fetchone()
    if invalid:
        raise ValueError(f"Workflow instance {invalid[0]} references a missing or foreign form")


def validate_physical_tables(conn, source: set[str], targets: dict[str, str]) -> None:
    """Never overwrite a runtime table by prefix alone, or detach a target-only registration."""
    runtime = source - TABLE_DOMAINS.keys()
    if "forms" not in source and not runtime:
        return
    if runtime != targets.keys() - TABLE_DOMAINS.keys():
        raise ValueError("Source and target physical table sets differ. Provision matching tables first.")
    if "forms" not in source:
        raise ValueError("Missing form registry for physical tables")
    if not {"storage_mode", "table_name"}.issubset(sqlite_columns(conn, "forms")):
        if runtime:
            raise ValueError("Cannot verify physical table ownership without form storage metadata")
        return
    owners = {}
    for tenant, mode, name in conn.execute("SELECT tenant_id, storage_mode, table_name FROM forms"):
        if mode == "dynamic" and not name:
            continue
        if mode not in PHYSICAL_FORM_STORAGE_MODES or not name or name not in runtime:
            raise ValueError("Missing physical table or conflicting form storage metadata")
        try:
            _validate_physical_table_name(tenant, name)
        except (HTTPException, ValueError, TypeError):
            raise ValueError("Invalid physical form table or tenant namespace") from None
        tenants = owners.setdefault(name, set())
        if tenant in tenants:
            raise ValueError("Duplicate physical table registration within a tenant")
        tenants.add(tenant)
    if owners.keys() != runtime:
        raise ValueError("Unregistered physical tables in SQLite")
    for name, tenants in owners.items():
        # An unprefixed legacy table can be shared by multiple registered tenants.
        if not {"id", "tenant_id"}.issubset(sqlite_columns(conn, name)) or any(
            row[0] not in tenants for row in conn.execute(f'SELECT DISTINCT tenant_id FROM "{name}"')
        ):
            raise ValueError(f"Unowned or foreign rows in physical table: {name}")


def prepare_truncate(cur, source, targets, plan, *, dry_run):
    qualified = sql.SQL(", ").join(
        sql.SQL("ONLY {}").format(sql.Identifier(targets[table], table)) for table in sorted(plan)
    )
    if not dry_run:
        # Prevent inserts between the emptiness check and TRUNCATE.
        cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE NOWAIT").format(qualified))
    for table in sorted(plan - source):
        cur.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(targets[table], table)))
        if cur.fetchone():
            raise ValueError(f"Refusing to truncate nonempty target-only table: {targets[table]}.{table}")
    if not dry_run:
        cur.execute(sql.SQL("TRUNCATE TABLE {} RESTART IDENTITY RESTRICT").format(qualified))


def sqlite_sequences(conn) -> dict[str, int]:
    # A materialized table may have reserved IDs for soft-deleted records.
    # Reusing those IDs could redirect historical workflow references.
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        return {}
    return dict(conn.execute("SELECT name, seq FROM sqlite_sequence"))


def reset_sequences(pg_conn, tables: list[str], targets: dict[str, str], source_sequences: dict[str, int]) -> None:
    with pg_conn.cursor() as cur:
        for table in tables:
            cur.execute(
                """
                select column_name
                from information_schema.columns
                where table_schema = %s
                  and table_name = %s
                  and (column_default like 'nextval%%' or is_identity = 'YES')
                """,
                (targets[table], table),
            )
            for (column,) in cur.fetchall():
                reserved = source_sequences.get(table, 0) if column == "id" else 0
                cur.execute(
                    sql.SQL(
                        """
                        select setval(
                          pg_get_serial_sequence(format('%%I.%%I', %s, %s), %s),
                          greatest(max({column}), %s, 1),
                          max({column}) is not null or %s > 0
                        ) from {table}
                        """
                    ).format(column=qident(column), table=sql.Identifier(targets[table], table)),
                    (targets[table], table, column, reserved, reserved),
                )


def main() -> None:
    args = parse_args()
    sqlite_path = Path(args.sqlite)
    if not sqlite_path.exists():
        raise SystemExit(f"SQLite database not found: {sqlite_path}")

    sqlite_conn = sqlite3.connect(sqlite_path.resolve().as_uri() + "?mode=ro", uri=True)
    sqlite_conn.row_factory = sqlite3.Row
    pg_conn = psycopg2.connect(
        host=args.pg_host,
        port=args.pg_port,
        dbname=args.pg_db,
        user=args.pg_user,
        password=args.pg_password,
    )

    try:
        # Keep the source snapshot stable between preflight and row copying.
        sqlite_conn.execute("BEGIN")
        if args.dry_run:
            pg_conn.set_session(readonly=True)
        source_tables = sqlite_tables(sqlite_conn)
        targets = postgres_tables(pg_conn)
        missing = source_tables - targets.keys()
        if not source_tables or missing:
            raise ValueError(f"Empty source or missing/unmanaged PostgreSQL tables: {sorted(missing)}")
        metadata = {table: postgres_columns(pg_conn, table, targets[table]) for table in sorted(source_tables)}
        if "forms" in source_tables:
            if "tenant_id" not in metadata["forms"]:
                raise ValueError("Target lacks tenant-scoped forms. Run migrations before importing.")
            validate_form_owners(sqlite_conn)
        validate_physical_tables(sqlite_conn, source_tables, targets)
        if "workflow_instances" in source_tables:
            validate_workflow_sources(sqlite_conn, set(metadata["workflow_instances"]))
        source_columns = {table: sqlite_columns(sqlite_conn, table) for table in source_tables}
        for table, columns in source_columns.items():
            missing_columns = set(columns) - metadata[table].keys()
            if table == "workflow_instances":
                # validate_workflow_sources already checked that any omitted keys are NULL.
                missing_columns -= {"form_id", "record_id"}
            if missing_columns or not (set(columns) & metadata[table].keys()):
                raise ValueError(f"Target lacks source columns for {table}: {sorted(missing_columns)}")
        parent_ids = {"forms": valid_ids(sqlite_conn, "forms")}
        dependencies = postgres_fk_dependencies(pg_conn, targets)
        ordered_tables = insertion_order(source_tables, dependencies)
        plan = truncate_plan(source_tables, dependencies)
        print("truncate_tables=" + ",".join(f"{targets[t]}.{t}" for t in sorted(plan)))

        with pg_conn.cursor() as cur:
            prepare_truncate(cur, source_tables, targets, plan, dry_run=args.dry_run)

            copied_counts: dict[str, int] = {}
            for table in ordered_tables:
                src_columns = source_columns[table]
                target_columns = metadata[table]
                columns = [col for col in src_columns if col in target_columns]
                if targets[table] == "public" and "tenant_id" in target_columns and "tenant_id" not in columns:
                    columns.append("tenant_id")
                rows = sqlite_conn.execute(f'SELECT * FROM "{table}"').fetchall()
                if len(filter_legacy_orphans(table, rows, src_columns, parent_ids)) != len(rows):
                    raise ValueError(f"Resolve orphan form references in {table} before importing")
                copied_counts[table] = len(rows)
                if args.dry_run or not rows:
                    continue

                values = [
                    tuple(
                        source_value(row, col, target_columns[col], table=table)
                        if targets[table] == "public" else convert_value(row[col], target_columns[col]["data_type"])
                        for col in columns
                    )
                    for row in rows
                ]
                insert_sql = sql.SQL("insert into {table} ({columns}) values %s").format(
                    table=sql.Identifier(targets[table], table),
                    columns=sql.SQL(", ").join(qident(col) for col in columns),
                )
                execute_values(cur, insert_sql, values, page_size=1000)

            if not args.dry_run:
                reset_sequences(pg_conn, ordered_tables, targets, sqlite_sequences(sqlite_conn))
                pg_conn.commit()

        for table, count in copied_counts.items():
            print(f"{table}\t{count}")
    except Exception:
        pg_conn.rollback()
        raise
    finally:
        pg_conn.close()
        sqlite_conn.close()


if __name__ == "__main__":
    main()
