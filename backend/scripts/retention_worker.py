"""Opt-in bridge between a single archive watcher and the tenant operations centre.

The channel carries rules, one request and an aggregate receipt. The signing key,
encrypted files, raw catalogue and live database connection stay with the watcher.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services.database_operations import WorkerReport
from app.services.operations_channel import ChannelError, channel, worker_lease
from scripts.retention_policy import Policy
from scripts.retention_store import locked

_POLL = 30
_OUTCOMES = {"created", "verified", "reused", "failed", "interrupted", "checked_only"}
_FINAL = {"ok", "failed", "attention", "blocked", "disabled"}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _utc(value):
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
            if dt.utcoffset() == timedelta(0):
                return dt.isoformat()
        except (ValueError, OverflowError):
            pass
    return None


def _month(value):
    return re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", value)


def _results(value):
    return {m: outcome for m, outcome in value.items() if _month(m) and outcome in _OUTCOMES}


def _months(args):
    """Read signed accounting once per job, outside the channel lock."""
    with locked(args.root, args.tenant_id, write=False) as store:
        if store is None:
            return {}
        months = {}
        for month, entry in store.data["months"].items():
            if not _month(month) or entry["outcome"] not in _OUTCOMES:
                raise ValueError("Invalid catalogue")
            copies = entry["copies"]
            months[month] = dict(copies=len(copies), bytes=sum(copies.values()),
                                 invalid=len(entry.get("invalid_copies", ())),
                                 checked_at=_utc(entry.get("checked_at")), outcome=entry["outcome"])
        return months


def _request_id(request):
    value = request.get("id") if request else None
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) else None


def _policy(link, tenant, request):
    policy = Policy(**link.read("policy.json"))
    if policy.tenant_id != tenant:
        raise ValueError("Wrong tenant")
    if request is not None and (
        set(request) != {"id", "revision", "requested_at"} or not _request_id(request)
        or not _utc(request["requested_at"]) or request["revision"] != link.revision()
    ):
        raise ValueError("Stale or invalid request")
    return policy


class Worker:
    def __init__(self, args, root, execute):
        self.args, self.root, self.execute = args, root, execute
        self.tenant = args.tenant_id
        self.hours = args.interval_hours or 24
        self.due = 0
        self.report = dict(tenant_id=self.tenant, interval_hours=self.hours, status="idle",
                           started_at=None, finished_at=None, request_id=None, months={}, results={})
        self.request = None
        self.pending_receipt = False

    def _write(self, link):
        self.report["heartbeat_at"] = _now()
        link.write("report.json", self.report)

    def _claim(self, scheduled):
        with channel(self.root, self.tenant) as link:
            request = link.read("request.json")
            if not scheduled and request is None:
                self._write(link)
                return False
            self.request = request
            rid = _request_id(request)
            previous = link.read("report.json") if rid else None
            self.report.update(status="failed", started_at=_now(), finished_at=None,
                               request_id=rid, results={})
            if previous and previous.get("tenant_id") == self.tenant and previous.get("request_id") == rid:
                # A crash between receipt publication and acknowledgement must not
                # advance the queue again. An interrupted claim remains failed.
                try:
                    WorkerReport.model_validate(previous)
                except ValueError:
                    return None
                if previous.get("status") in _FINAL and _utc(previous.get("finished_at")):
                    self.report.update(status=previous["status"], started_at=_utc(previous.get("started_at")),
                                       finished_at=_utc(previous["finished_at"]),
                                       results=_results(previous["results"]))
                return None
            try:
                policy = _policy(link, self.tenant, request)
            except (TypeError, ValueError, ChannelError):
                return None
            if not policy.enabled:
                self.report["status"] = "disabled"
                return None
            self.report["status"] = "running"
            self._write(link)
            return policy

    def _publish(self):
        with channel(self.root, self.tenant) as link:
            self._write(link)
            if self.request is not None and link.read("request.json") == self.request:
                link.remove("request.json")
        self.pending_receipt = False
        print(json.dumps(self.report, sort_keys=True), flush=True)

    async def _run(self, policy):
        # Encryption, local verification and recovery may block the event loop.
        # Keep the short heartbeat independent of the archive's private event loop.
        task = asyncio.create_task(asyncio.to_thread(
            lambda: asyncio.run(self.execute(self.args, policy=policy))
        ))
        while not task.done():
            await asyncio.wait({task}, timeout=_POLL)
            if not task.done():
                try:
                    with channel(self.root, self.tenant) as link:
                        self._write(link)
                except ChannelError:
                    pass  # a concurrent dashboard refresh can briefly own the lock
        return task.result()

    async def poll(self):
        if self.pending_receipt:
            self._publish()
            return
        scheduled = time.monotonic() >= self.due
        policy = self._claim(scheduled)
        if policy is False:
            return
        try:
            if policy is not None:
                result = await self._run(policy)
                status = result["status"]
                self.report.update(status=status if status in _FINAL else "failed",
                                   results=_results(result.get("results", {})))
            self.report["months"] = _months(self.args)
        except Exception:
            # Never serialize an exception, path, database identifier or raw row.
            self.report.update(status="failed", months={})
        if scheduled:
            self.due = time.monotonic() + self.hours * 3600
        self.report["finished_at"] = self.report["finished_at"] or _now()
        self.pending_receipt = True
        self._publish()


async def watch(args, root: Path, execute):
    try:
        if (not root.is_absolute() or not args.root.is_absolute()
                or args.policy != root / f"tenant-{args.tenant_id}" / "policy.json"
                or root.is_relative_to(args.root) or args.root.is_relative_to(root)
                or args.policy.parent.samefile(args.root)
                or ((args.root / f"tenant-{args.tenant_id}").exists()
                    and args.policy.parent.samefile(args.root / f"tenant-{args.tenant_id}"))):
            raise ChannelError("unsafe_layout")
        with worker_lease(root, args.tenant_id):
            worker = Worker(args, root, execute)
            while True:
                try:
                    await worker.poll()
                except ChannelError:
                    print(json.dumps(dict(tenant_id=args.tenant_id, status="failed",
                                          reason="operations_channel_unavailable")), flush=True)
                await asyncio.sleep(_POLL)
    except (ChannelError, OSError):
        print(json.dumps(dict(tenant_id=args.tenant_id, status="failed",
                              reason="operations_worker_unavailable")), flush=True)
        return 1
