"""In-process health collection. One sampler per local, private history directory."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
import time

from sqlalchemy import text

from app import database
from app.config import settings
from app.core.logging import get_logger
from app.services import cluster_monitor, database_monitor, monitor_delivery, sql_diagnostics
from app.services.backup_control import messages
from app.services.operations_channel import ChannelError, channel
from app.services.postgres_health import collect_postgres_health
from scripts.database_disk import read_disk


logger = get_logger(__name__)


async def snapshot(engine, collect):
    pg = engine.DB_TYPE == "postgresql"
    pool = None
    if pg:
        p = engine._engine.pool  # before borrowing a connection for the probe
        pool = dict(size=engine.POOL_SIZE, capacity=engine.POOL_SIZE + engine.POOL_OVERFLOW,
                    idle=p.checkedin(), checked_out=p.checkedout(), overflow=max(0, p.overflow()))
    async with asyncio.timeout(15), engine.AsyncSessionLocal() as session:
        if pg:
            result = await collect(session, settings.DATABASE_SLOW_MS)
        else:
            pages = await session.scalar(text("PRAGMA page_count"))
            size = await session.scalar(text("PRAGMA page_size"))
            result = dict(storage=dict(database_bytes=pages * size, table_bytes=None, index_bytes=None,
                                       largest=[]), connections=None, slow=None, statements=None,
                          indexes=None, locks=None)
    disk = read_disk(settings.DATABASE_DISK_DIR) if pg else None
    return dict(engine=engine.DB_TYPE, pool=pool, measured_at=datetime.now(timezone.utc),
                slow_ms=settings.DATABASE_SLOW_MS, disk=disk.model_dump() if disk else None, **result)


def _backup_sample():
    folder = settings.DATABASE_BACKUP_DIR
    if not folder:
        return {"mode": "disabled"}
    try:
        with channel(Path(folder), 1) as link:
            report, _ = messages(link)
            return dict(mode="managed", online=bool(report and report.online),
                        report=report.model_dump(mode="json", exclude={"copies", "remote_copies"}) if report else None)
    except ChannelError as exc:
        return None if str(exc) == "busy" else {"mode": "unavailable"}


def monitor_dir():
    path = Path(settings.DATABASE_MONITOR_DIR)
    if not path.is_absolute() or path.resolve() != path or os.name != "posix":
        raise ValueError("Private POSIX directory required")
    for other in (settings.DATABASE_BACKUP_DIR, settings.AUDIT_OPERATIONS_DIR, settings.DATABASE_DISK_DIR):
        if other and (path.is_relative_to(Path(other).resolve()) or Path(other).resolve().is_relative_to(path)):
            raise ValueError("Separate volume required")
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Private ownership required")
    return path


@contextmanager
def _leader(root):
    import fcntl
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def replication_flags(state, expected, limit_mib):
    if not expected:
        return {}
    if not state:
        return {"visibility": True}
    if state["role"] != "primary" or state["read_only"]:
        return {"replication": True}
    if not state["full_visibility"] or state["streaming"] is None:
        return {"visibility": True}
    if state["streaming"] < expected:
        return {"replication": True, "visibility": False}
    gaps = [r["lag_bytes"] for r in state["replicas"] if r["state"] == "streaming"]
    valid = sum(1 for gap in gaps if gap is not None and 0 <= gap <= limit_mib * 1024**2)
    unknown = state["streaming"] - len(gaps) + sum(g is None or g < 0 for g in gaps)
    if valid < expected <= valid + unknown:
        return {"visibility": True}
    return {"replication": valid < expected, "visibility": False}


async def tick(root):
    try:
        sample = await snapshot(database, collect_postgres_health)
        if not any(sample.get(key) for key in ("storage", "connections", "indexes", "locks", "slow")):
            sample["failed"] = True
    except Exception:
        sample = {"failed": True}
    if settings.DATABASE_EXPECTED_STANDBYS and not sample.get("failed"):
        try:
            async with asyncio.timeout(5), database.AsyncSessionLocal() as session:
                state = await sql_diagnostics.replication(session)
        except Exception:
            state = None
        sample.update(replication_flags(state, settings.DATABASE_EXPECTED_STANDBYS,
                                        settings.DATABASE_REPLAY_LIMIT_MIB))
    if settings.DATABASE_DR_MEMBER and "," in settings.POSTGRES_HOST:
        sample.update(await cluster_monitor.sample(database.AsyncSessionLocal, settings.DATABASE_DR_MEMBER,
                                                   settings.DATABASE_REPLAY_LIMIT_MIB))
    sample["backup"] = _backup_sample()
    await asyncio.to_thread(database_monitor.record, root, sample, datetime.now(timezone.utc))


async def _deliver(root):
    try:
        await asyncio.to_thread(monitor_delivery.dispatch, root, datetime.now(timezone.utc))
    except Exception:
        logger.warning("Database alert delivery unavailable, retrying")


async def watch():
    if not settings.DATABASE_MONITOR_DIR or database.DB_TYPE != "postgresql":
        return
    while True:
        try:
            root = monitor_dir()
            with _leader(root):
                delivery = None
                while True:
                    try:
                        await tick(root)
                    except Exception:
                        logger.warning("Database monitor sample unavailable, retrying")
                    if delivery is None or delivery.done():
                        delivery = asyncio.create_task(_deliver(root))
                    await asyncio.sleep(60 - time.time() % 60)
        except BlockingIOError:
            pass  # another web process owns the lease
        except Exception:
            logger.warning("Database monitor storage unavailable, retrying")
        await asyncio.sleep(30)
