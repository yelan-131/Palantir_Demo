"""Strict, path-free messages shared by the platform API and the isolated backup worker."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from app.services.operations_channel import ChannelError


Key = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Count = Annotated[StrictInt, Field(ge=0)]
Action = Literal["create", "verify", "drill", "restore", "replicate", "fetch", "catalog"]
REMOTE = {"replicate", "fetch", "catalog"}


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rules(Message):
    enabled: StrictBool
    time: Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
    retention_days: Annotated[StrictInt, Field(ge=7, le=3650)]
    keep_latest: Annotated[StrictInt, Field(ge=2, le=365)]
    replicate: StrictBool
    prune: StrictBool

    @model_validator(mode="after")
    def check_safeguards(self):
        if self.prune and not (self.enabled and self.replicate):
            raise ValueError("Automatic pruning requires scheduling and remote verification")
        return self


class Plan(Rules):
    updated_at: AwareDatetime | None = None


class PlanChange(Rules):
    revision: Key


def default_plan():
    return Plan(enabled=False, time="02:00", keep_latest=7, retention_days=30, replicate=False, prune=False)


class Command(Message):
    action: Action
    backup_id: Key | None = None
    revision: Key

    @model_validator(mode="after")
    def check_target(self):
        if (self.action in {"create", "catalog"}) != (self.backup_id is None):
            raise ValueError("Invalid target for this action")
        return self


class Pending(Command):
    id: Key
    requested_at: AwareDatetime


class Copy(Message):
    id: Key
    created_at: AwareDatetime
    size: Count


class Job(Message):
    id: Key
    backup_id: Key
    action: Action
    status: Literal["running", "ok", "failed", "interrupted", "expired", "partial"]
    scheduled: StrictBool = False
    local_ready: StrictBool = False
    replicated: StrictBool = False
    pruned: Count = 0
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    database: Annotated[str, Field(pattern=r"^recovery_[0-9a-f]{32}$")] | None = None
    tables: Count | None = None


class Report(Message):
    heartbeat_at: AwareDatetime
    revision: Key
    copies: list[Copy] = Field(default_factory=list, max_length=100)
    total: Count = 0
    total_bytes: Count = 0
    history: list[Job] = Field(default_factory=list, max_length=40)
    automation: StrictBool = False
    plan: Plan = Field(default_factory=default_plan)
    last_slot: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")] | None = None
    deferred_slot: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")] | None = None
    next_at: AwareDatetime | None = None
    last_success_at: AwareDatetime | None = None
    candidates: Count | None = None
    preview_at: AwareDatetime | None = None
    faults: list[Literal["preview", "mark", "prune", "catalog", "replicate", "fetch"]] = Field(default_factory=list, max_length=6)
    prune_error: StrictBool = False
    remote_enabled: StrictBool = False
    remote_error: StrictBool = False
    remote_copies: list[Copy] = Field(default_factory=list, max_length=100)
    catalog_at: AwareDatetime | None = None
    last_remote_at: AwareDatetime | None = None

    @property
    def running(self):
        return bool(self.history and self.history[0].status == "running")

    @property
    def online(self):
        return -30 <= (datetime.now(timezone.utc) - self.heartbeat_at).total_seconds() <= 60

    def accepts(self, command: Command):
        if command.action in REMOTE and not self.remote_enabled:
            return False
        if command.action in {"catalog", "fetch"}:
            return command.revision == self.revision and not any(c.id == command.backup_id for c in self.copies)
        # Outside the bounded receipt, an exact ID can still be submitted.
        # Only the worker can confirm its presence and authenticate the file.
        return command.revision == self.revision and (
            command.action == "create" or self.total > len(self.copies)
            or any(c.id == command.backup_id for c in self.copies)
        )


def messages(link):
    if link.read("policy.json") is not None:
        raise ChannelError("wrong_exchange")
    raw = link.read("report.json")
    pending = link.read("request.json")
    try:
        return (Report.model_validate(raw) if raw is not None else None,
                Pending.model_validate(pending) if pending is not None else None)
    except ValueError:
        raise ChannelError("invalid_exchange") from None


def state(report=None, pending=None, *, mode="managed"):
    return dict(mode=mode, online=bool(report and report.online), report=report, pending=pending)
