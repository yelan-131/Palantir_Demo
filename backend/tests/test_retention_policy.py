"""Calendar boundaries and read-only retention reports without a database."""
import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.retention_policy import load_policy


CONFIG = dict(version=1, tenant_id=3, enabled=False, hot_months=3, review_after_months=12,
              batch_months=2, hold_months=["2020-01", "2024-04"])


class PolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "private-policy.json"
        self.path.write_text(json.dumps(CONFIG))
        self.policy = load_policy(self.path)

    def test_switch_immutable_holds_and_boundaries(self):
        self.assertFalse(self.policy.enabled)
        self.assertEqual(self.policy.hold_months, ("2020-01", "2024-04"))
        with self.assertRaises(FrozenInstanceError):
            self.policy.enabled = True
        self.path.write_text(json.dumps(dict(CONFIG, tenant_id=2**31-1, enabled=True, hot_months=1,
                                            batch_months=24, review_after_months=1200, hold_months=[])))
        self.assertTrue(load_policy(self.path).enabled)

    def test_leap_day_year_change_and_priority(self):
        expected = {"2020-01": "held", "2023-01": "review", "2023-02": "cold", "2023-10": "cold",
                    "2023-11": "hot", "2023-12": "hot", "2024-02": "hot", "2024-03": "future",
                    "2024-04": "held"}
        for day in (1, 29):
            for month, tier in expected.items():
                self.assertEqual(self.policy.tier(month, date(2024, 2, day)), tier)
        self.assertEqual(self.policy.tier("2023-02", date(2024, 3, 1)), "review")
        self.assertEqual(self.policy.tier("2023-11", date(2024, 3, 1)), "cold")
        for value in ("2024-00", "2024-13", "2024-2", "0000-01", "２０２４-02", "2024-02\n", None, 1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.policy.tier(value, date(2024, 2, 29))
            self.reject(json.dumps(dict(CONFIG, hold_months=[value])))

    def reject(self, source):
        self.path.write_bytes(source if isinstance(source, bytes) else source.encode())
        with self.assertRaises(ValueError) as error:
            load_policy(self.path)
        self.assertNotIn("private", str(error.exception))

    def test_strict_schema_no_coercion_or_duplicate_keys(self):
        for field in CONFIG:
            self.reject(json.dumps({k: v for k, v in CONFIG.items() if k != field}))
        for key, values in {
            "version": [0, True, 1.0, 2], "tenant_id": [False, True, 0, -1, 2**31, "3", 3.0],
            "enabled": [1, None, "false"], "hot_months": [True, 0, 12, 13],
            "review_after_months": [False, 3, 1201, 12.0], "batch_months": [True, 0, 25, "1"],
            "hold_months": ["2023-01", {}, ["2023-01", "2023-01"], [["2023-01"]]],
            "private-extra": ["private-field"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.reject(json.dumps(dict(CONFIG, **{key: value})))
        for source in ('{"enabled":true,' + json.dumps(CONFIG)[1:], "[]", "null", "private", b"\xff"):
            self.reject(source)
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "unreadable"):
            load_policy(self.path)

    def test_history_uses_flag_union_and_protects_holds_unknown_and_future(self):
        def row(month, flagged=0):
            return dict(kind="workflow", month=month, versions=3, body_bytes=10,
                        flagged_versions=flagged, flagged_bytes=4 * flagged)

        report = dict(
            tenant_id=3, workflow_instances=dict(total=3, unpinned=1, with_snapshot=1, missing_snapshot=1),
            totals=dict(workflow=dict(versions=18, body_bytes=60, current_versions=1, referenced_versions=1,
                                      flagged_versions=5, flagged_bytes=20, missing_parent=1),
                        form=dict(versions=0, body_bytes=0)),
            by_month=[row("2020-01", 1), row("unknown"), row("2024-05"), row("2023-01", 1),
                      row("2023-04", 2), row("2024-01", 1)],
        )
        original = deepcopy(report)
        result = self.policy.history(report, date(2024, 2, 29))
        self.assertEqual(report, original)
        self.assertEqual(result["workflow_instances"]["missing_snapshot"], 1)
        self.assertFalse(any(result["totals"]["form"].values()))
        counts = result["totals"]["workflow"]
        self.assertEqual(counts, dict(
            report["totals"]["workflow"], protected_versions=13, protected_bytes=46,
            hot_versions=2, hot_bytes=6, cold_versions=1, cold_bytes=2, review_versions=2, review_bytes=6,
        ))
        for tenant_id in (None, True, 2, 3.0):
            with self.assertRaises(ValueError):
                self.policy.history(dict(report, tenant_id=tenant_id), date.today())
        for override in (dict(flagged_versions=4), dict(flagged_bytes=-1), dict(versions=4), dict(body_bytes=9)):
            invalid = deepcopy(report)
            invalid["by_month"][0].update(override)
            with self.assertRaises(ValueError):
                self.policy.history(invalid, date.today())
