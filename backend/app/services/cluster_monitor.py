"""Read-only, optional checks for a writer with a named disaster recovery replica."""
from __future__ import annotations

import asyncio
from functools import partial
import hashlib

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from . import sql_diagnostics


async def _senders(db, *, digest):
    visible = await db.scalar(text("""
        SELECT NOT pg_is_in_recovery() AND pg_has_role('pg_read_all_stats', 'USAGE')
    """))
    if not visible:
        return None
    # Physical senders have no database binding. Keep raw application names
    # out of results and SQLAlchemy's parameter logs, even when echo is enabled.
    return (await db.execute(text("""
        SELECT r.state, r.sync_state,
               sha256(convert_to(r.application_name, 'UTF8')) = CAST(:digest AS bytea) AS target,
               pg_wal_lsn_diff(pg_current_wal_lsn(), r.replay_lsn)::bigint AS lag_bytes
        FROM pg_stat_replication r JOIN pg_stat_activity a ON a.pid = r.pid
        WHERE a.datid IS NULL AND r.state <> 'backup'
    """), {"digest": digest})).mappings().all()


async def _archive(db):
    return (await db.execute(text("""
        SELECT current_setting('archive_mode') <> 'off' AND
               (btrim(current_setting('archive_command')) NOT IN ('', '(disabled)')
                OR btrim(current_setting('archive_library', true)) <> '') AS enabled,
               last_failed_time, last_archived_time
        FROM pg_stat_archiver WHERE NOT pg_is_in_recovery()
    """))).mappings().one_or_none()


async def probe(db: AsyncSession, member: str, limit_mib: int) -> dict:
    """A fresh session is required. Omitted observations never clear an incident."""
    if not member:
        return {}
    streams = partial(_senders, digest=hashlib.sha256(member.encode()).digest())
    report = await sql_diagnostics._sample(db, {"senders": streams, "archive": _archive})
    rows, archive = report["senders"], report["archive"]
    flags = {"cluster_visibility": rows is None or archive is None}
    if rows is not None:
        flags["sync_standby"] = not any(
            row["state"] == "streaming" and row["sync_state"] in ("sync", "quorum") for row in rows
        )
        targets = [row for row in rows if row["target"]]
        if len(targets) > 1:
            flags["cluster_visibility"] = True  # Cannot identify the intended standby.
        elif not targets or targets[0]["state"] != "streaming":
            flags["dr_replay"] = True
        else:
            gap = targets[0]["lag_bytes"]
            if gap is None or gap < 0:
                flags["cluster_visibility"] = True
            else:
                flags["dr_replay"] = gap > limit_mib * 1024**2
    if archive is not None:
        failed, success = archive["last_failed_time"], archive["last_archived_time"]
        # Idle clusters need not archive a new segment. A stats reset alone
        # cannot prove recovery from an earlier archive failure.
        if not archive["enabled"]:
            flags["wal_archive"] = True
        elif failed is not None or success is not None:
            flags["wal_archive"] = failed is not None and (success is None or failed > success)
    return flags


async def sample(session_factory, member: str, limit_mib: int) -> dict:
    if not member:
        return {}
    try:
        async with asyncio.timeout(5), session_factory() as db:
            return await probe(db, member, limit_mib)
    except Exception:
        # Connection loss, timeout or an invalid sample must not discard the
        # independent health reading or expose connection details in logs.
        return {"cluster_visibility": True}
