"""Private form attachments. All files are synthetic and storage calls are local doubles."""
import asyncio
import json
import threading
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest
from fastapi import HTTPException, UploadFile

from app.api import forms, semantic_assets
from app.services import asset_storage, form_files, ontology_record_service, records


FILE_ID = "a" * 32
SCOPE = (3, 8, "evidence")
INFO = {"id": FILE_ID, "name": "附件.txt", "size": 5, "content_type": "application/octet-stream"}
PRIVATE = {**INFO, "owner_id": 7}


@pytest.fixture
def asset(tmp_path, monkeypatch):
    monkeypatch.setattr(form_files.settings, "FORM_FILE_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(form_files, "uuid4", lambda: UUID(hex=FILE_ID))
    monkeypatch.setattr(asset_storage, "register", Mock())
    monkeypatch.setattr(asset_storage, "check_reference", Mock())
    monkeypatch.setattr(asset_storage, "download_response", AsyncMock(return_value="downloaded"))
    target = asset_storage.form_asset(*SCOPE, FILE_ID)
    assert target.path == form_files.directory(*SCOPE) / FILE_ID
    target.path.parent.mkdir(parents=True, exist_ok=True)
    return target


def upload(data=b"hello"):
    return UploadFile(BytesIO(data), filename="../附件.txt")


@pytest.mark.asyncio
async def test_registration_precedes_publication_and_value_checks_need_no_payload(asset):
    descriptor = asset.path.with_suffix(".json")
    caller = threading.get_ident()

    def register(target, *, size):
        assert threading.get_ident() != caller
        assert target.path.read_bytes() == b"hello"
        assert not descriptor.exists()
        target.receipt.write_text("private receipt")

    asset_storage.register.side_effect = register
    source = upload()
    assert await form_files.save(source, *SCOPE, 7, {"fileTypes": "txt"}) == INFO
    assert source.file.closed and json.loads(descriptor.read_text()) == {**PRIVATE, "receipt_required": True}
    asset_storage.register.assert_called_once()
    asset.path.unlink()  # In remote mode only the descriptor and receipt may remain.
    descriptor.write_text(json.dumps({**PRIVATE, "bucket": "secret", "key": "private"}))
    assert form_files.metadata(*SCOPE, FILE_ID) == (PRIVATE, asset.path)
    asset_storage.check_reference.assert_called_once_with(replace(asset, requires_receipt=True), 5)
    params = dict(tenant_id=3, form_id=8, field_name="evidence", uid=9, rules={})
    with pytest.raises(HTTPException) as error:
        form_files.validate_value([INFO], **params)
    assert error.value.status_code == 403
    assert form_files.validate_value([{**INFO, "name": "forged"}], existing=[INFO], **params) == [INFO]
    asset_storage.download_response.assert_not_awaited()
    for scope in [(4, 8, "evidence"), (3, 9, "evidence"), (3, 8, "other")]:
        with pytest.raises(HTTPException):
            form_files.metadata(*scope, FILE_ID)


@pytest.mark.parametrize("bad", [
    b"{", b"[]", b"\xff", b"x" * 17000, b'{"id":1,"id":2}',
    {"id": "b" * 32}, {"size": True}, {"size": -1}, {"size": "5"},
    {"owner_id": True}, {"owner_id": None}, {"name": "../other"}, {"name": "x\r\ny"},
    {"name": []}, {"content_type": {}},
])
def test_bad_descriptors_are_not_used_for_authorization(asset, bad):
    path = asset.path.with_suffix(".json")
    path.write_bytes(bad if isinstance(bad, bytes) else json.dumps({**PRIVATE, **bad}).encode())
    with pytest.raises(HTTPException) as error:
        form_files.metadata(*SCOPE, FILE_ID)
    assert error.value.status_code == 404
    asset_storage.check_reference.assert_not_called()


def test_symlink_or_invalid_reference_is_rejected(asset):
    descriptor = asset.path.with_suffix(".json")
    prior = descriptor.with_suffix(".old")
    prior.write_text(json.dumps(PRIVATE))
    descriptor.symlink_to(prior)
    with pytest.raises(HTTPException):
        form_files.metadata(*SCOPE, FILE_ID)
    descriptor.unlink()
    descriptor.write_text(prior.read_text())
    asset.path.symlink_to(prior)
    with pytest.raises(HTTPException):
        form_files.metadata(*SCOPE, FILE_ID)
    asset_storage.check_reference.assert_not_called()
    asset.path.unlink()
    asset_storage.check_reference.side_effect = asset_storage.AssetError(409, "附件校验失败")
    with pytest.raises(HTTPException) as error:
        form_files.metadata(*SCOPE, FILE_ID)
    assert error.value.status_code == 409 and error.value.detail == "附件校验失败"


@pytest.mark.asyncio
@pytest.mark.parametrize("collision", ["body", "descriptor", "receipt", "dangling"])
async def test_collision_never_truncates_or_removes_old_files(asset, collision):
    path = {"body": asset.path, "descriptor": asset.path.with_suffix(".json"),
            "receipt": asset.receipt, "dangling": asset.path.with_suffix(".json")}[collision]
    if collision == "dangling":
        path.symlink_to(path.parent / "absent")
    else:
        path.write_bytes(b"original")
    source = upload()
    with pytest.raises(HTTPException):
        await form_files.save(source, *SCOPE, 7, {})
    assert source.file.closed
    assert path.is_symlink() if collision == "dangling" else path.read_bytes() == b"original"
    asset_storage.register.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["limit", "register", "publish"])
async def test_failed_upload_cleans_only_new_files(asset, failure):
    descriptor = asset.path.with_suffix(".json")

    def register(target, *, size):
        target.receipt.write_bytes(b"receipt")
        if failure == "register":
            raise asset_storage.AssetError(503, "暂不可用")
        descriptor.write_bytes(b"other writer")

    asset_storage.register.side_effect = register
    source = upload(b"x" * (1024 * 1024 + 1) if failure == "limit" else b"hello")
    with pytest.raises(HTTPException) as error:
        await form_files.save(source, *SCOPE, 7, {"maxFileSize": 1})
    assert error.value.status_code == {"limit": 422, "register": 503, "publish": 409}[failure]
    assert source.file.closed and not asset.path.exists() and not asset.receipt.exists()
    if failure == "publish":
        assert descriptor.read_bytes() == b"other writer"
    else:
        assert not descriptor.exists()
    assert not list(asset.path.parent.glob(".upload-*"))


@pytest.mark.asyncio
async def test_cancelled_request_waits_for_receipt_before_cleanup(asset):
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def register(target, *, size):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=5)
        target.receipt.write_bytes(b"late receipt")

    asset_storage.register.side_effect = register
    task = asyncio.create_task(form_files.save(upload(), *SCOPE, 7, {}))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not asset.receipt.exists() and not asset.path.exists() and not asset.path.with_suffix(".json").exists()


@pytest.fixture
def access(asset, monkeypatch):
    asset.path.with_suffix(".json").write_text(json.dumps(PRIVATE))
    form = SimpleNamespace(id=8, tenant_id=3)
    field = SimpleNamespace(field_name="evidence", field_type="json", archived=False,
                            required=False, ui_config={"controlType": "upload"})
    raw = {"id": 12, "data": {"evidence": [INFO]}}
    projected = {**raw, "field_states": {"evidence": {"visible": True}}}
    monkeypatch.setattr(forms, "_runtime_form_fields", AsyncMock(return_value=[field]))
    monkeypatch.setattr(forms, "allowed_form_fields", AsyncMock(return_value={"evidence"}))
    monkeypatch.setattr(records, "require_form_permission", AsyncMock())
    monkeypatch.setattr(records, "read_raw", AsyncMock(return_value=raw))
    monkeypatch.setattr(records, "require_record_permission", AsyncMock())
    monkeypatch.setattr(records, "project_record", AsyncMock(return_value=projected))
    return SimpleNamespace(form=form, field=field, raw=raw, projected=projected,
                           db=SimpleNamespace(get=AsyncMock(return_value=form)), user={"uid": 9, "tenant_id": 3})


@pytest.mark.asyncio
async def test_download_requires_owner_or_authorized_record_and_sends_private_headers(asset, access):
    args = (8, "evidence", FILE_ID)
    with pytest.raises(HTTPException) as error:
        await forms.download_form_file(*args, db=access.db, user=access.user)
    assert error.value.status_code == 403
    asset_storage.download_response.assert_not_awaited()
    assert await forms.download_form_file(*args, record_id=12, db=access.db, user=access.user) == "downloaded"
    records.require_record_permission.assert_awaited_once_with(access.db, access.user, access.form, "view", access.raw)
    asset_storage.download_response.assert_awaited_once_with(
        asset, INFO["name"], 5, media_type="application/octet-stream",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
    assert await forms.download_form_file(*args, db=access.db, user={**access.user, "uid": 7}) == "downloaded"


@pytest.mark.asyncio
@pytest.mark.parametrize("denied", ["tenant", "row", "field", "hidden", "masked", "unlinked"])
async def test_rejected_record_never_reaches_storage(access, denied):
    if denied == "tenant":
        access.user["tenant_id"] = 4
    if denied == "row":
        records.require_record_permission.side_effect = HTTPException(403)
    if denied == "field":
        forms.allowed_form_fields.return_value = set()
    if denied == "hidden":
        access.projected["field_states"]["evidence"]["visible"] = False
    if denied == "masked":
        access.projected["field_states"]["evidence"]["masked"] = True
    if denied == "unlinked":
        access.projected["data"] = {}
    with pytest.raises(HTTPException) as error:
        await forms.download_form_file(8, "evidence", FILE_ID, 12, access.db, access.user)
    assert error.value.status_code in {403, 404}
    asset_storage.check_reference.assert_not_called()
    asset_storage.download_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_to_readonly_field_is_denied(access):
    access.projected["field_states"]["evidence"]["readonly"] = True
    file = upload()
    try:
        with pytest.raises(HTTPException) as error:
            await forms.upload_form_file(8, "evidence", file, 12, access.db, access.user)
        assert error.value.status_code == 403
        asset_storage.register.assert_not_called()
    finally:
        await file.close()


@pytest.mark.asyncio
async def test_ontology_download_uses_authorized_field_binding(asset, access, monkeypatch):
    view = SimpleNamespace(form=access.form, fields=[access.field], properties={"proof": "evidence"})
    item = {"values": {"proof": [INFO]}}
    monkeypatch.setattr(ontology_record_service, "_published_type", AsyncMock())
    monkeypatch.setattr(ontology_record_service, "_active_views", AsyncMock())
    monkeypatch.setattr(ontology_record_service, "_find_instance",
                        AsyncMock(return_value=(view, item, set(), access.raw)))
    download = semantic_assets.download_ontology_instance_attachment
    args = (1, "proof", FILE_ID, "key", access.db, access.user)
    access.field.ui_config["rules"] = {"visible": {"enabled": False}}
    with pytest.raises(HTTPException) as error:
        await download(*args)
    assert error.value.status_code == 404
    asset_storage.check_reference.assert_not_called()
    del access.field.ui_config["rules"]
    assert await download(*args) == "downloaded"
    asset_storage.download_response.assert_awaited_once_with(
        asset, INFO["name"], 5, media_type="application/octet-stream",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
