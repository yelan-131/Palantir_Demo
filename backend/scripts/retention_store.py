"""Private, single-writer catalogue for monthly audit copies. POSIX local storage only."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from scripts.audit_bundle import archive_key


class StoreError(RuntimeError):
    """Only fixed, non-sensitive diagnostic codes reach the operator."""


def _check(path, *, directory=False):
    info = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if (not check(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise StoreError("unsafe_permissions")
    return info.st_size


def _signature(data):
    secret = hmac.digest(archive_key(), b"ManuFoundry retention catalogue v1", "sha256")
    body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(secret, body, hashlib.sha256).hexdigest()


@contextmanager
def locked(root: Path, tenant_id: int, *, write: bool):
    """No lock file or catalogue is created by a preview."""
    import fcntl

    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise StoreError("invalid_root")
    _check(root, directory=True)
    directory = root / f"tenant-{tenant_id}"
    if write:
        archive_key()
        directory.mkdir(mode=0o700, exist_ok=True)
    elif not directory.exists() and not directory.is_symlink():
        yield None
        return
    _check(directory, directory=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StoreError("busy") from None
        yield Catalogue(directory, fd, tenant_id)
    finally:
        os.close(fd)


class Catalogue:
    """Store references, counters and timestamps only. Never store audit payloads or keys."""

    def __init__(self, directory, fd, tenant_id):
        self.directory, self.fd = directory, fd
        self.path = directory / "catalogue.json"
        self.data = dict(version=1, tenant_id=tenant_id, sequence=0, months={}, last_run=None)
        if self.path.exists() or self.path.is_symlink():
            _check(self.path)
            try:
                raw = json.loads(self.path.read_bytes())
                value = raw["data"]
                valid = (hmac.compare_digest(_signature(value), raw["mac"])
                         and value["version"] == 1 and value["tenant_id"] == tenant_id)
            except (KeyError, ValueError, TypeError, RecursionError):
                valid = False
            if not valid:
                raise StoreError("catalogue_or_key_mismatch")
            self.data = value
        elif any(directory.glob("*.mfa")):
            raise StoreError("missing_catalogue")

    def save(self):
        data = dict(data=self.data, mac=_signature(self.data))
        fd, path = tempfile.mkstemp(dir=self.directory, prefix=".catalogue-")
        try:
            with os.fdopen(fd, "w") as out:
                json.dump(data, out, sort_keys=True)
                out.flush()
                os.fsync(out.fileno())
            os.replace(path, self.path)
            os.fsync(self.fd)
        finally:
            Path(path).unlink(missing_ok=True)

    def file(self, month, digest):
        return self.directory / f"{month}-{digest}.mfa"

    def faults(self):
        """Cheap checks each run. Authentication and source checks rotate by month."""
        invalid = {}
        for month, entry in self.data["months"].items():
            for digest, size in entry["copies"].items():
                try:
                    if _check(self.file(month, digest)) == size:
                        continue
                except (OSError, StoreError):
                    pass
                invalid.setdefault(month, []).append(digest)
        return invalid

    def publish(self, scratch: Path, month: str, digest: str):
        destination = self.file(month, digest)
        os.link(scratch, destination)  # never replace a file, even after an interrupted run
        os.fsync(self.fd)
        return _check(destination)

    def size(self, month, digest):
        return _check(self.file(month, digest))
