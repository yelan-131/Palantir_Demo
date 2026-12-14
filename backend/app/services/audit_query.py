"""Tenant-scoped audit feed pagination and exact counts."""
from datetime import datetime
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import DateTime, String, case, func, select, tuple_, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.relational import AuditLog
from app.services.audit_classification import category_expression, risk_expression


class AuditCursor:
    """Bind a position to the active filters, without putting the keyword in URLs.

    The checksum detects stale or malformed positions. Access always depends on
    the authenticated tenant and the query predicates, never on this token.
    """

    def __init__(self, tenant_id: int, **filters):
        self.scope = json.dumps([tenant_id, filters], sort_keys=True, default=datetime.isoformat)

    def encode(self, timestamp: datetime | None, event_id: int) -> str:
        stamp = timestamp.isoformat(timespec="microseconds") if timestamp else "-"
        position = f"v1_{event_id}_{stamp}"
        checksum = sha256(f"{self.scope}|{position}".encode()).hexdigest()[:32]
        return f"{position}_{checksum}"

    def decode(self, token: str) -> tuple[datetime | None, int]:
        try:
            _, raw_id, stamp, _ = token.split("_")
            event_id = int(raw_id)
            timestamp = None if stamp == "-" else datetime.fromisoformat(stamp)
            if (not 0 < event_id <= 2_147_483_647 or (timestamp and timestamp.tzinfo)
                    or self.encode(timestamp, event_id) != token):
                raise ValueError
            return timestamp, event_id
        except (ValueError, OverflowError):
            raise HTTPException(422, "审计游标无效或筛选条件已改变，请从第一页重新查询") from None


def audit_timestamp(db: AsyncSession):
    if db.get_bind().dialect.name != "sqlite":
        return AuditLog.timestamp
    # SQLite CURRENT_TIMESTAMP omits fractions, ORM inserts include microseconds.
    # Normalize both for filtering, ordering and seeking. strftime('%f') drops
    # sub-millisecond precision and could skip rows at a page boundary.
    raw = func.replace(AuditLog.timestamp, "T", " ", type_=String())
    stamp = case((func.length(raw) == 19, raw + "."), else_=raw)
    return type_coerce(func.substr(stamp + "000000", 1, 26), DateTime())


async def exact_summary(db: AsyncSession, filters, category: str | None, risk: str | None):
    grouped = (
        select(AuditLog.resource_type, AuditLog.action, func.count().label("n"))
        .where(*filters)
        .group_by(AuditLog.resource_type, AuditLog.action)
        .subquery("audit_counts")
    )
    pairs = grouped.c
    counts = await db.execute(select(
        pairs.resource_type, pairs.action, category_expression(pairs), risk_expression(pairs), pairs.n,
    ))
    summary = {"resource_counts": {}, "action_counts": {}, "category_counts": {}, "risk_counts": {}}
    total = 0
    for resource, action, kind, level, count in counts:
        # Both classifications are functions of the group keys alone. Apply
        # these two filters here so the planner cannot push CASE below GROUP BY.
        if (category and category != kind) or (risk and risk != level):
            continue
        for tally, key in (
            (summary["resource_counts"], resource or "unknown"), (summary["action_counts"], action or "unknown"),
            (summary["category_counts"], kind), (summary["risk_counts"], level),
        ):
            tally[key] = tally.get(key, 0) + count
        total += count
    return total, summary


async def fetch_page(db: AsyncSession, query, timestamp, position, page: int, page_size: int):
    """Fetch one extra event as a continuation probe, without a second count."""
    limit = page_size + 1
    ordered = query.order_by(timestamp.desc().nulls_last(), AuditLog.id.desc())
    if position is None:
        return (await db.execute(ordered.offset((page - 1) * page_size).limit(limit))).all()

    stamp, event_id = position
    undated = query.where(AuditLog.timestamp.is_(None)).order_by(AuditLog.id.desc())
    if stamp is None:
        return (await db.execute(undated.where(AuditLog.id < event_id).limit(limit))).all()

    # Keep the tuple comparison indexable on PostgreSQL. Only seek the NULL
    # tail once the dated range has been exhausted, instead of OR-ing it in.
    earlier = ordered.where(tuple_(timestamp, AuditLog.id) < tuple_(stamp, event_id))
    rows = (await db.execute(earlier.limit(limit))).all()
    if len(rows) < limit:
        rows.extend((await db.execute(undated.limit(limit - len(rows)))).all())
    return rows
