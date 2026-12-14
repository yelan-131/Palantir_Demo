"""Worker-only S3 replication for authenticated, immutable PostgreSQL dumps."""
from __future__ import annotations

from contextlib import closing, contextmanager, suppress
from datetime import timezone
import hashlib
from heapq import nlargest
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from scripts import database_backup


_PART = 64 * 1024 * 1024
_MAX = _PART * 10_000
_READ = 1024 * 1024
_FILE = re.compile(r"([0-9a-f]{32})\.dump\.enc")


class RemoteError(RuntimeError):
    """Never expose provider errors, bucket names or credentials."""


@contextmanager
def _safe():
    try:
        yield
    except Exception:
        raise RemoteError("remote_operation_failed") from None


def _settings():
    endpoint = os.environ["BACKUP_S3_ENDPOINT"]
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" and not (
            parsed.scheme == "http" and os.getenv("BACKUP_S3_ALLOW_HTTP") == "true")
            or not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.port == 0):
        raise ValueError
    bucket = os.environ["BACKUP_S3_BUCKET"]
    prefix = os.getenv("BACKUP_S3_PREFIX", "database")
    if (not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
            or not re.fullmatch(r"[A-Za-z0-9_./-]{1,512}", prefix)
            or any(part in ("", ".", "..") for part in prefix.split("/"))):
        raise ValueError
    keys = os.environ["BACKUP_S3_ACCESS_KEY"], os.environ["BACKUP_S3_SECRET_KEY"]
    if not all(keys):
        raise ValueError
    return endpoint, bucket, prefix + "/", keys


def configured() -> bool:
    try:
        _settings()
        return True
    except (KeyError, ValueError):
        return False


@contextmanager
def _store():
    endpoint, bucket, prefix, keys = _settings()
    import boto3
    from botocore.config import Config

    config = Config(signature_version="s3v4", s3={"addressing_style": "path"},
                    connect_timeout=5, read_timeout=60, retries={"total_max_attempts": 3, "mode": "standard"},
                    request_checksum_calculation="when_required")
    with closing(boto3.client("s3", config=config, endpoint_url=endpoint,
                              region_name=os.getenv("BACKUP_S3_REGION", "us-east-1"),
                              aws_access_key_id=keys[0], aws_secret_access_key=keys[1])) as client:
        yield client, bucket, prefix


def _read(client, target, *, output=None, expected=None):
    response = client.get_object(**target)
    with closing(response["Body"]) as body:
        size = response["ContentLength"]
        if not 0 < size <= _MAX or (expected is not None and size != expected):
            raise ValueError
        if output is not None:
            fs = os.fstatvfs(output.fileno())
            if fs.f_bavail * fs.f_frsize < 2 * size:
                raise ValueError
        digest = hashlib.sha256()
        remaining = size
        while remaining:
            block = body.read(min(_READ, remaining))
            if not block or len(block) > remaining:
                raise ValueError
            remaining -= len(block)
            digest.update(block)
            if output is not None:
                output.write(block)
        if body.read(1):
            raise ValueError
        return digest.digest()


def _exists(client, target):
    try:
        return client.head_object(**target)["ContentLength"]
    except Exception as exc:
        if getattr(exc, "response", {}).get("Error", {}).get("Code") in ("404", "NoSuchKey"):
            return None
        raise


def _upload(client, target, source, size):
    # Conditional publication is required even after a negative HEAD. Never
    # retry a failed conditional write as an unconditional transfer.
    if size <= _PART:
        client.put_object(**target, Body=source, ContentLength=size, IfNoneMatch="*")
        return
    transfer = dict(target, UploadId=client.create_multipart_upload(**target)["UploadId"])
    try:
        parts = []
        remaining = size
        while remaining:
            length = min(remaining, _PART)
            block = source.read(length)
            if len(block) != length:
                raise ValueError
            number = len(parts) + 1
            result = client.upload_part(**transfer, Body=block, PartNumber=number)
            parts.append(dict(PartNumber=number, ETag=result["ETag"]))
            remaining -= length
            del block
        client.complete_multipart_upload(**transfer, MultipartUpload={"Parts": parts}, IfNoneMatch="*")
    except Exception:
        with suppress(Exception):
            client.abort_multipart_upload(**transfer)
        raise


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def _compare(root, backup_id, *, upload):
    path = database_backup._destination(root, backup_id)
    with database_backup._regular(path, private=True) as source:
        info = os.fstat(source.fileno())
        if not 0 < info.st_size <= _MAX:
            raise ValueError
        if upload:
            database_backup.verify(root, backup_id)
            if _identity(info) != _identity(path.lstat()):
                raise ValueError
        with _store() as (client, bucket, prefix):
            target = dict(Bucket=bucket, Key=prefix + path.name)
            size = _exists(client, target)
            if upload and size is None:
                _upload(client, target, source, info.st_size)
                source.seek(0)
            elif size != info.st_size:
                return False
            remote = _read(client, target, expected=info.st_size)
            local = hashlib.file_digest(source, "sha256").digest()
            return local == remote and _identity(info) == _identity(path.lstat())


def replicate(root: Path, backup_id: str) -> None:
    """Verify first. A preexisting object is reusable only after full readback."""
    with _safe():
        if not _compare(root, backup_id, upload=True):
            raise ValueError


def matches(root: Path, backup_id: str) -> bool:
    """Require a fresh positive result in addition to local verification before pruning."""
    with _safe():
        return _compare(root, backup_id, upload=False)


def fetch(root: Path, backup_id: str) -> None:
    """Authenticate the downloaded ID and contents before atomic local publication."""
    with _safe():
        path = database_backup._destination(root, backup_id)
        if path.exists() or path.is_symlink():
            raise FileExistsError
        with tempfile.TemporaryDirectory(dir=root, prefix=".incoming-") as stage:
            staged = Path(stage) / path.name
            with _store() as (client, bucket, prefix), staged.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                _read(client, dict(Bucket=bucket, Key=prefix + path.name), output=output)
                output.flush()
                os.fsync(output.fileno())
            database_backup.verify(Path(stage), backup_id)
            os.link(staged, path)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def catalog() -> list[dict]:
    """Return only object metadata. Listing an object does not certify it."""
    with _safe(), _store() as (client, bucket, prefix):
        def copies():
            pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
            for page in pages:
                for row in page.get("Contents", []):
                    key = row["Key"]
                    match = _FILE.fullmatch(key.removeprefix(prefix))
                    if key.startswith(prefix) and match and 0 < row["Size"] <= _MAX:
                        yield dict(id=match[1], created_at=row["LastModified"].astimezone(timezone.utc),
                                   size=row["Size"])

        return nlargest(100, copies(), key=lambda c: (c["created_at"], c["id"]))
