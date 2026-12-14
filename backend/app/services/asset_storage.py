"""Private, tenant-bound originals with a local rollback copy.

File references and authorization stay with forms and knowledge documents. Only a
verified receipt can opt an existing reference into remote reads. Receipts never
supply a path, a URL, or a bucket to the storage client.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import tempfile
import unicodedata
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path

from anyio import to_thread
from fastapi import HTTPException
from fastapi.responses import FileResponse

from app.config import settings
from app.services import asset_remote

_BLOCK = 1024 * 1024
_MISSING = "原件不存在或不可访问"
_CORRUPT = "原件校验失败，请核对存储副本"
_UNAVAILABLE = "文件存储暂不可用"


class AssetError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Asset:
    root: Path
    path: Path
    key: str
    requires_receipt: bool = False

    @property
    def receipt(self):
        return self.path.with_name(self.path.name + ".mf.json")


@dataclass(frozen=True)
class Receipt:
    key: str
    size: int
    sha256: str
    mirrored: bool


@contextmanager
def _storage_errors():
    try:
        yield
    except asset_remote.IntegrityError:
        raise AssetError(409, _CORRUPT) from None
    except (FileNotFoundError, asset_remote.ObjectMissing):
        raise AssetError(404, _MISSING) from None
    except (OSError, asset_remote.RemoteError):
        raise AssetError(503, _UNAVAILABLE) from None


def _positive(value):
    if type(value) is not int or not 1 <= value <= 2**31 - 1:
        raise AssetError(404, _MISSING)
    return value


def _regular(path: Path, *, missing_ok=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing_ok:
            return None
        raise AssetError(404, _MISSING) from None
    if not stat.S_ISREG(info.st_mode):
        raise AssetError(404, _MISSING)
    return info


def _directories(asset: Asset, *, create=False):
    # Only the configured root and server-generated subdirectories are allowed.
    folder = asset.root
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise AssetError(404, _MISSING)
    for part in asset.path.parent.relative_to(folder).parts:
        if part in {".", ".."}:
            raise AssetError(404, _MISSING)
        folder = folder / part
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            raise AssetError(404, _MISSING)
        if create:
            folder.mkdir(mode=0o700, exist_ok=True)


def ensure_directory(asset: Asset) -> None:
    with _storage_errors():
        _directories(asset, create=True)


def _asset(root, relative, key, *, requires_receipt=False):
    root = Path(root).absolute()
    asset = Asset(root, root / relative, key, requires_receipt)
    with _storage_errors():
        _directories(asset)
        _regular(asset.path, missing_ok=True)
        _regular(asset.receipt, missing_ok=True)
    return asset


def form_asset(tenant_id: int, form_id: int, field_name: str, file_id: str) -> Asset:
    field_hash = hashlib.sha256(field_name.encode()).hexdigest()[:24]
    return form_asset_by_hash(tenant_id, form_id, field_hash, file_id)


def form_asset_by_hash(tenant_id: int, form_id: int, field_hash: str, file_id: str) -> Asset:
    if (not isinstance(file_id, str) or not re.fullmatch("[0-9a-f]{32}", file_id)
            or not re.fullmatch("[0-9a-f]{24}", field_hash)):
        raise AssetError(404, _MISSING)
    tail = f"{_positive(form_id)}/{field_hash}/{file_id}"
    return _asset(settings.FORM_FILE_STORAGE_DIR, f"{_positive(tenant_id)}/{tail}",
                  f"tenants/{tenant_id}/forms/{tail}")


def source_identity(source_path: str) -> str:
    """Compare legacy database references lexically, without following a filesystem path."""
    # Shared volumes may ignore case and Unicode composition even on a Linux server.
    if source_path.startswith("/"):
        source_path = os.path.normpath("/" + source_path.lstrip("/"))
    return unicodedata.normalize("NFC", source_path).casefold()


def knowledge_asset(tenant_id: int, source_path: str, *, allow_demo=False) -> Asset:
    """Resolve only a source_path from a tenant-authorized document, never a request path."""
    _positive(tenant_id)
    if not isinstance(source_path, str) or not source_path or "\0" in source_path:
        raise AssetError(404, _MISSING)
    root = Path(settings.KNOWLEDGE_STORAGE_DIR).absolute()
    path = Path(source_path)
    if not path.is_absolute() or os.path.normpath("/" + source_path.lstrip("/")) != source_path:
        raise AssetError(404, _MISSING)
    if path.parent == root / "tenants" / str(tenant_id) and re.fullmatch("[a-f0-9]{32}", path.name):
        relative = path.relative_to(root)
    elif path.parent == root and re.fullmatch(r"[A-Za-z0-9._-]+-[a-f0-9]{12}(?:\.[^./\\]+)?", path.name):
        # Historical safe_asset_name format. Its tenant comes from the DB row.
        relative = Path(path.name)
    elif allow_demo and tenant_id == 1:
        from app.services.ai.demo_knowledge_seed import ASSET_DIR
        root = Path(ASSET_DIR).absolute()
        if path.parent != root or path.name.endswith(".mf.json"):
            raise AssetError(404, _MISSING)
        relative = Path(path.name)
    else:
        raise AssetError(404, _MISSING)
    # A legacy file and its case aliases share a single receipt on insensitive volumes.
    # On sensitive volumes a conflicting second payload fails the conditional PUT.
    digest = hashlib.sha256(source_identity(relative.as_posix()).encode()).hexdigest()
    return _asset(root, relative, f"tenants/{tenant_id}/knowledge/{digest}",
                  requires_receipt=len(relative.parts) > 1)


@contextmanager
def _open(path):
    info = _regular(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise AssetError(409, _CORRUPT)
        yield stream


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def receipt_for(asset: Asset, expected_size=None, *, creating=False) -> Receipt | None:
    with _storage_errors():
        _directories(asset)
        if _regular(asset.receipt, missing_ok=True) is None:
            if asset.requires_receipt and not creating:
                raise AssetError(409, _CORRUPT)
            return None
        if creating:
            raise AssetError(409, _CORRUPT)
        with _open(asset.receipt) as stream:
            raw = stream.read(4097)
    try:
        if len(raw) > 4096:
            raise ValueError
        receipt = Receipt(**json.loads(raw.decode("utf-8"), object_pairs_hook=_unique))
        if (receipt.key != asset.key or type(receipt.mirrored) is not bool or type(receipt.size) is not int
                or receipt.size < 0 or (expected_size is not None and expected_size != receipt.size)
                or not re.fullmatch("[0-9a-f]{64}", receipt.sha256)):
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        raise AssetError(409, _CORRUPT) from None
    return receipt


def _remote(receipt):
    return settings.ASSET_STORAGE_MODE == "s3" and receipt is not None and receipt.mirrored


def check_reference(asset: Asset, size: int) -> None:
    """Lightweight reference check during form validation. Do no network I/O."""
    receipt = receipt_for(asset, size)
    if not _remote(receipt):
        with _storage_errors():
            if _regular(asset.path).st_size != size:
                raise AssetError(409, _CORRUPT)


def _local(asset, receipt, expected_size=None, target=None):
    digest = hashlib.sha256()
    size = 0
    limit = receipt.size if receipt else expected_size
    with _storage_errors(), _open(asset.path) as stream:
        while block := stream.read(_BLOCK):
            size += len(block)
            if limit is not None and size > limit:
                raise AssetError(409, _CORRUPT)
            digest.update(block)
            if target is not None:
                target.write(block)
    if (limit is not None and size != limit) or (receipt and receipt.sha256 != digest.hexdigest()):
        raise AssetError(409, _CORRUPT)
    return receipt or Receipt(asset.key, size, digest.hexdigest(), False)


def inspect_local(asset: Asset, size=None) -> Receipt:
    return _local(asset, receipt_for(asset, size), size)


@contextmanager
def _staged(path):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mf-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            yield stream
        finally:
            with suppress(OSError):
                temp.unlink(missing_ok=True)


def register(asset: Asset, *, mirror=None, size=None, creating=False) -> Receipt:
    """Publish the receipt only after the local digest and any required GET agree."""
    previous = receipt_for(asset, size, creating=creating)
    source = _local(asset, previous, size)
    if mirror is None:
        mirror = settings.ASSET_STORAGE_MODE in {"mirror", "s3"}
    with _storage_errors():
        if mirror:
            asset_remote.put_verified(asset.key, asset.path, source.size, source.sha256)
        result = Receipt(asset.key, source.size, source.sha256, mirror or source.mirrored)
        if result != previous:
            with _staged(asset.receipt) as stream:
                stream.write(json.dumps(asdict(result), sort_keys=True).encode())
                stream.flush()
                os.fsync(stream.fileno())
                if previous is None:
                    os.link(stream.name, asset.receipt)
                else:
                    os.replace(stream.name, asset.receipt)
        return result


def fetch(asset: Asset, receipt: Receipt, target=None):
    if not receipt.mirrored or receipt.key != asset.key:
        raise AssetError(409, "尚无已核验的远程副本")
    with _storage_errors():
        asset_remote.fetch_verified(asset.key, target, receipt.size, receipt.sha256)


def restore_missing(asset: Asset, size=None):
    """Recover only absent local bytes, never overwrite a changed original."""
    receipt = receipt_for(asset, size)
    if not receipt or not receipt.mirrored:
        raise AssetError(409, "尚无已核验的远程副本")
    with _storage_errors():
        if _regular(asset.path, missing_ok=True):
            _local(asset, receipt)
            return False
        with _staged(asset.path) as stream:
            fetch(asset, receipt, stream)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(stream.name, asset.path)
        return True


def save_knowledge(tenant_id: int, content: bytes) -> str:
    from uuid import uuid4
    path = Path(settings.KNOWLEDGE_STORAGE_DIR).absolute() / "tenants" / str(_positive(tenant_id)) / uuid4().hex
    asset = knowledge_asset(tenant_id, str(path))
    ensure_directory(asset)
    with _storage_errors():
        if asset.receipt.exists():
            raise AssetError(409, "原件标识已被占用")
        with path.open("xb") as stream:
            try:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
                register(asset, size=len(content), creating=True)
            except BaseException:
                with suppress(OSError):
                    path.unlink()
                raise
    return str(path)


def mark_pending_upload(tenant_id: int, source_path: str) -> None:
    """A commit exception may precede a successful commit. Never move or delete the bytes."""
    asset = knowledge_asset(tenant_id, source_path)
    if not asset.requires_receipt:
        return
    receipt = receipt_for(asset)
    with _storage_errors(), asset.path.with_suffix(".pending").open("x", encoding="ascii") as stream:
        stream.write(receipt.sha256)


def pending_upload(asset: Asset) -> bool:
    """Only recognize a pending marker for the matching intact original and receipt."""
    marker = asset.path.with_suffix(".pending")
    with _storage_errors():
        if _regular(marker, missing_ok=True) is None:
            return False
        with _open(marker) as stream:
            digest = stream.read(65)
    return digest == inspect_local(asset).sha256.encode("ascii")


def _read(asset, target, size=None):
    receipt = receipt_for(asset, size)
    if _remote(receipt):
        fetch(asset, receipt, target)
    else:
        _local(asset, receipt, size, target)


def read_knowledge(tenant_id: int, source_path: str) -> bytes:
    result = io.BytesIO()
    _read(knowledge_asset(tenant_id, source_path, allow_demo=True), result)
    return result.getvalue()


class _VerifiedResponse(FileResponse):
    """Remove the private staging file even when the client disconnects."""
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with suppress(OSError):
                Path(self.path).unlink(missing_ok=True)


async def download_response(asset: Asset, filename: str, size: int, *,
                            media_type="application/octet-stream", headers=None):
    # Never send bytes before the full content has passed verification. The
    # bounded-memory copy is also immune to changes to the original during send.
    try:
        with _storage_errors(), tempfile.NamedTemporaryFile(delete=False) as stream:
            try:
                await to_thread.run_sync(_read, asset, stream, size)
                return _VerifiedResponse(stream.name, filename=filename, media_type=media_type,
                                         headers={"Cache-Control": "private, no-store", **(headers or {})})
            except BaseException:
                with suppress(OSError):
                    os.unlink(stream.name)
                raise
    except AssetError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None
