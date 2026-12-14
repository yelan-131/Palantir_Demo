"""Offline checks for the Patroni monitoring policy, with no live connections."""
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from sqlalchemy.exc import DBAPIError

from app.services import cluster_monitor as cluster, database_monitor as monitor, monitor_delivery


MEMBER = "synthetic-private-member"
BASE = datetime(2026, 12, 1, tzinfo=timezone.utc)
SYNC = dict(state="streaming", sync_state="sync", target=False, lag_bytes=0)
REMOTE = dict(state="streaming", sync_state="async", target=True, lag_bytes=64 << 20)
ARCHIVE = dict(enabled=True, last_failed_time=None, last_archived_time=BASE)


class Session:
    def __init__(self, *rows, archive=ARCHIVE, visible=True):
        senders = Mock()
        senders.mappings.return_value.all.return_value = list(rows)
        stats = Mock()
        stats.mappings.return_value.one_or_none.return_value = archive
        results = [senders] if visible else []
        results.append(archive if isinstance(archive, Exception) else stats)
        self.execute = AsyncMock(side_effect=[None] * 4 + results)
        self.scalar = AsyncMock(return_value=visible)
        self.savepoints = 0

    def begin(self):
        return nullcontext()

    @asynccontextmanager
    async def begin_nested(self):
        self.savepoints += 1
        yield


class ClusterTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_only_physical_streams_digest_bound_and_inclusive_limit(self):
        for mode in ("sync", "quorum"):
            db = Session(dict(SYNC, sync_state=mode), REMOTE)
            flags = await cluster.probe(db, MEMBER, 64)
            self.assertEqual(flags, dict(sync_standby=False, dr_replay=False, wal_archive=False,
                                         cluster_visibility=False))
            self.assertEqual(db.savepoints, 2)
            calls = db.execute.await_args_list
            self.assertEqual(str(calls[0].args[0]), "SET TRANSACTION READ ONLY")
            self.assertIn("pg_read_all_stats", str(db.scalar.await_args.args[0]))
            sql, parameters = calls[4].args
            self.assertIn("a.datid IS NULL", str(sql))
            self.assertIn("pg_wal_lsn_diff", str(sql))
            self.assertNotIn(MEMBER, str(sql))
            self.assertEqual(parameters, {"digest": hashlib.sha256(MEMBER.encode()).digest()})

    async def test_sync_and_dr_are_independent(self):
        for rows, sync, dr in [
            ([], True, True),
            ([dict(SYNC, state="catchup"), REMOTE], True, False),
            ([dict(SYNC, sync_state="potential"), REMOTE], True, False),
            ([SYNC, dict(REMOTE, lag_bytes=(64 << 20) + 1)], False, True),
            ([SYNC, dict(REMOTE, state="catchup")], False, True),
            ([SYNC], False, True),
        ]:
            flags = await cluster.probe(Session(*rows), MEMBER, 64)
            self.assertEqual((flags["sync_standby"], flags["dr_replay"]), (sync, dr))
            self.assertFalse(flags["cluster_visibility"])

    async def test_unobservable_replication_never_clears_or_opens_a_dr_incident(self):
        for rows in [[dict(REMOTE, lag_bytes=None)], [dict(REMOTE, lag_bytes=-1)], [REMOTE, REMOTE]]:
            flags = await cluster.probe(Session(SYNC, *rows), MEMBER, 64)
            self.assertEqual(flags, dict(cluster_visibility=True, sync_standby=False, wal_archive=False))
        flags = await cluster.probe(Session(visible=False), MEMBER, 64)
        self.assertEqual(flags, dict(cluster_visibility=True, wal_archive=False))
        error = DBAPIError(None, None, ValueError("private"))
        flags = await cluster.probe(Session(SYNC, REMOTE, archive=error), MEMBER, 64)
        self.assertEqual(flags, dict(cluster_visibility=True, sync_standby=False, dr_replay=False))

    async def test_newer_archive_success_clears_failure_and_idle_time_is_irrelevant(self):
        later = BASE + timedelta(minutes=1)
        for archive, failure in [
            (dict(ARCHIVE, enabled=False), True),
            (dict(ARCHIVE, last_failed_time=later), True),
            (dict(ARCHIVE, last_failed_time=later, last_archived_time=None), True),
            (dict(ARCHIVE, last_failed_time=BASE, last_archived_time=later), False),
            (dict(ARCHIVE, last_archived_time=None), None),
        ]:
            flags = await cluster.probe(Session(SYNC, REMOTE, archive=archive), MEMBER, 64)
            self.assertIs(flags.get("wal_archive"), failure)
            self.assertFalse(flags["cluster_visibility"])

    async def test_disabled_or_unreachable_cluster(self):
        factory = Mock(side_effect=TimeoutError("private-connection"))
        self.assertEqual(await cluster.sample(factory, "", 64), {})
        factory.assert_not_called()
        self.assertEqual(await cluster.sample(factory, MEMBER, 64), {"cluster_visibility": True})

    async def test_transitions_and_sanitized_outbox(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(monitor_delivery, "_settings", return_value={"wecom": ("fake-token",)}))
        failed = await cluster.probe(Session(archive=dict(ARCHIVE, last_failed_time=BASE + timedelta(days=1))),
                                     MEMBER, 64)
        healthy = await cluster.probe(Session(SYNC, REMOTE), MEMBER, 64)
        incidents = {"sync_standby", "dr_replay", "wal_archive"}
        for offset, flags in enumerate([failed, failed, {"cluster_visibility": True}, healthy, healthy]):
            now = BASE + timedelta(minutes=offset)
            monitor.record(root, dict(flags, locks={"count": 0}), now)
            active = {item["code"] for item in monitor.overview(root, 1, now)["active"]}
            self.assertEqual(active, incidents if offset in (1, 2, 3) else set())
        self.assertEqual(monitor_delivery.status(root)["wecom"]["pending"], 6)
        self.assertNotIn(MEMBER.encode(), (root / "monitor.sqlite").read_bytes())

class ScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_member_name_alone_does_not_enable_cluster_alarms_on_single_database(self):
        from app.services import monitor_runner as runner
        with patch.object(runner.settings, "DATABASE_DR_MEMBER", "remote"), \
                patch.object(runner.settings, "POSTGRES_HOST", "single"), \
                patch.object(runner.settings, "DATABASE_EXPECTED_STANDBYS", 0), \
                patch.object(runner, "snapshot", AsyncMock(return_value={"storage": {"database_bytes": 14}})), \
                patch.object(runner, "_backup_sample", return_value=None), \
                patch.object(cluster, "sample", AsyncMock(return_value={})) as read, \
                patch.object(monitor, "record"):
            await runner.tick(Path("/unused"))
            read.assert_not_awaited()
            with patch.object(runner.settings, "POSTGRES_HOST", "a,b,c"):
                await runner.tick(Path("/unused"))
                read.assert_awaited_once()
