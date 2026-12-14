"""Read-only monthly inventory of workflow, form and component page versions.

From backend/ run python -m scripts.history_profile --tenant-id 3.
Only version rows explicitly owned by this tenant count. Month uses publication
time, falling back to creation (creation only for pages). Body bytes measure the
database text representation of workflow config + form_config, form snapshot or
page definition. NULL contributes zero. No JSON parsing, shadow columns, impact
reports, indexes, compression or physical storage overhead are included.

Current means a same-tenant parent's workflow version, highest active/published
form version, or published page pointer. Instance references use exact nonzero
workflow versions, all states, within the tenant. Flags overlap; flagged_versions
and flagged_bytes count their union, also including undated rows. An unflagged
row is NOT cleared for deletion. Record schema versions, references embedded in
documents, external consumers and retention obligations are outside this query.
"""
from __future__ import annotations

import argparse
import asyncio
import json

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from scripts.history_snapshot import snapshot, source_engine, table_sql, valid_id
from scripts.config_history import SOURCES


FLAGS = ("current_versions", "referenced_versions", "missing_parent", "foreign_parent",
         "unowned_parent", "duplicate_version", "invalid_version")
MEASURES = ("versions", "body_bytes", *FLAGS, "flagged_versions", "flagged_bytes")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", required=True, action="append")
    args = parser.parse_args(argv)
    raw = args.tenant_id[0]
    if (len(args.tenant_id) != 1 or not raw.isascii() or not raw.isdecimal()
            or len(raw) > 10 or not valid_id(int(raw))):
        parser.error("Specify exactly one positive 32-bit tenant ID")
    args.tenant_id = int(raw)
    return args


def _monthly_query(kind, layout):
    parent, table, fk = SOURCES[kind]
    sqlite = layout == "sqlite"
    stamp = "v.created_at" if kind == "page" else "coalesce(v.published_at, v.created_at)"
    month = f"strftime('%Y-%m', {stamp})" if sqlite else f"to_char({stamp}, 'YYYY-MM')"
    invalid = "v.version IS NULL OR v.version <= 0"
    if sqlite:
        invalid += " OR typeof(v.version) <> 'integer'"

    def size(column):
        if sqlite:
            return f"coalesce(length(CAST(v.{column} AS BLOB)), 0)"
        return f"CAST(coalesce(octet_length(CAST(v.{column} AS TEXT)), 0) AS bigint)"

    reference_join, referenced = "", "0"
    if kind == "workflow":
        body = f"{size('config')} + {size('form_config')}"
        current = "v.version = p.version"
        # Deduplicate instance pins before joining so neither counts nor bytes fan out.
        reference_join = f"""
            LEFT JOIN (
                SELECT DISTINCT workflow_id, workflow_version
                FROM {table_sql("workflow_instances", layout)}
                WHERE tenant_id = :tenant AND workflow_version <> 0
            ) r ON r.workflow_id = v.workflow_id AND r.workflow_version = v.version
        """
        referenced = "CASE WHEN r.workflow_id IS NOT NULL THEN 1 ELSE 0 END"
    elif kind == "form":
        body = size("snapshot")
        eligible = "v.status IN ('published', 'active')"
        current = f"""{eligible} AND v.version =
            max(CASE WHEN {eligible} THEN v.version END) OVER (PARTITION BY v.form_id)"""
    else:
        body = size("definition")
        current = "p.published_version > 0 AND v.version = p.published_version"

    # Parent IDs are global primary keys. Only ownership tests may inspect an
    # out-of-scope parent. No parent details, body text or user IDs leave SQL.
    sums = ", ".join(f"sum({name}) AS {name}" for name in FLAGS)
    flagged = " OR ".join(f"{name} = 1" for name in FLAGS)
    return text(f"""
        WITH tagged AS (
            SELECT coalesce({month}, 'unknown') AS month, {body} AS body_bytes,
                CASE WHEN p.tenant_id = :tenant AND {current} THEN 1 ELSE 0 END AS current_versions,
                {referenced} AS referenced_versions,
                CASE WHEN p.id IS NULL THEN 1 ELSE 0 END AS missing_parent,
                CASE WHEN p.tenant_id <> :tenant THEN 1 ELSE 0 END AS foreign_parent,
                CASE WHEN p.id IS NOT NULL AND p.tenant_id IS NULL THEN 1 ELSE 0 END AS unowned_parent,
                CASE WHEN count(*) OVER (PARTITION BY v.{fk}, v.version) > 1
                    THEN 1 ELSE 0 END AS duplicate_version,
                CASE WHEN {invalid} THEN 1 ELSE 0 END AS invalid_version
            FROM {table_sql(table, layout)} v
            LEFT JOIN {table_sql(parent, layout)} p ON p.id = v.{fk}
            {reference_join}
            WHERE v.tenant_id = :tenant
        ), reviewed AS (
            SELECT *, CASE WHEN month = 'unknown' OR {flagged} THEN 1 ELSE 0 END AS flagged
            FROM tagged
        )
        SELECT month, count(*) AS versions, sum(body_bytes) AS body_bytes, {sums},
            sum(flagged) AS flagged_versions, sum(flagged * body_bytes) AS flagged_bytes
        FROM reviewed GROUP BY month ORDER BY month
    """)


def _instance_query(layout):
    # One count per instance, even when several history rows share a version key.
    return text(f"""
        SELECT count(*) AS total,
            count(CASE WHEN i.workflow_version IS NULL OR i.workflow_version = 0 THEN 1 END) AS unpinned,
            count(v.workflow_id) AS with_snapshot,
            count(CASE WHEN i.workflow_version <> 0 AND v.workflow_id IS NULL THEN 1 END) AS missing_snapshot
        FROM {table_sql("workflow_instances", layout)} i
        LEFT JOIN (
            SELECT DISTINCT workflow_id, version FROM {table_sql("workflow_def_versions", layout)}
            WHERE tenant_id = :tenant AND version <> 0
        ) v ON v.workflow_id = i.workflow_id AND v.version = i.workflow_version
        WHERE i.tenant_id = :tenant
    """)


async def profile(conn: AsyncConnection, *, tenant_id: int) -> dict:
    """Use one consistent read snapshot on an idle connection, then roll it back."""
    async with snapshot(conn, tenant_id) as layout:
        return await profile_in_snapshot(conn, tenant_id, layout)


async def profile_in_snapshot(conn: AsyncConnection, tenant_id: int, layout: str) -> dict:
    """Read within a tenant snapshot shared with another inventory query."""
    params = {"tenant": tenant_id}
    by_month, totals = [], {}
    for kind in SOURCES:
        totals[kind] = dict.fromkeys(MEASURES, 0)
        rows = await conn.execute(_monthly_query(kind, layout), params)
        for row in rows.mappings():
            values = {key: int(row[key]) for key in MEASURES}
            by_month.append(dict(kind=kind, month=row["month"], **values))
            for key, value in values.items():
                totals[kind][key] += value
    instances = (await conn.execute(_instance_query(layout), params)).mappings().one()
    return dict(mode="read-only", tenant_id=tenant_id, layout=layout,
                totals=totals, by_month=by_month, workflow_instances=dict(instances))


async def main(args):
    try:
        engine = source_engine()
        try:
            async with engine.connect() as conn:
                result = await profile(conn, tenant_id=args.tenant_id)
        finally:
            await engine.dispose()
        print(json.dumps(result, sort_keys=True))
    except Exception:
        # Never pass driver diagnostics, paths, credentials or row contents to the CLI.
        raise SystemExit("History profile unavailable. Check tenant, schema and read access.") from None


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
