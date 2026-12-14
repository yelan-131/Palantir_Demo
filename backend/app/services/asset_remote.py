"""Private S3 transfers for immutable, tenant-scoped assets. Local mode needs no SDK."""
from __future__ import annotations

import hashlib
import ipaddress
import re
from base64 import b64encode
from contextlib import closing, contextmanager
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit

_CHUNK = 1024 * 1024


class RemoteError(RuntimeError):
    """Safe for callers to report without exposing provider messages or credentials."""


class ObjectMissing(RemoteError):
    """The requested object was absent. Access errors are never treated as absence."""


class IntegrityError(RemoteError):
    """The object or local upload source disagrees with its expected metadata."""


def _settings():
    from app.config import settings
    return settings


def _local_host(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # Single-label service names are common on isolated Docker networks.
        return bool(re.fullmatch(r"[a-z][a-z0-9-]*", host))
    return address.is_loopback or (address.is_private and not address.is_link_local and not address.is_unspecified)


def _safe_path(value):
    return all(part not in {"", ".", ".."} for part in value.split("/")) and not re.search(r"[\\\x00-\x1f\x7f]", value)


def validate_settings(config=None) -> None:
    """Validate configuration locally, including when called during Settings initialization."""
    cfg = _settings() if config is None else config
    if not all(value.strip() for value in (
        cfg.ASSET_S3_ACCESS_KEY, cfg.ASSET_S3_SECRET_KEY, cfg.ASSET_S3_REGION,
        cfg.ASSET_S3_BUCKET, cfg.ASSET_S3_ENDPOINT,
    )):
        raise RemoteError("Incomplete private asset storage settings")
    try:
        url = urlsplit(cfg.ASSET_S3_ENDPOINT)
        host = url.hostname
        if (not host or url.port == 0 or url.username is not None or url.query or url.fragment
                or re.search(r"[\\\s\x00-\x1f\x7f]", cfg.ASSET_S3_ENDPOINT)
                or not (url.scheme == "https" or (
                    url.scheme == "http" and not cfg.IS_PRODUCTION and _local_host(host)))):
            raise ValueError
    except ValueError:
        raise RemoteError("Invalid private asset endpoint. Use HTTPS outside local tests") from None
    prefix = cfg.ASSET_S3_PREFIX.strip("/")
    if (not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", cfg.ASSET_S3_BUCKET)
            or ".." in cfg.ASSET_S3_BUCKET or (prefix and not _safe_path(prefix))):
        raise RemoteError("Invalid private asset bucket or prefix")


@contextmanager
def _object(key, size, sha256):
    cfg = _settings()
    validate_settings(cfg)
    if type(size) is not int or size < 0 or not re.fullmatch(r"[a-fA-F0-9]{64}", sha256 or ""):
        raise IntegrityError("Invalid expected asset size or digest")
    prefix = cfg.ASSET_S3_PREFIX.strip("/")
    full_key = f"{prefix}/{key}" if prefix else key
    if (not re.fullmatch(r"tenants/[1-9][0-9]*/.+", key) or not _safe_path(key)
            or len(full_key.encode("utf-8")) > 1024):
        raise RemoteError("Invalid tenant asset key")
    try:
        import boto3
        from botocore.config import Config

        session = boto3.Session(
            aws_access_key_id=cfg.ASSET_S3_ACCESS_KEY,
            aws_secret_access_key=cfg.ASSET_S3_SECRET_KEY,
            region_name=cfg.ASSET_S3_REGION,
        )
        options = Config(
            signature_version="s3v4", s3={"addressing_style": "path"},
            retries={"mode": "standard", "total_max_attempts": 3},
            connect_timeout=5, read_timeout=60,
            request_checksum_calculation="when_required", response_checksum_validation="when_required",
        )
        with closing(session.client("s3", endpoint_url=cfg.ASSET_S3_ENDPOINT, config=options)) as client:
            yield client, {"Bucket": cfg.ASSET_S3_BUCKET, "Key": full_key}
    except RemoteError:
        raise
    except Exception:
        # SDK exceptions may contain request URLs, credentials, paths or object metadata.
        raise RemoteError("Private asset transfer failed") from None


def _verify(source, target, size, sha256):
    digest = hashlib.sha256()
    total = 0
    while True:
        block = source.read(_CHUNK)
        if not isinstance(block, bytes) or total + len(block) > size:
            raise IntegrityError("Unexpected asset length")
        if not block:
            break
        total += len(block)
        digest.update(block)
        if target is not None:
            remaining = memoryview(block)
            while remaining:
                written = target.write(remaining)
                if not written or not 0 < written <= len(remaining):
                    raise RemoteError("Asset destination did not accept the data")
                remaining = remaining[written:]
    if total != size or digest.hexdigest() != sha256.lower():
        raise IntegrityError("Asset size or SHA-256 mismatch")


def _read(client, address, target, size, sha256):
    from botocore.exceptions import ClientError, IncompleteReadError

    try:
        response = client.get_object(**address)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "NotFound", "404"}:
            raise ObjectMissing("Private asset is missing") from None
        raise
    with closing(response["Body"]) as body:
        if type(response.get("ContentLength")) is not int or response["ContentLength"] != size:
            raise IntegrityError("Unexpected remote asset length")
        try:
            _verify(body, target, size, sha256)
        except IncompleteReadError:
            raise IntegrityError("Incomplete remote asset") from None


def fetch_verified(key: str, target: BinaryIO | None, size: int, sha256: str) -> None:
    """Write to caller-owned staging storage. Discard the staged bytes if verification fails."""
    with _object(key, size, sha256) as (client, address):
        _read(client, address, target, size, sha256)


def put_verified(key: str, path: Path, size: int, sha256: str) -> None:
    """Conditional upload with full readback, safe to retry after an uncertain response."""
    with _object(key, size, sha256) as (client, address):
        from botocore.exceptions import ClientError

        with path.open("rb") as source:
            _verify(source, None, size, sha256)
            for attempt in range(2):
                source.seek(0)
                try:
                    client.put_object(**address, Body=source, ContentLength=size, IfNoneMatch="*",
                                      ChecksumSHA256=b64encode(bytes.fromhex(sha256)).decode("ascii"))
                except ClientError as exc:
                    if exc.response.get("Error", {}).get("Code") not in {
                        "PreconditionFailed", "ConditionalRequestConflict", "409", "412",
                    }:
                        raise
                try:
                    _read(client, address, None, size, sha256)
                    return
                except ObjectMissing:
                    # A competing deletion can race the conditional write. Retry once,
                    # still requiring absence. Existing corrupt bytes are never replaced.
                    if attempt:
                        raise
