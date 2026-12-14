"""Tenant-scoped form attachments, served only through authenticated APIs."""
import asyncio
import json
import os
import stat
from contextlib import suppress
from dataclasses import replace
from tempfile import NamedTemporaryFile
import re
from pathlib import Path
from uuid import uuid4
from fastapi import HTTPException
from app.config import settings
from app.services import asset_storage

GROUPS = {'图片': ['.png','.jpg','.jpeg','.gif','.webp'], 'pdf':['.pdf'], 'office':['.doc','.docx','.xls','.xlsx','.ppt','.pptx'], '日志文件':['.log','.txt']}

def allowed_extensions(text):
    result=[]
    for part in re.split(r'[,，、;；\s]+', text or ''):
        if not part: continue
        result.extend(GROUPS.get(part.lower(), [part.lower() if part.startswith('.') or '/' in part else '.'+part.lower()]))
    return result

def check_file(name, size, rules):
    if size > min(int(rules.get('maxFileSize') or 20),200)*1024*1024:
        raise HTTPException(422, '附件超过允许的单个文件大小')
    allowed=allowed_extensions(rules.get('fileTypes'))
    suffix=Path(name).suffix.lower()
    if allowed and suffix not in allowed:
        from mimetypes import guess_type
        mime=guess_type(name)[0] or 'application/octet-stream'
        if mime not in allowed and not any(item.endswith('/*') and mime.startswith(item[:-1]) for item in allowed):
            raise HTTPException(422, '附件类型不在允许范围内')

def directory(tenant_id, form_id, field_name):
    # Field names are never interpolated into filesystem paths.
    import hashlib
    key=hashlib.sha256(field_name.encode()).hexdigest()[:24]
    return Path(settings.FORM_FILE_STORAGE_DIR)/str(int(tenant_id))/str(int(form_id))/key


_PUBLIC_KEYS = ("id", "name", "size", "content_type")
_INFO_LIMIT = 16 * 1024


def _file_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise HTTPException(404, "附件不存在")
    return value


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value))


def _valid_name(name):
    return _text(name, 200) and name not in {".", ".."} and "/" not in name and "\\" not in name


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def read_info(asset: asset_storage.Asset) -> tuple[dict, asset_storage.Asset]:
    """Read only the original JSON descriptor. Never interpret it as a storage locator."""
    file_id = _file_id(asset.path.name)
    path = asset.path.with_suffix(".json")
    try:
        if path.name != f"{file_id}.json" or path.parent.is_symlink():
            raise ValueError
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > _INFO_LIMIT:
            raise ValueError
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                raise ValueError
            raw = stream.read(_INFO_LIMIT + 1)
        if len(raw) > _INFO_LIMIT:
            raise ValueError
        info = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
        if (not isinstance(info, dict) or info.get("id") != file_id or not _valid_name(info.get("name"))
                or not _text(info.get("content_type"), 512)
                or type(info.get("size")) is not int or not 0 <= info["size"] <= 200 * 1024 * 1024
                or type(info.get("owner_id")) is not int or info["owner_id"] <= 0):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        raise HTTPException(404, "附件不存在") from None
    if "receipt_required" in info:
        receipt = path.with_suffix(".mf.json")
        if info["receipt_required"] is not True or not receipt.is_file() or receipt.is_symlink():
            raise HTTPException(409, "附件校验记录缺失或损坏")
        asset = replace(asset, requires_receipt=True)
    elif asset.receipt.exists():
        asset = replace(asset, requires_receipt=True)
    return {key: info[key] for key in (*_PUBLIC_KEYS, "owner_id")}, asset


def attachment(tenant_id, form_id, field_name, file_id):
    """Validate a reference locally, even when the payload is stored remotely."""
    try:
        asset = asset_storage.form_asset(tenant_id, form_id, field_name, _file_id(file_id))
        info, asset = read_info(asset)
        asset_storage.check_reference(asset, info["size"])
        return info, asset
    except asset_storage.AssetError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None


def metadata(tenant_id, form_id, field_name, file_id):
    info, asset = attachment(tenant_id, form_id, field_name, file_id)
    return info, asset.path


def _publish_info(path: Path, info: dict) -> None:
    # A hard link publishes the complete file atomically and fails if another
    # writer already published this ID. replace() would clobber the prior file.
    temporary = NamedTemporaryFile(dir=path.parent, prefix=".upload-", delete=False)
    try:
        with temporary:
            temporary.write(json.dumps(info, ensure_ascii=False).encode("utf-8"))
        os.link(temporary.name, path)
    finally:
        with suppress(OSError):
            os.unlink(temporary.name)


async def save(file, tenant_id, form_id, field_name, uid, rules):
    created = registering = False
    try:
        if type(uid) is not int or uid <= 0:
            raise HTTPException(403, "需要有效的附件上传用户")
        name = (file.filename or "attachment").replace("\\", "/").split("/")[-1][:200]
        content_type = file.content_type or "application/octet-stream"
        if not _valid_name(name) or not _text(content_type, 512):
            raise HTTPException(422, "附件名称或类型无效")
        check_file(name, 0, rules)
        file_id = uuid4().hex
        asset = asset_storage.form_asset(tenant_id, form_id, field_name, file_id)
        asset_storage.ensure_directory(asset)
        descriptor = asset.path.with_suffix(".json")
        for existing in (descriptor, asset.receipt):
            try:
                existing.lstat()
            except FileNotFoundError:
                continue
            raise HTTPException(409, "附件标识已被占用")
        size = 0
        with asset.path.open("xb") as stream:
            created = True
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                check_file(name, size, rules)
                stream.write(chunk)
        info = {"id": file_id, "name": name, "size": size, "content_type": content_type, "owner_id": uid}
        registering = True
        # Cancellation cannot stop a worker thread. Wait until it has stopped
        # writing its receipt before removing this upload's private files.
        task = asyncio.create_task(asyncio.to_thread(asset_storage.register, asset, size=size))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise
        _publish_info(descriptor, {**info, "receipt_required": True})
        created = False
        return {key: info[key] for key in _PUBLIC_KEYS}
    except asset_storage.AssetError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None
    except FileExistsError:
        raise HTTPException(409, "附件标识已被占用") from None
    except OSError:
        raise HTTPException(503, "附件存储暂不可用") from None
    finally:
        if created:
            if registering:
                with suppress(OSError):
                    asset.receipt.unlink(missing_ok=True)
            with suppress(OSError):
                asset.path.unlink(missing_ok=True)
        await file.close()


def validate_value(value, *, tenant_id, form_id, field_name, uid, rules, existing=None):
    if not isinstance(value, list) or len(value) > int(rules.get("maxFiles") or 5):
        raise HTTPException(422, "附件数量或格式不符合配置")
    old_ids = {item["id"] for item in (existing if isinstance(existing, list) else [])
               if isinstance(item, dict) and isinstance(item.get("id"), str)}
    result = []
    for item in value:
        if not isinstance(item, dict):
            raise HTTPException(422, "附件格式无效")
        if item.get("uploading"):
            raise HTTPException(422, "请等待附件上传完成后再保存")
        info, _ = metadata(tenant_id, form_id, field_name, item.get("id"))
        if info["owner_id"] != uid and info["id"] not in old_ids:
            raise HTTPException(403, "不能关联其他用户尚未授权的附件")
        check_file(info["name"], info["size"], rules)
        result.append({key: info[key] for key in _PUBLIC_KEYS})
    return result
