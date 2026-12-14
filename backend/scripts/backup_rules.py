"""Daily backup slots and local-only retention under the worker's exclusive lease."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re

from scripts import database_backup
from scripts.audit_bundle import publish_new


_LOCAL = timezone(timedelta(hours=8))
_DAY = timedelta(days=1)
_BATCH = 5


def _aware(value):
    if value.utcoffset() is None:
        raise ValueError("Expected a timezone-aware timestamp")
    return value.astimezone(_LOCAL)


def slot(plan, now: datetime, last_slot: str | None) -> tuple[str | None, datetime | None]:
    """Return today's claim, if due, and the next future run in UTC."""
    if plan.enabled is not True:
        return None, None
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", plan.time):
        raise ValueError("Invalid backup time")
    local = _aware(now)
    hour, minute = map(int, plan.time.split(":"))
    due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if last_slot:
        # A future watermark also protects against a clock rollback.
        earliest = date.fromisoformat(last_slot) + _DAY
        if earliest > local.date():
            due = datetime.combine(earliest, due.timetz())
    if plan.updated_at:
        activated = _aware(plan.updated_at)
        if due < activated:
            due = datetime.combine(activated.date(), due.timetz())
            if due < activated:
                due += _DAY
    claim = None
    if due <= local:
        claim = due.date().isoformat()
        due += _DAY
    return claim, due.astimezone(timezone.utc)


@dataclass(frozen=True)
class _Scheduled:
    backup_id: str
    mtime_ns: int
    marker: bytes


def _identity(backup_id, info):
    return (f"v1 {backup_id} {info.st_dev} {info.st_ino} {info.st_size} "
            f"{info.st_mtime_ns} {info.st_ctime_ns} ").encode("ascii")


def _fingerprint(root, backup_id):
    path = database_backup._destination(root, backup_id)
    with database_backup._regular(path, private=True) as source:
        identity = _identity(backup_id, os.fstat(source.fileno()))
        digest = hashlib.file_digest(source, "sha256").hexdigest().encode("ascii")
        if _identity(backup_id, path.lstat()) != identity:
            raise database_backup.BackupError("backup_changed")
    return identity + digest


def _marker(root, backup_id):
    return root / f".{backup_id}.scheduled"


def mark_automatic(root: Path, backup_id: str) -> None:
    """Only called on a freshly created scheduled dump. Never infer origin from age."""
    with database_backup._safe("mark_failed"):
        marker = _fingerprint(root, backup_id)
        with publish_new(_marker(root, backup_id)) as temp:
            temp.write_bytes(marker)


def _read(root, backup_id):
    path = database_backup._destination(root, backup_id)
    with database_backup._regular(_marker(root, backup_id), private=True) as source:
        marker = source.read(512)
    with database_backup._regular(path, private=True) as dump:
        info = os.fstat(dump.fileno())
    prefix = _identity(backup_id, info)
    if marker.startswith(prefix) and re.fullmatch(rb"[a-f0-9]{64}", marker[len(prefix):]):
        return _Scheduled(backup_id, info.st_mtime_ns, marker)
    return None  # changed, migrated or re-imported files have no automatic provenance


def _nanoseconds(value):
    # Avoid floating-point epoch rounding at the retention boundary.
    delta = value - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000


def _selection(root, plan, now):
    if (type(plan.retention_days) is not int or plan.retention_days < 7
            or type(plan.keep_latest) is not int or plan.keep_latest < 2):
        return [], []
    cutoff = _nanoseconds(_aware(now) - timedelta(days=plan.retention_days))
    current = _nanoseconds(now)
    scheduled = []
    for path in root.iterdir():
        match = re.fullmatch(r"\.([a-f0-9]{32})\.scheduled", path.name)
        if match:
            try:
                copy = _read(root, match[1])
            except FileNotFoundError:
                continue  # orphaned marker, never an instruction to remove anything
            if copy and copy.mtime_ns <= current:
                scheduled.append(copy)
    scheduled.sort(key=lambda item: (item.mtime_ns, item.backup_id))
    expired = [item for item in scheduled[:-plan.keep_latest] if item.mtime_ns < cutoff]
    return expired, scheduled[-2:]


def candidates(root: Path, plan, now: datetime) -> list[str]:
    """Cheap preview, including when pruning is disabled. Never hashes dump bodies."""
    with database_backup._safe("preview_failed"):
        return [item.backup_id for item in _selection(root, plan, now)[0]]


def prune(root: Path, plan, now: datetime, matches: Callable[[Path, str], bool]) -> int:
    """Preflight the entire batch, including two retained, authenticated local dumps."""
    if plan.enabled is not True or plan.replicate is not True or plan.prune is not True:
        return 0
    with database_backup._safe("retention_failed"):
        expired, protected = _selection(root, plan, now)
        batch = expired[:_BATCH]
        if not batch:
            return 0
        for item in protected + batch:
            if _fingerprint(root, item.backup_id) != item.marker:
                raise database_backup.BackupError("backup_changed")
            database_backup.verify(root, item.backup_id)
        for item in batch:
            if matches(root, item.backup_id) is not True:
                raise database_backup.BackupError("remote_mismatch")
        # A remote read can take minutes. Recheck the whole selection after I/O.
        if _selection(root, plan, now) != (expired, protected):
            raise database_backup.BackupError("backup_changed")
        for item in batch:
            if _read(root, item.backup_id) != item:
                raise database_backup.BackupError("backup_changed")
            database_backup._destination(root, item.backup_id).unlink()
            _marker(root, item.backup_id).unlink()
        return len(batch)
