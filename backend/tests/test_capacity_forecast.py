"""Synthetic minute samples only. No live database or file access."""
from datetime import datetime, timezone
import json
import sqlite3
import unittest

from app.services.capacity_forecast import forecast


NOW = datetime(2026, 12, 1, 15, 23, 45, tzinfo=timezone.utc)
END = int(NOW.timestamp() // 60)
DAY = 24 * 60
TOTAL = 100 * DAY


class CapacityForecastTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE samples (
            minute INTEGER PRIMARY KEY, database_bytes INTEGER,
            disk_available_bytes INTEGER, disk_free_percent REAL)""")

    def seed(self, ages, values):
        def row(age):
            size, free, total = values(age)
            pct = 100 * free / total if free is not None and total else None
            return END - age, size, free, pct
        self.db.executemany("INSERT INTO samples VALUES(?,?,?,?)", map(row, ages))

    def test_independent_growth_and_decline_rolling_window_read_only(self):
        self.seed(range(-10, 9 * DAY), lambda age: (20 * DAY - 2 * age, 17 * DAY + age, TOTAL))
        self.db.execute("PRAGMA query_only=ON")
        result = forecast(self.db, NOW)
        self.assertTrue(self.db.in_transaction)
        json.dumps(result, allow_nan=False)
        size, disk = result["database"], result["disk"]
        self.assertEqual(size["hours"], 192)
        self.assertEqual(size["coverage_percent"], 100)
        self.assertEqual(size["observed_at"], NOW.replace(second=0).isoformat())
        self.assertEqual(size["daily_change_bytes"], 2 * DAY)
        self.assertEqual(size["projected_7d_bytes"], 34 * DAY)
        self.assertEqual(size["projected_30d_bytes"], 80 * DAY)
        self.assertEqual(disk["daily_change_bytes"], -DAY)
        self.assertEqual(disk["threshold_bytes"], 10 * DAY)
        self.assertEqual(disk["days_to_10_percent"], 7)
        self.assertEqual(disk["days_to_full"], 17)
        self.assertTrue(disk["risk"])
        self.assertEqual(disk["projected_7d_bytes"], 10 * DAY)
        self.assertEqual(disk["projected_30d_bytes"], 0)

    def test_missing_and_stale_metrics_are_independent(self):
        empty = forecast(self.db, NOW)
        self.assertIsNone(empty["disk"]["risk"])
        self.assertIsNone(empty["disk"]["current_bytes"])
        self.assertEqual(empty["database"]["status"], "insufficient")
        self.seed(range(2 * DAY), lambda age: (5000, 15 * DAY + age if age > 5 else None, TOTAL))
        result = forecast(self.db, NOW)
        self.assertEqual(result["database"]["status"], "ready")
        self.assertEqual(result["disk"]["status"], "stale")
        self.assertIsNone(result["disk"]["projected_7d_bytes"])
        self.assertIsNone(result["disk"]["risk"])

    def test_coverage_and_recent_sample_requirements(self):
        self.seed(range(2 * DAY), lambda age: (
            100 if age % 60 < 30 else None, 100 if age == 0 or age > 20 else None, TOTAL))
        result = forecast(self.db, NOW)
        self.assertEqual(result["database"]["hours"], 48)
        self.assertLess(result["database"]["coverage_percent"], 60)
        for series in result.values():
            self.assertEqual(series["status"], "insufficient")
            self.assertIsNone(series["daily_change_bytes"])

    def test_plateau_and_sparse_spikes_do_not_predict_growth(self):
        def counters(age):
            if age in (0, 90) or 600 <= age < 660:
                return 10**12, 0, TOTAL
            return 0, 20 * DAY, TOTAL
        self.seed(range(8 * DAY), counters)
        result = forecast(self.db, NOW)
        self.assertEqual(result["database"]["projected_30d_bytes"], 0)
        disk = result["disk"]
        self.assertEqual(disk["daily_change_bytes"], 0)
        self.assertEqual(disk["projected_7d_bytes"], 20 * DAY)
        self.assertIsNone(disk["days_to_full"])
        self.assertIs(disk["risk"], False)

    def test_database_shrinking_and_disk_recovery_respect_physical_bounds(self):
        self.seed(range(DAY), lambda age: (DAY + age, 95 * DAY - age, TOTAL))
        result = forecast(self.db, NOW)
        self.assertEqual(result["database"]["daily_change_bytes"], -DAY)
        self.assertEqual(result["database"]["projected_7d_bytes"], 0)
        self.assertEqual(result["disk"]["projected_30d_bytes"], TOTAL)
        self.assertIsNone(result["disk"]["days_to_10_percent"])
        self.assertIs(result["disk"]["risk"], False)

    def test_resize_only_restarts_disk_estimate(self):
        self.seed(range(3 * DAY), lambda age: (DAY, 20 * DAY + age, TOTAL))
        self.db.execute("UPDATE samples SET disk_available_bytes = disk_available_bytes + ?, "
                        "disk_free_percent = 100.0 * (disk_available_bytes + ?) / ? WHERE minute > ?",
                        (TOTAL, TOTAL, 2 * TOTAL, END - 120))
        result = forecast(self.db, NOW)
        self.assertEqual(result["database"]["hours"], 72)
        self.assertEqual(result["disk"]["threshold_bytes"], 20 * DAY)
        self.assertEqual(result["disk"]["hours"], 2)
        self.assertEqual(result["disk"]["status"], "insufficient")
        self.assertIsNone(result["disk"]["risk"])

    def test_growth_after_resize_uses_only_new_segment(self):
        self.seed(range(4 * DAY), lambda age: (
            None, 30 * DAY + age, TOTAL if age >= 2 * DAY else 2 * TOTAL))
        disk = forecast(self.db, NOW)["disk"]
        self.assertEqual(disk["hours"], 48)
        self.assertEqual(disk["days_to_10_percent"], 10)
        self.assertIs(disk["risk"], False)

    def test_single_bad_capacity_and_fractional_day_boundaries(self):
        self.seed(range(2 * DAY), lambda age: (
            None, 17 * DAY + age + 1, 2 * TOTAL if age == 720 else TOTAL))
        disk = forecast(self.db, NOW)["disk"]
        self.assertEqual(disk["hours"], 48)
        self.assertEqual(disk["days_to_10_percent"], 7.01)
        self.assertIs(disk["risk"], False)
        self.db.execute("UPDATE samples SET disk_available_bytes = disk_available_bytes - ?, "
                        "disk_free_percent = 100.0 * (disk_available_bytes - ?) / ?",
                        (7 * DAY, 7 * DAY, TOTAL))
        disk = forecast(self.db, NOW)["disk"]
        self.assertEqual(disk["days_to_10_percent"], 0.01)
        self.assertIs(disk["risk"], True)

    def test_volatility_does_not_clear_an_alert(self):
        self.seed(range(2 * DAY), lambda age: (None, 15 * DAY + abs(age - DAY), TOTAL))
        disk = forecast(self.db, NOW)["disk"]
        self.assertLess(disk["daily_low_bytes"], 0)
        self.assertGreater(disk["daily_high_bytes"], 0)
        self.assertIsNone(disk["days_to_full"])
        self.assertIsNone(disk["risk"])

    def test_full_and_already_below_threshold(self):
        self.seed(range(DAY), lambda age: (None, 0, TOTAL))
        full = forecast(self.db, NOW)["disk"]
        self.assertEqual(full["days_to_full"], 0)
        self.assertIs(full["risk"], True)
        self.db.execute("UPDATE samples SET disk_available_bytes = ?, disk_free_percent = 9", (9 * DAY,))
        low = forecast(self.db, NOW)["disk"]
        self.assertEqual(low["days_to_10_percent"], 0)
        self.assertIsNone(low["days_to_full"])
        self.assertIs(low["risk"], True)

    def test_invalid_and_unavailable_counters_do_not_become_zeros(self):
        self.seed(range(2 * DAY), lambda age: (-1, 20, None))
        result = forecast(self.db, NOW)
        for series in result.values():
            self.assertEqual(series["status"], "insufficient")
            self.assertIsNone(series["projected_30d_bytes"])
        with self.assertRaises(ValueError):
            forecast(self.db, NOW.replace(tzinfo=None))

    def test_recovered_volume_does_not_report_exhaustion(self):
        self.seed(range(2 * DAY), lambda age: (None, 0 if 4 <= age < 10 else 30 * DAY, TOTAL))
        disk = forecast(self.db, NOW)["disk"]
        self.assertEqual(disk["current_bytes"], 30 * DAY)
        self.assertEqual(disk["projected_7d_bytes"], 30 * DAY)
        self.assertIsNone(disk["days_to_full"])
        self.assertIs(disk["risk"], False)

    def test_fractional_anchor_at_recovery_uses_rounded_bytes(self):
        gib = 1 << 30
        for past, current in ((0, 5), (10, 50)):
            self.db.execute("DELETE FROM samples")

            def sample(age):
                free = 50 * gib + (1024 if age < 4 * DAY else 0)
                if age <= 6:
                    free = (past if age else current) * gib
                return None, free, 100 * gib

            self.seed(range(8 * DAY), sample)
            disk = forecast(self.db, NOW)["disk"]
            self.assertEqual(disk["current_bytes"], current * gib)
            self.assertIsNone(disk["days_to_full"])
            self.assertIsNone(disk["days_to_10_percent"])
            self.assertIsNone(disk["risk"])

    def test_whole_byte_threshold_after_recovery(self):
        self.seed(range(8 * DAY), lambda age: (None, 409 if age else 410, 4096))
        disk = forecast(self.db, NOW)["disk"]
        self.assertEqual(disk["threshold_bytes"], 409)
        self.assertIsNone(disk["risk"])
        self.assertIsNone(disk["days_to_10_percent"])
