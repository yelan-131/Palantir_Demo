"""Offline monitoring tests. Only private fixture directories and synthetic counters."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.services.database_monitor import overview, record


BASE = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
MIB = 1024**2


def at(minute):
    return BASE + timedelta(minutes=minute)


def sample(*, size=500, available=20, used=1, active=1, slow=0, locks=0, scan=50, latency=2000):
    return dict(
        storage={"database_bytes": size * MIB, "largest": [{"table": "sensitive_table"}]},
        disk={"total_bytes": 100 * MIB, "available_bytes": available * MIB},
        pool={"capacity": 10, "checked_out": used}, connections={"active": active},
        slow={"count": slow, "running": [{"query_id": "sensitive_id"}]},
        locks={"count": locks}, indexes={"scan_percent": scan},
        statements={"top": [{"mean_ms": latency, "query": "sensitive_sql"}]},
    )


def backup(status="ok", *, online=True, remote=False, prune=False, last=None):
    report = dict(history=[{"status": status}], plan={"enabled": True, "updated_at": BASE.isoformat()},
                  last_success_at=last, remote_enabled=True, remote_error=remote, prune_error=prune)
    return dict(mode="managed", online=online, report=report)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def write(self, minute, data):
        record(self.root, data, at(minute))

    def read(self, minute, hours=1):
        return overview(self.root, hours, at(minute))

    def codes(self, minute):
        return {e["code"] for e in self.read(minute)["active"]}

    def test_deduplication_and_empty_minutes(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: self.write(i / 60, sample()), range(8)))
        self.write(0, sample(used=10))
        self.write(-1, sample(active=100))
        self.write(2, {"failed": True})
        values = self.read(2)
        self.assertEqual(values["sample_count"], 2)
        self.assertEqual(len(values["points"]), 60)
        first, missing, failed = values["points"][-3:]
        self.assertEqual([p["samples"] for p in (first, missing, failed)], [1, 0, 1])
        self.assertEqual(first["pool_percent"], 10)
        self.assertIsNone(missing["slow_count"])
        self.assertIsNone(failed["lock_count"])
        self.assertEqual(values["last_sample_at"], at(2).isoformat())
        self.assertNotIn("sensitive", json.dumps(values))
        for path in self.root.iterdir():
            self.assertNotIn(b"sensitive", path.read_bytes())
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_rolling_buckets_ignore_unobserved_values(self):
        self.write(0, sample(available=12, active=8, slow=3, locks=1, used=9))
        self.write(2, sample(size=505, scan=60, latency=3900))
        self.write(3, dict(statements={"top": []}, indexes={"scan_percent": None}))
        self.write(14, {"failed": True})
        for hours, count, step in [(24, 96, 15), (168, 168, 60)]:
            result = self.read(14, hours)
            self.assertEqual((len(result["points"]), result["step_minutes"]), (count, step))
            point = result["points"][-1]
            self.assertEqual(point["samples"], 4)
            self.assertEqual(point["database_bytes"], 505 * MIB)
            self.assertEqual(point["disk_available_bytes"], 12 * MIB)
            self.assertEqual(point["disk_free_percent"], 12)
            self.assertEqual(point["active"], 8)
            self.assertEqual(point["pool_percent"], 90)
            self.assertEqual(point["slow_count"], 3)
            self.assertEqual(point["lock_count"], 1)
            self.assertEqual(point["slow_mean_ms"], 3900)
            self.assertEqual(point["scan_percent"], 60)
        self.assertIsNone(self.read(3)["points"][-1]["slow_mean_ms"])

    def test_missing_values_and_gaps_do_not_resolve_incidents(self):
        bad = sample(available=9, used=8, slow=3, locks=1)
        self.write(0, bad)
        self.write(2, bad)
        self.assertEqual(self.codes(2), set())
        self.write(3, bad)
        self.assertEqual(self.codes(3), {"disk", "locks"})
        self.write(4, bad)
        self.write(5, bad)
        self.assertEqual(self.codes(5), {"disk", "locks", "slow", "pool"})
        self.write(6, sample())
        self.write(7, {"failed": True})
        self.write(8, {"failed": True})
        self.write(9, sample())
        self.assertEqual(self.codes(9), {"disk", "locks", "slow", "pool", "probe"})
        self.write(10, sample())
        resolved = self.read(10)
        self.assertEqual(resolved["active"], [])
        self.assertEqual(len(resolved["history"]), 5)
        pool = next(e for e in resolved["history"] if e["code"] == "pool")
        self.assertEqual(pool["opened_at"], at(4).isoformat())
        self.assertEqual(pool["last_seen_at"], at(5).isoformat())
        self.assertEqual(pool["resolved_at"], at(10).isoformat())

    def test_rolling_baselines_and_retention(self):
        for i in range(60):
            self.write(i, sample())
        self.write(60, sample(active=5, size=600))
        self.write(61, sample(active=5, size=600))
        self.assertEqual(self.codes(61), {"spike", "growth"})
        self.write(62, sample())
        self.write(63, sample())
        self.assertEqual(len(self.read(63)["history"]), 2)
        self.write(64, {"failed": True})
        self.write(65, {"failed": True})
        self.write(9 * 1440, {"failed": True})
        self.assertEqual(self.codes(9 * 1440), {"probe"})
        with sqlite3.connect(self.root / "monitor.sqlite") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM samples").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        db.close()

    def test_backup_failures_remote_error_and_overdue(self):
        for i in range(2):
            self.write(i, dict(sample(), backup=backup(online=False)))
        self.assertEqual(self.codes(1), {"offline"})
        for i in range(2, 4):
            self.write(i, dict(sample(), backup=backup("partial", remote=True, prune=True)))
        self.assertEqual(self.codes(3), {"job", "remote", "prune"})
        for i in range(4, 6):
            self.write(i, dict(sample(), backup={"mode": "disabled"}))
        self.assertEqual(self.codes(5), {"job", "remote", "prune"})
        threshold = 26 * 60
        for i in range(threshold, threshold + 2):
            self.write(i, dict(sample(), backup=backup()))
        self.assertEqual(self.codes(threshold + 1), {"overdue"})
        for i in range(threshold + 2, threshold + 4):
            self.write(i, dict(sample(), backup=backup(last=at(threshold + 2).isoformat())))
        self.assertEqual(self.codes(threshold + 3), set())

    def test_partial_probes_and_missing_replication_config(self):
        current = backup()
        current["report"]["plan"]["replicate"] = True
        current["report"]["remote_enabled"] = False
        for i in range(2):
            self.write(i, {"failed": True, "pool": sample()["pool"], "disk": sample()["disk"],
                           "backup": current})
        self.assertEqual(self.codes(1), {"probe", "remote"})
        current["report"]["remote_enabled"] = True
        for i in range(2, 4):
            self.write(i, dict(sample(), backup=current))
        self.assertEqual(self.codes(3), set())

    def test_rejects_invalid_scope_and_window(self):
        for hours in (0, True, 2, 999):
            with self.assertRaises(ValueError):
                self.read(0, hours)
        with self.assertRaises(ValueError):
            record(self.root, {}, BASE.replace(tzinfo=None))
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            self.read(0)
        self.root.chmod(0o700)
        target = self.root / "existing"
        target.write_bytes(b"untouched")
        (self.root / "monitor.sqlite").symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            self.write(0, {})
        self.assertEqual(target.read_bytes(), b"untouched")

    def test_predictions_and_replication_trigger_independently(self):
        from app.services.database_monitor import _store
        with _store(self.root, write=True) as db:
            db.executemany("""INSERT INTO samples(minute, disk_available_bytes, disk_free_percent)
                            VALUES(?,?,?)""", [
                (int(at(n).timestamp() / 60), int((18 - n / 360) * MIB), int((18 - n / 360) * MIB) / MIB)
                for n in range(1440)
            ])
        for n in range(1440, 1442):
            self.write(n, dict(sample(available=14), replication=True))
        self.assertEqual(self.codes(1441), {"replication", "capacity"})
        for n in range(1442, 1444):
            self.write(n, dict(sample(available=14), visibility=True))
        self.assertEqual(self.codes(1443), {"replication", "capacity", "visibility"})
        for n in range(1444, 1446):
            self.write(n, dict(sample(available=14), visibility=False, replication=False))
        self.assertEqual(self.codes(1445), {"capacity"})
