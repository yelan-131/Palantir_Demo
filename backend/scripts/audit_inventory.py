"""Read-only month counts for audit retention. A batch belongs to its root."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from scripts.history_snapshot import snapshot, table_sql


def _root_month(layout):
    if layout != "sqlite":
        # Exclude infinities and years outside the archive reader's datetime range.
        return """CASE WHEN "timestamp" >= TIMESTAMP '0001-01-01'
                       AND "timestamp" < TIMESTAMP '10000-01-01'
                  THEN to_char("timestamp", 'YYYY-MM') END"""
    # Validate the calendar date independently of the clock. SQLite rounds
    # fractional seconds near midnight and can shift a valid event a month.
    return """CASE WHEN typeof("timestamp") = 'text'
         AND substr("timestamp", 1, 4) <> '0000'
         AND date(substr("timestamp", 1, 10), '+0 days') = substr("timestamp", 1, 10)
         AND (length("timestamp") = 10 OR (
             substr("timestamp", 11, 1) IN (' ', 'T')
             AND substr("timestamp", 12, 2) < '24'
             AND substr("timestamp", 12, 8) = substr(time(substr("timestamp", 12, 8)),
                                                       1, CASE length("timestamp") WHEN 16 THEN 5 ELSE 8 END)
             AND (length("timestamp") IN (16, 19) OR (
                 length("timestamp") > 20 AND substr("timestamp", 20, 1) = '.'
                 AND substr("timestamp", 21) NOT GLOB '*[^0-9]*'
             ))
         ))
         THEN substr("timestamp", 1, 7) END"""


def _body_bytes(layout):
    # Measure both columns in SQL. Never transfer audit contents to the caller.
    if layout == "sqlite":
        return """coalesce(length(CAST(old_values AS BLOB)), 0)
                    + coalesce(length(CAST(new_values AS BLOB)), 0)"""
    return """CAST(coalesce(octet_length(old_values), 0) AS bigint)
                + coalesce(octet_length(new_values), 0)"""


async def inventory_in_snapshot(conn: AsyncConnection, tenant_id: int, layout: str, *,
                                include_sizes: bool = False) -> dict:
    """Aggregate only rows owned by the tenant in an existing read snapshot."""
    logs = table_sql("audit_logs", layout)
    size = _body_bytes(layout) if include_sizes else "0"
    rows = await conn.execute(text(f"""
        WITH roots AS (
            SELECT id, {_root_month(layout)} AS period, {size} AS body_bytes FROM {logs}
            WHERE tenant_id = :tenant AND parent_event_id IS NULL
        ), events AS (
            SELECT period, 1 AS is_root, body_bytes FROM roots
            UNION ALL
            SELECT r.period, 0, {size} FROM {logs} c LEFT JOIN roots r ON r.id = c.parent_event_id
            WHERE c.tenant_id = :tenant AND c.parent_event_id IS NOT NULL
        )
        SELECT period, sum(is_root), count(*) - sum(is_root), sum(body_bytes)
        FROM events GROUP BY period ORDER BY period
    """), {"tenant": tenant_id})
    result = dict(layout=layout, months={}, undated_roots=0, unresolved_details=0)
    if include_sizes:
        result.update(audit_bytes=0, audit_count=0)
    for month, roots, details, body_bytes in rows:
        if include_sizes:
            result["audit_bytes"] += int(body_bytes)
            result["audit_count"] += roots + details
        if month is None:
            result.update(undated_roots=roots, unresolved_details=details)
        else:
            counts = dict(roots=roots, details=details)
            if include_sizes:
                counts["body_bytes"] = int(body_bytes)
            result["months"][month] = counts
    return result


async def inventory(conn: AsyncConnection, tenant_id: int) -> dict:
    """Worker preflight also detects incoming links from outside this tenant."""
    async with snapshot(conn, tenant_id) as layout:
        result = await inventory_in_snapshot(conn, tenant_id, layout)
        logs = table_sql("audit_logs", layout)
        # The web inventory must not expose counts of other tenants' rows.
        result["unresolved_details"] += await conn.scalar(text(f"""
            SELECT count(*) FROM {logs} c JOIN {logs} p ON p.id = c.parent_event_id
            WHERE p.tenant_id = :tenant AND (c.tenant_id IS NULL OR c.tenant_id <> :tenant)
        """), {"tenant": tenant_id})
        return result
