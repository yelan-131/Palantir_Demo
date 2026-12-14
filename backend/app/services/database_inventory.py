"""Tenant operations overview. Counts and logical body sizes only."""
from datetime import date

from sqlalchemy.ext.asyncio import AsyncConnection

from scripts.audit_inventory import inventory_in_snapshot
from scripts.history_profile import profile_in_snapshot
from scripts.history_snapshot import snapshot
from scripts.retention_policy import Policy


async def collect_inventory(conn: AsyncConnection, tenant_id: int, policy: Policy, as_of: date) -> dict:
    """Collect audit and version metrics in one tenant-validated read snapshot."""
    if policy.tenant_id != tenant_id:
        raise ValueError("Retention policy tenant mismatch")
    async with snapshot(conn, tenant_id) as layout:
        audit = await inventory_in_snapshot(conn, tenant_id, layout, include_sizes=True)
        versions = await profile_in_snapshot(conn, tenant_id, layout)
    months = [
        dict(month=month, tier=policy.tier(month, as_of), **values)
        for month, values in sorted(audit["months"].items(), reverse=True)
    ]
    return dict(audit, engine=conn.dialect.name, months=months, history=policy.history(versions, as_of))
