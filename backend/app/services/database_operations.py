"""Tenant-scoped operations controls. The web application has no access to cold storage."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt

from app.config import settings
from app.services.operations_channel import ChannelError, channel
from scripts.retention_policy import Policy


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


Month = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]
Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
RequestId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Outcome = Literal["created", "verified", "reused", "failed", "interrupted", "checked_only"]
Count = Annotated[StrictInt, Field(ge=0)]


class MonthState(_Strict):
    copies: Count
    bytes: Count
    invalid: Count
    checked_at: AwareDatetime | None
    outcome: Outcome


class WorkerReport(_Strict):
    tenant_id: StrictInt
    heartbeat_at: AwareDatetime
    interval_hours: Annotated[StrictInt, Field(ge=1, le=168)]
    status: Literal["idle", "running", "ok", "failed", "attention", "blocked", "disabled"]
    started_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    request_id: RequestId | None
    months: dict[Month, MonthState]
    results: dict[Month, Outcome]


class RunRequest(_Strict):
    id: RequestId
    requested_at: AwareDatetime
    revision: Revision


def read_control(link, tenant_id):
    """Validate even locally mounted receipts. Never forward arbitrary JSON fields."""
    try:
        policy = Policy(**(link.read("policy.json") or {}))
        if policy.tenant_id != tenant_id:
            raise ChannelError("wrong_tenant")
        report = link.read("report.json")
        request = link.read("request.json")
        worker = WorkerReport.model_validate(report) if report is not None else None
        if worker and worker.tenant_id != tenant_id:
            raise ChannelError("wrong_tenant")
        queued = RunRequest.model_validate(request) if request is not None else None
        # A completed receipt wins over an unacknowledged request left by a crash.
        if (queued and worker and worker.request_id == queued.id and worker.finished_at
                and worker.status in {"ok", "failed", "disabled", "attention", "blocked"}):
            queued = None
        age = (datetime.now(timezone.utc) - worker.heartbeat_at).total_seconds() if worker else None
        return dict(mode="managed", policy=asdict(policy), revision=link.revision(),
                    online=age is not None and -60 <= age <= 120,
                    worker=worker.model_dump(mode="json") if worker else None,
                    pending=queued.model_dump(mode="json", exclude={"revision"}) if queued else None)
    except (TypeError, ValueError):
        raise ChannelError("invalid_exchange") from None


def control(tenant_id: int):
    root = settings.AUDIT_OPERATIONS_DIR
    if root:
        try:
            with channel(Path(root), tenant_id) as link:
                return read_control(link, tenant_id)
        except ChannelError:
            pass
    # The preview remains available without a mounted operations directory.
    return dict(mode="unavailable" if root else "preview",
                policy=asdict(Policy(1, tenant_id, False, 3, 36, 2, ())),
                revision=None, online=False, worker=None, pending=None)
