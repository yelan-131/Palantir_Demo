"""Read-only, current-database PostgreSQL samples for the platform administrator."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession


async def _connections(db, _slow_ms):
    row = (await db.execute(text("""
        SELECT numbackends AS database,
               (SELECT sum(numbackends)::bigint FROM pg_stat_database) AS cluster,
               current_setting('max_connections')::int AS max_connections,
               pg_has_role('pg_read_all_stats', 'USAGE') AS full_visibility,
               stats_reset AS stats_reset_at,
               CASE WHEN current_setting('track_activities') = 'on' THEN
                   (SELECT count(*) FROM pg_stat_activity
                    WHERE datname = current_database() AND backend_type = 'client backend'
                      AND state = 'active')
               END AS active
        FROM pg_stat_database WHERE datname = current_database()
    """))).mappings().one()
    stamp = row["stats_reset_at"]
    return dict(row, stats_reset_at=stamp.isoformat() if stamp else None)


async def _locks(db, _slow_ms):
    # A transaction-ID lock need not carry a database OID. Scope via the waiter.
    rows = (await db.execute(text("""
        WITH waiting AS (
            SELECT l.pid, l.waitstart, count(*) OVER () AS n
            FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
            WHERE NOT l.granted AND a.datname = current_database()
              AND a.pid <> pg_backend_pid()
            ORDER BY l.waitstart, l.pid LIMIT 8
        )
        SELECT n, pid,
               round(extract(epoch FROM clock_timestamp() - waitstart) * 1000)::bigint AS wait_ms,
               ARRAY(SELECT DISTINCT blocker FROM unnest(pg_blocking_pids(pid)) blocker
                     ORDER BY blocker LIMIT 8) AS blockers
        FROM waiting ORDER BY waitstart, pid
    """))).mappings().all()
    return _ranked(rows, "waiting")


async def _slow(db, slow_ms):
    if not await db.scalar(text("SELECT current_setting('track_activities') = 'on'")):
        return None
    rows = (await db.execute(text("""
        SELECT count(*) OVER () AS n, pid, query_id::text AS query_id,
               round(extract(epoch FROM statement_timestamp() - query_start) * 1000)::bigint AS elapsed_ms
        FROM pg_stat_activity
        WHERE datname = current_database() AND backend_type = 'client backend'
          AND state = 'active' AND pid <> pg_backend_pid()
          AND query_start <= statement_timestamp() - CAST(:ms AS float8) * interval '1 millisecond'
        ORDER BY query_start, pid LIMIT 8
    """), {"ms": slow_ms})).mappings().all()
    return _ranked(rows, "running")


async def _statements(db, slow_ms):
    # Require the extension-owned function, even when installed outside public.
    # showtext=false avoids reading statement text into the monitoring query.
    schema = await db.scalar(text("""
        SELECT quote_ident(n.nspname)
        FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
        JOIN pg_depend d ON d.refclassid = 'pg_extension'::regclass
                        AND d.refobjid = e.oid AND d.deptype = 'e'
                        AND d.classid = 'pg_proc'::regclass
        JOIN pg_proc p ON p.oid = d.objid AND p.pronamespace = n.oid
        WHERE e.extname = 'pg_stat_statements' AND p.proname = e.extname
          AND p.pronargs = 1 AND p.proargtypes[0] = 'boolean'::regtype
          AND current_setting('pg_stat_statements.track', true) <> 'none'
    """))
    if not schema:
        return None
    # The only identifier interpolated here is quoted by PostgreSQL. Driver SQL
    # keeps unusual schema names containing ':' out of the named-bind parser.
    conn = await db.connection()
    rows = (await conn.exec_driver_sql(f"""
        SELECT count(*) OVER () AS n, queryid::text AS query_id,
               sum(calls)::bigint AS calls, sum(total_exec_time) AS total_ms,
               sum(total_exec_time) / sum(calls) AS mean_ms, max(max_exec_time) AS max_ms
        FROM {schema}.pg_stat_statements(false)
        WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
          AND queryid IS NOT NULL AND calls > 0
        GROUP BY queryid
        HAVING sum(total_exec_time) / sum(calls) >= $1::float8
        ORDER BY mean_ms DESC, queryid LIMIT 8
    """, (slow_ms,))).mappings().all()
    return _ranked(rows, "top")


def _ranked(rows, key):
    return {"count": rows[0]["n"] if rows else 0,
            key: [{k: v for k, v in row.items() if k != "n"} for row in rows]}


async def _storage(db, _slow_ms):
    size = await db.scalar(text("SELECT pg_database_size(current_database())"))
    # An exclusive DDL lock can block pg_table_size on one relation. Keep the
    # independent database measurement without publishing a partial sum.
    try:
        async with db.begin_nested():
            return await _relations(db, size)
    except DBAPIError as exc:
        if exc.connection_invalidated:
            raise
        return dict(database_bytes=size, table_bytes=None, index_bytes=None, largest=None)


async def _relations(db, size):
    rows = (await db.execute(text("""
        WITH sizes AS MATERIALIZED (
            SELECT schemaname AS schema, relname AS "table",
                   pg_table_size(relid) AS heap_bytes, pg_indexes_size(relid) AS index_bytes
            FROM pg_stat_user_tables WHERE schemaname !~ '^pg_temp_'
        )
        SELECT schema, "table", heap_bytes + index_bytes AS total_bytes, index_bytes,
               sum(heap_bytes) OVER ()::bigint AS tables,
               sum(index_bytes) OVER ()::bigint AS indexes
        FROM sizes WHERE heap_bytes IS NOT NULL AND index_bytes IS NOT NULL
        ORDER BY total_bytes DESC, schema, "table" LIMIT 8
    """))).mappings().all()
    return dict(database_bytes=size, table_bytes=rows[0]["tables"] if rows else 0,
                index_bytes=rows[0]["indexes"] if rows else 0,
                largest=[dict(schema=r.schema, table=r.table, total_bytes=r.total_bytes,
                              index_bytes=r.index_bytes) for r in rows])


async def _indexes(db, _slow_ms):
    if not await db.scalar(text("SELECT current_setting('track_counts') = 'on'")):
        return None
    scans = (await db.execute(text("""
        SELECT coalesce(sum(idx_scan), 0)::bigint AS index_scans,
               coalesce(sum(seq_scan), 0)::bigint AS seq_scans
        FROM pg_stat_user_tables WHERE schemaname !~ '^pg_temp_'
    """))).mappings().one()
    # Include all valid physical indexes in coverage. For review candidates,
    # omit constraint, replica, CLUSTER and partition-attached indexes.
    result = (await db.execute(text("""
        WITH inventory AS MATERIALIZED (
            SELECT s.schemaname AS schema, s.relname AS "table", s.indexrelname AS "index",
                   s.idx_scan, s.indexrelid,
                   (s.idx_scan = 0 AND NOT i.indisprimary AND NOT i.indisunique
                    AND NOT i.indisexclusion AND NOT i.indisreplident AND NOT i.indisclustered
                    AND NOT EXISTS (SELECT FROM pg_constraint WHERE conindid = s.indexrelid)
                    AND NOT EXISTS (SELECT FROM pg_inherits WHERE inhrelid = s.indexrelid)
                   ) AS candidate
            FROM pg_stat_user_indexes s JOIN pg_index i ON i.indexrelid = s.indexrelid
            JOIN pg_class c ON c.oid = s.indexrelid
            WHERE i.indisvalid AND i.indisready AND i.indislive AND c.relkind = 'i'
              AND s.schemaname !~ '^pg_temp_'
        ), candidates AS (
            SELECT schema, "table", "index", pg_relation_size(indexrelid) AS bytes
            FROM inventory WHERE candidate
            ORDER BY bytes DESC, schema, "index" LIMIT 8
        )
        SELECT count(*) AS total, count(*) FILTER (WHERE idx_scan > 0) AS scanned,
               count(*) FILTER (WHERE candidate) AS unused_count,
               (SELECT coalesce(json_agg(candidates), '[]'::json) FROM candidates) AS unused
        FROM inventory
    """))).mappings().one()
    n = scans.index_scans + scans.seq_scans
    percent = round(100 * scans.index_scans / n, 2) if n else None
    return {**result, **scans, "scan_percent": percent}


_PROBES = {
    "connections": _connections, "locks": _locks, "slow": _slow,
    "statements": _statements, "storage": _storage, "indexes": _indexes,
}


async def collect_postgres_health(db: AsyncSession, slow_ms: int) -> dict:
    """Use a fresh session. An unavailable measurement is null, never a zero."""
    result = {}
    async with db.begin():
        for command in (
            "SET TRANSACTION READ ONLY", "SET LOCAL search_path = pg_catalog, pg_temp",
            "SET LOCAL statement_timeout = '1500ms'", "SET LOCAL lock_timeout = '150ms'",
        ):
            await db.execute(text(command))
        for name, probe in _PROBES.items():
            if name in {"slow", "statements"} and not (result.get("connections") or {}).get("full_visibility"):
                # Hidden sessions might be slow. A partial zero would be misleading.
                result[name] = None
                continue
            try:
                async with db.begin_nested():
                    result[name] = await probe(db, slow_ms)
                    if name == "connections" and not result[name]["full_visibility"]:
                        result[name]["active"] = None
            except DBAPIError as exc:
                if exc.connection_invalidated:
                    raise
                result[name] = None
    return result
