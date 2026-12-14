"""Tenant retention rules in calendar months. Review never authorizes deletion."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path


def _valid_month(month):
    return (isinstance(month, str)
            and re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month) is not None
            and not month.startswith("0000"))


@dataclass(frozen=True)
class Policy:
    version: int
    tenant_id: int
    enabled: bool
    hot_months: int
    review_after_months: int
    batch_months: int
    hold_months: tuple[str, ...]

    def __post_init__(self):
        numbers = self.version, self.tenant_id, self.hot_months, self.review_after_months, self.batch_months
        if (any(type(n) is not int for n in numbers) or type(self.enabled) is not bool
                or self.version != 1 or not 1 <= self.tenant_id <= 2**31 - 1
                or not 1 <= self.hot_months < self.review_after_months <= 1200
                or not 1 <= self.batch_months <= 24):
            raise ValueError("Invalid retention policy version, tenant, switch or limits")
        if (not isinstance(self.hold_months, (tuple, list))
                or not all(_valid_month(m) for m in self.hold_months)
                or len(set(self.hold_months)) != len(self.hold_months)):
            raise ValueError("Expected unique hold months in YYYY-MM format")
        object.__setattr__(self, "hold_months", tuple(self.hold_months))

    def tier(self, month: str, as_of: date) -> str:
        """Hot includes this month and the previous hot_months complete months."""
        if not _valid_month(month):
            raise ValueError("Expected a calendar month in YYYY-MM format")
        if month in self.hold_months:
            return "held"
        age = (as_of.year - int(month[:4])) * 12 + as_of.month - int(month[5:])
        if age < 0:
            return "future"
        if age <= self.hot_months:
            return "hot"
        return "review" if age > self.review_after_months else "cold"

    def history(self, report: dict, as_of: date) -> dict:
        """Partition history_profile counts, keeping its overlapping flags for context."""
        if type(report.get("tenant_id")) is not int or report["tenant_id"] != self.tenant_id:
            raise ValueError("History profile does not match retention policy tenant")
        buckets = ("protected", "hot", "cold", "review")
        empty = {f"{bucket}_{unit}": 0 for bucket in buckets for unit in ("versions", "bytes")}
        totals = {kind: {**counts, **empty} for kind, counts in report["totals"].items()}
        for row in report["by_month"]:
            counts = totals[row["kind"]]
            month = row["month"]
            tier = self.tier(month, as_of) if _valid_month(month) else "unknown"
            # The profile has already deduplicated overlapping flags within each month.
            for unit, key in (("versions", "versions"), ("bytes", "body_bytes")):
                total, flagged = row[key], row[f"flagged_{unit}"]
                if not 0 <= flagged <= total:
                    raise ValueError("Inconsistent history flags")
                if tier in ("held", "future", "unknown"):
                    counts[f"protected_{unit}"] += total
                else:
                    counts[f"protected_{unit}"] += flagged
                    counts[f"{tier}_{unit}"] += total - flagged
        for counts in totals.values():
            if (sum(counts[f"{b}_versions"] for b in buckets) != counts["versions"]
                    or sum(counts[f"{b}_bytes"] for b in buckets) != counts["body_bytes"]):
                raise ValueError("Inconsistent history totals")
        return {"totals": totals, "workflow_instances": dict(report["workflow_instances"])}


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate retention policy keys")
    return result


def load_policy(path: Path) -> Policy:
    """Require all settings explicitly. Never include paths or supplied values in errors."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
        return Policy(**data)
    except (OSError, TypeError, ValueError, RecursionError):
        raise ValueError("Invalid or unreadable tenant retention policy") from None
