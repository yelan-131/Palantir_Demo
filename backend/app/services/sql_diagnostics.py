"""Bounded, read-only PostgreSQL 16 diagnostics. Never fetch statement text."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession


def _fingerprint(row):
    """Calculate ratios from the full sample, not just the rows on screen."""
    accesses = row["hits"] + row["reads"]
    hit = 100 * row["hits"] / accesses if accesses else None
    share = 100 * row["total_ms"] / row["all_ms"] if row["all_ms"] else None
    if row["temp_bytes"]:
        advice = "有临时块读写，复核排序、哈希和中间结果规模，再评估单次查询的内存预算。"
    elif accesses >= 1000 and hit < 90:
        advice = "共享缓冲命中偏低，结合执行计划核查扫描范围、过滤条件和索引选择性。"
    elif row["max_ms"] >= max(100, 5 * row["mean_ms"]):
        advice = "峰值显著高于均值，对照锁等待和参数分布排查偶发延迟。"
    elif row["calls"] >= 1000 and row["mean_ms"] < 10:
        advice = "高频短查询，排查循环取数，评估批量读取和请求内复用。"
    else:
        advice = "按指纹定位调用入口，在测试环境复核执行计划的行数估计、连接顺序和扫描方式。"
    return dict(
        query_id=row["query_id"], calls=row["calls"], total_ms=round(row["total_ms"], 2),
        mean_ms=round(row["mean_ms"], 2), max_ms=round(row["max_ms"], 2),
        share_percent=round(share, 2) if share is not None else None,
        hit_percent=round(hit, 2) if hit is not None else None,
        temp_bytes=row["temp_bytes"], advice=advice,
    )


async def _statements(db):
    # Only invoke the extension-owned boolean overload. quote_ident plus driver
    # SQL keeps unusual schema names out of SQLAlchemy's named-bind parser.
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
          AND pg_has_role('pg_read_all_stats', 'USAGE')
    """))
    if not schema:
        return None
    conn = await db.connection()
    rows = (await conn.exec_driver_sql(f"""
        SELECT queryid::text AS query_id, sum(calls)::bigint AS calls,
               sum(total_exec_time) AS total_ms, max(max_exec_time) AS max_ms,
               sum(total_exec_time) / sum(calls) AS mean_ms,
               sum(shared_blks_hit)::bigint AS hits, sum(shared_blks_read)::bigint AS reads,
               ((sum(temp_blks_read) + sum(temp_blks_written))
                * current_setting('block_size')::bigint)::bigint AS temp_bytes,
               sum(sum(total_exec_time)) OVER () AS all_ms, count(*) OVER () AS n
        FROM {schema}.pg_stat_statements(false)
        WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
          AND toplevel AND queryid IS NOT NULL AND calls > 0
        GROUP BY queryid ORDER BY total_ms DESC, queryid LIMIT 10
    """)).mappings().all()
    return dict(total_ms=round(rows[0]["all_ms"], 2) if rows else 0,
                count=rows[0]["n"] if rows else 0, top=[_fingerprint(row) for row in rows])


_INDEX_ADVICE = {
    "sequential": "大表频繁顺序扫描，核查高频过滤和连接列的选择性。全量读取时顺序扫描可能更合适。",
    "unused": "统计期内未扫描，先核实统计重置时间、周期任务、外键检查和备库读流量，再评估维护成本。",
    "duplicate": "普通 B 树索引定义相同，优先复核较少使用的一份。核对依赖、读写负载和维护计划。",
}


async def _indexes(db):
    if not await db.scalar(text("SELECT current_setting('track_counts') = 'on'")):
        return None
    reset = await db.scalar(text("""
        SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()
    """))
    # Rank within each family so we never flag both copies. indkey includes
    # INCLUDE columns, indnkeyatts separates them from actual search keys.
    rows = (await db.execute(text("""
        WITH tables AS MATERIALIZED (
            SELECT t.relid, t.schemaname AS schema, t.relname AS "table",
                   t.seq_scan AS seq_scans, t.seq_tup_read AS rows_read,
                   coalesce(t.idx_scan, 0) AS scans
            FROM pg_stat_user_tables t JOIN pg_class c ON c.oid = t.relid
            WHERE c.relkind = 'r' AND NOT c.relispartition AND c.relpersistence <> 't'
              AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                              AND d.objid = t.relid AND d.deptype = 'e')
        ), ordinary AS (
            SELECT s.relid, s.indexrelid, s.indexrelname AS "index", s.idx_scan AS scans,
                   first_value(s.indexrelname) OVER family AS peer,
                   count(*) OVER family AS copies
            FROM pg_stat_user_indexes s JOIN tables t ON t.relid = s.relid
            JOIN pg_index i ON i.indexrelid = s.indexrelid
            JOIN pg_class c ON c.oid = s.indexrelid
            JOIN pg_am am ON am.oid = c.relam AND am.amname = 'btree'
            WHERE c.relkind = 'i' AND NOT c.relispartition
              AND i.indisvalid AND i.indisready AND i.indislive
              AND NOT (i.indisprimary OR i.indisunique OR i.indisexclusion
                       OR i.indisreplident OR i.indisclustered)
              AND i.indpred IS NULL AND i.indexprs IS NULL
              AND NOT EXISTS (SELECT FROM pg_constraint WHERE conindid = s.indexrelid)
              AND NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid = s.indexrelid
                              AND attoptions IS NOT NULL)
              AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                              AND d.objid = s.indexrelid AND d.deptype = 'e')
            WINDOW family AS (
                PARTITION BY s.relid, i.indkey, i.indnkeyatts, i.indclass, i.indcollation,
                             i.indoption, c.reltablespace, c.reloptions
                ORDER BY s.idx_scan DESC, s.indexrelid
                ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
            )
        ), candidates AS MATERIALIZED (
            SELECT 'sequential' AS kind, relid, NULL::name AS "index", NULL::name AS peer,
                   pg_relation_size(relid) AS bytes, scans
            FROM tables WHERE seq_scans >= 20 AND seq_scans >= scans
                          AND rows_read / nullif(seq_scans, 0) >= 10000
            UNION ALL
            SELECT CASE WHEN copies > 1 THEN 'duplicate' ELSE 'unused' END, relid, "index",
                   CASE WHEN copies > 1 THEN peer END, pg_relation_size(indexrelid), scans
            FROM ordinary WHERE "index" <> peer OR (copies = 1 AND scans = 0)
        ), ranked AS (
            SELECT c.kind, t.schema, t."table", c."index", c.peer, c.bytes, c.scans,
                   t.seq_scans, t.rows_read,
                   row_number() OVER (PARTITION BY c.kind ORDER BY c.bytes DESC,
                                      t.schema, t."table", c."index") AS rank
            FROM candidates c JOIN tables t ON t.relid = c.relid
            WHERE c.bytes IS NOT NULL AND (c.kind = 'duplicate'
                OR (c.kind = 'sequential' AND c.bytes >= 8388608)
                OR (c.kind = 'unused' AND c.bytes >= 1048576))
        )
        SELECT kind, schema, "table", "index", peer, bytes, scans, seq_scans, rows_read
        FROM ranked WHERE rank <= 5 ORDER BY kind, rank
    """))).mappings().all()
    return dict(stats_reset_at=reset.isoformat() if reset else None,
                items=[dict(row, advice=_INDEX_ADVICE[row["kind"]]) for row in rows])


async def _replication(db):
    # transaction_read_only is deliberately forced on for this probe. Report
    # the session default and recovery status instead of that temporary value.
    meta = (await db.execute(text("""
        SELECT pg_is_in_recovery() AS standby,
               current_setting('default_transaction_read_only') = 'on' AS default_read_only,
               pg_has_role('pg_read_all_stats', 'USAGE') AS full_visibility
    """))).mappings().one()
    standby = meta["standby"]
    result = dict(role="standby" if standby else "primary",
                  read_only=standby or meta["default_read_only"],
                  full_visibility=meta["full_visibility"], connected=None, streaming=None,
                  replicas=[], receiver=None, replay_lag_bytes=None, paused=None)
    if not result["full_visibility"]:
        return result
    if standby:
        # Receive-to-replay backlog only. The sender's position is unknown.
        row = (await db.execute(text("""
            SELECT (SELECT status FROM pg_stat_wal_receiver) AS receiver,
                   pg_wal_lsn_diff(pg_last_wal_receive_lsn(), pg_last_wal_replay_lsn())::bigint AS gap,
                   CASE WHEN has_function_privilege('pg_get_wal_replay_pause_state()', 'EXECUTE')
                        THEN pg_get_wal_replay_pause_state() END AS pause_state
        """))).mappings().one()
        paused = {"paused": True, "not paused": False}.get(row["pause_state"])
        gap = row["gap"]
        result.update(receiver=row["receiver"], paused=paused,
                      replay_lag_bytes=gap if gap is not None and gap >= 0 else None)
    else:
        # Physical senders have no database binding. A WAL archiver can also
        # stream without reporting a replay position. Don't turn null into 0.
        rows = (await db.execute(text("""
            SELECT r.state, r.sync_state,
                   pg_wal_lsn_diff(pg_current_wal_lsn(), r.replay_lsn)::bigint AS lag_bytes
            FROM pg_stat_replication r JOIN pg_stat_activity a ON a.pid = r.pid
            WHERE a.datid IS NULL AND r.state <> 'backup'
            ORDER BY lag_bytes DESC NULLS FIRST, r.state, r.sync_state
        """))).mappings().all()
        result.update(connected=len(rows),
                      streaming=sum(r["state"] == "streaming" for r in rows),
                      replicas=[dict(state=r["state"], sync_state=r["sync_state"],
                                     lag_bytes=r["lag_bytes"]) for r in rows])
    return result


async def _sample(db: AsyncSession, probes: dict) -> dict:
    """Use a fresh session. Probe errors are local, connection loss is fatal."""
    result = {}
    async with db.begin():
        for command in (
            "SET TRANSACTION READ ONLY", "SET LOCAL search_path = pg_catalog, pg_temp",
            "SET LOCAL statement_timeout = '1500ms'", "SET LOCAL lock_timeout = '150ms'",
        ):
            await db.execute(text(command))
        for key, probe in probes.items():
            try:
                async with db.begin_nested():
                    result[key] = await probe(db)
            except DBAPIError as exc:
                if exc.connection_invalidated:
                    raise
                result[key] = None
    return result


async def diagnose(db: AsyncSession) -> dict:
    report = await _sample(db, {"statements": _statements, "indexes": _indexes,
                                "replication": _replication})
    # Limit the display only. The monitor needs every sender to test its goal.
    if report["replication"] and "replicas" in report["replication"]:
        report["replication"]["replicas"] = report["replication"]["replicas"][:16]
    return report


async def replication(db: AsyncSession) -> dict | None:
    """Cheap replication-only sample for scheduled monitoring."""
    return (await _sample(db, {"replication": _replication}))["replication"]
