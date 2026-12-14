"""Read-only capacity estimates from database_monitor's minute observations."""
from __future__ import annotations

from datetime import datetime, timezone
from itertools import combinations
from math import ceil, isclose
import sqlite3
from statistics import median, quantiles


_DAY = 24 * 60
_WINDOW = 8 * _DAY


def _valid(value):
    return type(value) in (int, float) and 0 <= value < 2**63


def _volume(available, percent):
    # The monitor stores an unrounded percentage, not the total. At zero
    # available bytes, retain the observation but take capacity from history.
    if available and _valid(percent) and 0 < percent <= 100:
        total = 100 * available / percent
        if _valid(total):
            return round(total)
    return None


def _history(db, end):
    database, disk = [], []
    total = None
    mismatches = 0
    rows = db.execute(
        """SELECT minute, database_bytes, disk_available_bytes, disk_free_percent
           FROM samples WHERE minute BETWEEN ? AND ? ORDER BY minute DESC""",
        (end - _WINDOW + 1, end),
    )
    for minute, size, available, percent in rows:
        if _valid(size):
            database.append((minute, size))
        if mismatches >= 2 or not _valid(available):
            continue
        capacity = _volume(available, percent)
        if capacity is None and not (available == 0 and percent == 0):
            continue
        if total is None:
            total = capacity
        # Discard an isolated inconsistent reading. Two consecutive mismatches
        # delimit the history of the current volume, independent of DB growth.
        if capacity is not None and not isclose(capacity, total, abs_tol=1):
            mismatches += 1
            continue
        mismatches = 0
        disk.append((minute, available))
    return database, disk, total


def _threshold(total):
    return total // 10 if total is not None else None


def _series(points, end, maximum=None, *, disk=False):
    buckets = {}
    for minute, size in points:
        buckets.setdefault((end - minute) // 60, []).append((minute, size))
    hourly = [(median(t for t, _ in bucket), median(v for _, v in bucket))
              for bucket in buckets.values() if len(bucket) >= 30]
    span = end - points[-1][0] + 1 if points else 0
    coverage = 100 * len(points) / span if span else 0
    latest = points[0][0] if points else None
    stale = latest is not None and end - latest > 5
    result = dict(
        status="stale" if stale else "insufficient",
        observed_at=datetime.fromtimestamp(60 * latest, timezone.utc).isoformat() if points else None,
        current_bytes=round(points[0][1]) if points else None,
        hours=len(hourly), coverage_percent=round(coverage, 2),
        daily_change_bytes=None, daily_low_bytes=None, daily_high_bytes=None,
        projected_7d_bytes=None, projected_30d_bytes=None,
    )
    recent = [(t, v) for t, v in points[:10] if end - t < 10]
    if stale or span < _DAY or len(hourly) < 24 or coverage < 60 or len(recent) < 3:
        return result, None

    # Theil–Sen on at most 192 hourly medians. The quartiles describe the
    # spread of observed slopes, not a confidence interval. Exclude short pairs
    # to reduce the influence of bursts and periodic housekeeping.
    slopes = [(v1 - v2) * _DAY / (t1 - t2)
              for (t1, v1), (t2, v2) in combinations(hourly, 2) if abs(t1 - t2) >= 6 * 60]
    low, daily, high = quantiles(slopes, n=4, method="inclusive")
    # Anchor at the recent median adjusted to the same instant. A single bad
    # latest reading must not pull the entire projection or trigger an alarm.
    if disk:
        # A short median rejects one transient sample but follows a recovery
        # before a previously exhausted volume can trigger a second incident.
        recent = recent[:3]
    anchor = median(v + daily * (end - t) / _DAY for t, v in recent)

    def project(days):
        estimate = max(0, round(anchor + days * daily))
        return min(estimate, maximum) if maximum is not None else estimate

    baseline = project(0)
    if disk and ((baseline == 0 < result["current_bytes"]) or
                 (maximum is not None and baseline <= _threshold(maximum) < result["current_bytes"])):
        # Compare the same rounded bytes used in _disk_risk. A transiently low
        # median cannot establish exhaustion after a newer recovery reading.
        return result, None
    result.update(status="ready", daily_change_bytes=round(daily),
                  daily_low_bytes=round(low), daily_high_bytes=round(high),
                  projected_7d_bytes=project(7), projected_30d_bytes=project(30))
    return result, baseline


def _disk_risk(disk, anchor, total):
    threshold = _threshold(total)
    disk.update(threshold_bytes=threshold, days_to_10_percent=None, days_to_full=None, risk=None)
    if anchor is None:
        return
    if anchor == 0:
        disk.update(days_to_10_percent=0, days_to_full=0, risk=True)
        return
    if threshold is None:
        return
    if anchor <= threshold:
        disk.update(days_to_10_percent=0, risk=True)
    # Mixed directions cannot reliably predict exhaustion or clear an alert.
    if disk["daily_high_bytes"] < 0:
        loss = -disk["daily_change_bytes"]
        remaining = max(0, anchor - threshold)
        disk.update(days_to_10_percent=ceil(remaining * 100 / loss) / 100,
                    days_to_full=ceil(anchor * 100 / loss) / 100, risk=remaining <= 7 * loss)
    elif disk["daily_low_bytes"] >= 0 and anchor > threshold:
        disk["risk"] = False


def forecast(db: sqlite3.Connection, now: datetime) -> dict:
    """Project database size and shared-volume *available* bytes independently."""
    if now.utcoffset() is None:
        raise ValueError("Timezone required")
    end = int(now.timestamp() // 60)
    sizes, free, total = _history(db, end)
    database, _ = _series(sizes, end)
    disk, anchor = _series(free, end, total, disk=True)
    _disk_risk(disk, anchor, total)
    return dict(database=database, disk=disk)
