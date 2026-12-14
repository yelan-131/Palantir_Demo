"""Authenticated compressed audit files. No database connection or application secrets."""
from __future__ import annotations

import gzip
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


_MAGIC = b"MFAUDIT\x01"
_CHUNK = 1024 * 1024


class ArchiveError(RuntimeError):
    """Safe aggregate diagnostic for CLI output."""


def archive_key():
    raw = os.environ.get("AUDIT_ARCHIVE_KEY", "")
    if not re.fullmatch("[0-9a-fA-F]{64}", raw):
        raise ArchiveError("Set AUDIT_ARCHIVE_KEY to a separate 32-byte random key in hexadecimal")
    return bytes.fromhex(raw)


@contextmanager
def publish_new(destination: Path):
    """Publish a fully checked file atomically, without replacing a concurrent writer."""
    if destination.exists() or destination.is_symlink():
        raise ArchiveError("Destination already exists")
    fd, name = tempfile.mkstemp(dir=destination.parent, prefix=".audit-")
    os.close(fd)
    temporary = Path(name)
    try:
        yield temporary
        with temporary.open("rb") as contents:
            os.fsync(contents.fileno())
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def encrypted_output(path: Path):
    """Write gzip as one AES-256-GCM message, with a fresh 96-bit nonce per file."""
    nonce = os.urandom(12)
    cipher = Cipher(algorithms.AES(archive_key()), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(_MAGIC)
    with path.open("wb") as output:
        output.write(_MAGIC + nonce)

        class Sink:
            def write(self, data):
                output.write(cipher.update(data))
                return len(data)

        with gzip.GzipFile(filename="", fileobj=Sink(), mode="wb", mtime=0) as compressed:
            yield compressed
        output.write(cipher.finalize())
        output.write(cipher.tag)


@contextmanager
def authenticated_input(path: Path):
    """Never parse, decompress or publish unauthenticated data."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as source, tempfile.TemporaryFile(dir=path.parent) as staging:
        info = os.fstat(source.fileno())
        remaining = info.st_size - len(_MAGIC) - 12 - 16
        if not stat.S_ISREG(info.st_mode) or remaining <= 0 or source.read(len(_MAGIC)) != _MAGIC:
            raise ArchiveError("Invalid audit archive")
        nonce = source.read(12)
        cipher = Cipher(algorithms.AES(archive_key()), modes.GCM(nonce)).decryptor()
        cipher.authenticate_additional_data(_MAGIC)
        while remaining:
            block = source.read(min(remaining, _CHUNK))
            if not block:
                raise ArchiveError("Truncated audit archive")
            remaining -= len(block)
            staging.write(cipher.update(block))
        try:
            staging.write(cipher.finalize_with_tag(source.read(16)))
        except (InvalidTag, ValueError):
            raise ArchiveError("Archive authentication failed. Check integrity and key") from None
        if source.read(1):
            raise ArchiveError("Archive changed during verification")
        staging.seek(0)
        with gzip.GzipFile(fileobj=staging, mode="rb") as compressed:
            yield compressed
