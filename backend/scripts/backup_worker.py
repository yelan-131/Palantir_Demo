"""Single-consumer PostgreSQL backup queue. The web process never handles backup data."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from heapq import nlargest
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4

from app.services.backup_control import Copy, Job, Report, messages
from app.services.operations_channel import ChannelError, channel, worker_lease
from scripts import backup_remote, backup_rules, database_backup


EXCHANGE = Path("/exchange")
PRIVATE = Path("/vault/private")


def now():
    return datetime.now(timezone.utc)


def initialise(paths=(EXCHANGE / "tenant-1", PRIVATE, Path("/metrics/tenant-1"))):
    for directory, mode in zip(paths, (0o2770, 0o700, 0o700), strict=True):
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or directory.resolve() != directory:
            raise ValueError("Invalid mount")
        if info.st_uid == 0 and not any(directory.iterdir()):
            os.chown(directory, 65534, 65534)
            directory.chmod(mode)
        info = directory.stat()
        if (info.st_uid, info.st_gid) != (65534, 65534) or stat.S_IMODE(info.st_mode) != mode:
            raise ValueError("Invalid directory owner or mode")


def inventory(root, report, requested_id=None):
    total = size = 0
    found = requested_id is None

    def files():
        nonlocal total, size, found
        for path in root.iterdir():
            if not re.fullmatch(r"[a-f0-9]{32}\.dump\.enc", path.name):
                continue
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
                    or info.st_uid != os.geteuid()):
                raise ValueError("Unexpected backup permissions")
            if path.name[:32] == requested_id:
                found = True
            total += 1
            size += info.st_size
            yield Copy(id=path.name[:32], size=info.st_size,
                       created_at=datetime.fromtimestamp(info.st_mtime, timezone.utc))

    copies = nlargest(100, files(), key=lambda c: (c.created_at, c.id))
    if report.copies != copies or report.total != total or report.total_bytes != size:
        report.revision = uuid4().hex
    report.copies, report.total, report.total_bytes = copies, total, size
    return found


def _remember_slot(report, end):
    # Use the previous persisted deadline before advancing the calendar.
    # This also works if a job was interrupted before its first heartbeat.
    if (report.next_at and not report.deferred_slot and report.history and end
            and report.history[0].started_at <= report.next_at <= end):
        report.deferred_slot, _ = backup_rules.slot(report.plan, report.next_at, report.last_slot)


def publish(link, report):
    report.heartbeat_at = now()
    if report.history:
        _remember_slot(report, report.heartbeat_at if report.running else report.history[0].finished_at)
    link.write("report.json", report.model_dump(mode="json"))


def claim(exchange, root):
    with channel(exchange, 1) as link:
        report, pending = messages(link)
        if not report:
            report = Report(heartbeat_at=now(), revision=uuid4().hex)
        if report.running:
            # Exclusive lease held and no local task in flight. Never replay a lost acknowledgement.
            job = report.history[0]
            job.status, job.finished_at = "interrupted", now()
            _remember_slot(report, job.finished_at)
            report.revision = uuid4().hex
        report.automation = True
        report.remote_enabled = backup_remote.configured()
        stamp = now()
        if not report.remote_enabled:
            report.remote_copies, report.catalog_at = [], None
        previous = report.revision
        present = inventory(root, report, pending.backup_id if pending else None)
        if (report.candidates is None or report.preview_at is None or previous != report.revision
                or (stamp - report.preview_at).total_seconds() >= 60):
            preview(root, report)
        due, report.next_at = backup_rules.slot(report.plan, stamp, report.last_slot)
        if report.plan.enabled and report.deferred_slot and report.deferred_slot > (report.last_slot or ""):
            due = report.deferred_slot
        report.deferred_slot = due
        if pending and any(j.id == pending.id for j in report.history):
            publish(link, report)
            link.remove("request.json")
            return None
        if pending:
            fresh = -30 <= (stamp - pending.requested_at).total_seconds() <= 300
            exists = not present if pending.action == "fetch" else present
            allowed = fresh and exists and report.accepts(pending)
            job = Job(id=pending.id, backup_id=pending.backup_id or pending.id, action=pending.action,
                      status="running" if allowed else "expired", started_at=stamp,
                      finished_at=None if allowed else stamp)
        elif due:
            # Commit the daily watermark together with the claim, before any I/O.
            report.last_slot, report.deferred_slot = due, None
            key = uuid4().hex
            job = Job(id=key, backup_id=key, action="create", scheduled=True, status="running", started_at=stamp)
        else:
            publish(link, report)
            return None
        report.history = [job, *report.history[:39]]
        report.revision = uuid4().hex
        publish(link, report)
        if pending:
            link.remove("request.json")
        return report if report.running else None


def _fault(report, name, failed):
    # Track each operation separately: a successful listing cannot certify a failed upload.
    faults = set(report.faults)
    if failed:
        faults.add(name)
    else:
        faults.discard(name)
    report.faults = sorted(faults)
    report.remote_error = bool(faults.intersection({"catalog", "fetch", "replicate"}))
    report.prune_error = bool(faults.intersection({"preview", "mark", "prune"}))


def preview(root, report):
    try:
        report.candidates = len(backup_rules.candidates(root, report.plan, now()))
        report.preview_at = now()
        _fault(report, "preview", False)
    except Exception:
        report.candidates = None
        _fault(report, "preview", True)


def perform(root, report):
    """Work on a separate receipt so a heartbeat can never publish a partial result."""
    job = report.history[0]
    key = job.backup_id
    phase = "local"
    try:
        if job.action == "create":
            database_backup.create(root, key)
            job.local_ready = True
            report.last_success_at = now()
            if job.scheduled:
                phase = "mark"
                backup_rules.mark_automatic(root, key)
                _fault(report, phase, False)
        elif job.action == "verify":
            database_backup.verify(root, key)
        elif job.action in {"drill", "restore"}:
            result = database_backup.restore(root, key, drill=job.action == "drill")
            job.tables = result["tables"]
            if job.action == "restore":
                job.database = result["database"]
        elif job.action == "fetch":
            phase = "fetch"
            backup_remote.fetch(root, key)
            job.local_ready = True
            _fault(report, phase, False)
        if job.action == "replicate" or (job.action == "create" and report.plan.replicate):
            phase = "replicate"
            backup_remote.replicate(root, key)
            report.last_remote_at = now()
            job.replicated = True
            _fault(report, phase, False)
        if job.scheduled and report.plan.prune:
            phase = "prune"
            job.pruned = backup_rules.prune(root, report.plan, now(), backup_remote.matches)
            _fault(report, phase, False)
        if job.action == "catalog" or job.replicated:
            phase = "catalog"
            report.remote_copies = [Copy.model_validate(row) for row in backup_remote.catalog()]
            report.catalog_at = now()
            _fault(report, phase, False)
        job.status = "ok"
    except Exception:
        if phase != "local":
            _fault(report, phase, True)
        job.status = "partial" if job.local_ready or job.replicated else "failed"
    job.finished_at = now()
    return report


def cycle(exchange, root):
    """Call only under the worker lease. Never hold the API lock during a dump."""
    report = claim(exchange, root)
    if not report:
        return
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(perform, root, report.model_copy(deep=True))
        while not wait([task], timeout=10).done:
            try:
                with channel(exchange, 1) as link:
                    publish(link, report)
            except ChannelError:
                continue
        report = task.result()
    inventory(root, report)
    preview(root, report)
    for _ in range(10):
        try:
            with channel(exchange, 1) as link:
                publish(link, report)
            return
        except ChannelError:
            time.sleep(0.2)
    raise ChannelError("receipt_failed")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("init", "watch", "recover", "remote-list", "fetch"))
    cli.add_argument("--id")
    args = cli.parse_args()
    if args.action == "init":
        initialise()
        return
    if os.geteuid() == 0:
        raise ValueError("Non-root user required")
    with worker_lease(EXCHANGE, 1):
        if args.action == "remote-list":
            for item in backup_remote.catalog():
                print(item["id"], item["created_at"].isoformat(), item["size"])
            return
        if args.action in {"recover", "fetch"}:
            if not args.id:
                cli.error("--id required")
            if args.action == "fetch":
                backup_remote.fetch(PRIVATE, args.id)
                return
            result = database_backup.restore(PRIVATE, args.id, drill=False)
            print(result["database"], result["tables"])
            return
        while True:
            try:
                cycle(EXCHANGE, PRIVATE)
            except ChannelError as exc:
                if str(exc) != "busy":
                    raise
            time.sleep(5)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Check backup permissions, process lease, isolated target and configuration") from None
