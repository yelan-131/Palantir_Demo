"""Private local POSIX exchange. Only rules, requests and aggregate receipts cross it."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

_NAMES = {"policy.json", "request.json", "report.json"}
_LIMIT = 2 * 1024 * 1024


class ChannelError(RuntimeError):
    """Safe failure code. Do not send OS exceptions, credentials or paths to clients."""


def _directory(root, tenant_id):
    if type(tenant_id) is not int or not 0 < tenant_id <= 2**31 - 1 or os.name != "posix":
        raise ChannelError("invalid_scope")
    if not root.is_absolute() or root.resolve(strict=True) != root or root.stat().st_mode & 0o002:
        raise ChannelError("unsafe_root")
    directory = root / f"tenant-{tenant_id}"
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o007:
        raise ChannelError("unsafe_directory")
    # A control directory must never double as a cold tree or contain payload files.
    for path in directory.iterdir():
        if (not stat.S_ISREG(path.lstat().st_mode)
                or (path.name not in _NAMES and path.name != ".watch.lock" and not path.name.startswith(".channel-"))):
            raise ChannelError("unexpected_entry")
    return directory


@contextmanager
def _exclusive(fd):
    import fcntl
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ChannelError("busy") from None
    yield  # closing the caller-owned descriptor always releases the lock


@contextmanager
def worker_lease(root: Path, tenant_id: int):
    directory = _directory(root, tenant_id)
    fd = os.open(directory / ".watch.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ChannelError("unsafe_lease")
        with _exclusive(fd):
            yield
    finally:
        os.close(fd)


def _objects(items):
    value = dict(items)
    if len(value) != len(items):
        raise ChannelError("duplicate_fields")
    return value


class _Exchange:
    def __init__(self, directory, fd):
        self.directory, self._fd = directory, fd

    def _raw(self, name):
        if name not in _NAMES:
            raise ChannelError("invalid_name")
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self._fd)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o007:
                raise ChannelError("unsafe_file")
            data = stream.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise ChannelError("oversize")
        return data

    def revision(self):
        raw = self._raw("policy.json")
        if raw is None:
            raise ChannelError("missing_policy")
        return hashlib.sha256(raw).hexdigest()

    def read(self, name):
        raw = self._raw(name)
        if raw is None:
            return None
        try:
            data = json.loads(raw.decode(), object_pairs_hook=_objects)
            if not isinstance(data, dict):
                raise ChannelError("invalid_file")
            return data
        except (ValueError, RecursionError):
            raise ChannelError("invalid_file") from None

    def write(self, name, value):
        if name not in _NAMES or not isinstance(value, dict):
            raise ChannelError("invalid_output")
        raw = json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
        if len(raw) > _LIMIT:
            raise ChannelError("oversize")
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".channel-")
        try:
            with os.fdopen(fd, "wb") as out:
                if os.fstat(self._fd).st_mode & stat.S_IWGRP:
                    os.fchmod(fd, 0o660)
                out.write(raw)
                out.flush()
                os.fsync(fd)
            os.replace(tmp, name, dst_dir_fd=self._fd)
            os.fsync(self._fd)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def remove(self, name):
        if name != "request.json":
            raise ChannelError("invalid_removal")
        os.unlink(name, dir_fd=self._fd)
        os.fsync(self._fd)


@contextmanager
def channel(root: Path, tenant_id: int):
    try:
        directory = _directory(root, tenant_id)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with _exclusive(fd):
                yield _Exchange(directory, fd)
        finally:
            os.close(fd)
    except (OSError, RuntimeError) as exc:
        if isinstance(exc, ChannelError):
            raise
        raise ChannelError("unavailable") from None
