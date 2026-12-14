"""Synthetic file fixtures only. The optional live test is restricted to loopback MinIO."""

import hashlib
import json
import os
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException, UploadFile
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.services import asset_storage as store, asset_remote as remote, form_files
from scripts.manage_assets import manage_assets, parse_args


@pytest.fixture
def roots(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "FORM_FILE_STORAGE_DIR", str(tmp_path / "forms"))
    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_DIR", str(tmp_path / "docs"))
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "local")
    return tmp_path


@pytest.fixture
def bucket(roots, monkeypatch):
    blobs = {}

    def put(key, path, size, sha256):
        blobs.setdefault(key, path.read_bytes())
        get(key, None, size, sha256)

    def get(key, target, size, sha256):
        if key not in blobs:
            raise remote.ObjectMissing()
        remote._verify(BytesIO(blobs[key]), target, size, sha256)

    monkeypatch.setattr(remote, "put_verified", put)
    monkeypatch.setattr(remote, "fetch_verified", get)
    monkeypatch.setattr(remote, "validate_settings", lambda: None)
    return blobs


@pytest_asyncio.fixture
async def sessions(roots):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory.begin() as db:
        for statement in (
            "CREATE TABLE tenants(id integer primary key)",
            "CREATE TABLE forms(id integer, tenant_id integer)",
            "CREATE TABLE form_fields(tenant_id integer, form_id integer, field_name text)",
            "CREATE TABLE knowledge_documents(tenant_id integer, source_path text)",
            "INSERT INTO tenants VALUES (1), (2)",
            "INSERT INTO forms VALUES (9, 1)",
            "INSERT INTO form_fields VALUES (1, 9, 'attachment')",
        ):
            await db.execute(text(statement))
    try:
        yield factory
    finally:
        await engine.dispose()


async def _form(data=b"file"):
    info = await form_files.save(UploadFile(BytesIO(data), filename="contract.txt"), 1, 9, "attachment", 7, {})
    return info, store.form_asset(1, 9, "attachment", info["id"])


async def _doc(sessions, tenant_id, path):
    async with sessions.begin() as db:
        await db.execute(text("INSERT INTO knowledge_documents VALUES (:tenant, :path)"),
                         {"tenant": tenant_id, "path": str(path) if path else None})


def test_reject_invalid_or_foreign_paths(roots):
    path = store.save_knowledge(1, b"private")
    for target in [path, str(roots / "other"), str(Path(path).parent / ".." / "1" / Path(path).name), "relative"]:
        with pytest.raises(store.AssetError):
            store.read_knowledge(2, target)
    with pytest.raises(store.AssetError):
        store.knowledge_asset(True, path)
    outside = roots / "external"
    outside.write_bytes(b"private")
    Path(path).unlink()
    Path(path).symlink_to(outside)
    with pytest.raises(store.AssetError):
        store.read_knowledge(1, path)
    (roots / "forms").symlink_to(roots, target_is_directory=True)
    with pytest.raises(store.AssetError):
        store.form_asset(1, 9, "attachment", "a"*32)


def test_receipt_is_bound_to_server_key_and_may_not_redirect(roots):
    path = store.save_knowledge(1, b"one")
    asset = store.knowledge_asset(1, path)
    meaningful = json.loads(asset.receipt.read_text())
    assert meaningful["sha256"] == hashlib.sha256(b"one").hexdigest() and meaningful["size"] == 3
    for bad in ["{", "[]", '{"size":2,"size":3}', json.dumps({**meaningful, "size": True}),
                json.dumps({**meaningful, "key": "tenants/2/knowledge/x"})]:
        asset.receipt.write_text(bad)
        with pytest.raises(store.AssetError) as exc:
            store.read_knowledge(1, path)
        assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_missing_volume_cannot_pass_mirror_or_verification(sessions, bucket):
    scope = dict(tenant_id=1, kind="forms", form_id=9)
    assert (await manage_assets(sessions, **scope))["counts"]["assets"] == 0
    for action in ("mirror", "verify", "restore"):
        report = await manage_assets(sessions, **scope, action=action)
        assert report["issues"] == report["counts"]["empty_batch"] == 1


@pytest.mark.asyncio
async def test_legacy_form_scoped_mirror_recovery_collision_and_idempotence(sessions, bucket, monkeypatch):
    info, asset = await _form()
    descriptor = asset.path.with_suffix(".json")
    legacy = json.loads(descriptor.read_text())
    assert legacy.pop("receipt_required") is True
    descriptor.write_text(json.dumps(legacy))
    raw_info = descriptor.read_bytes()
    asset.receipt.unlink()  # legacy pair, no hash yet
    scope = dict(tenant_id=1, kind="forms", form_id=9)
    with pytest.raises(ValueError):
        await manage_assets(sessions, tenant_id=2, kind="forms", form_id=9)
    for action in ("scan", "mirror"):
        report = await manage_assets(sessions, **scope, action=action)
        assert report["counts"]["local_ok"] == 1 and report["issues"] == 0
        assert not bucket and not asset.receipt.exists()
    for _ in range(2):
        report = await manage_assets(sessions, **scope, action="mirror", apply=True)
        assert report["counts"]["mirrored"] == 1 and len(bucket) == 1
        assert info["id"] not in str(report) and "contract" not in str(report) and str(asset.path) not in str(report)
    assert descriptor.read_bytes() == raw_info
    assert (await manage_assets(sessions, **scope, action="verify"))["counts"]["verified"] == 1
    asset.path.unlink()
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "s3")
    assert form_files.metadata(1, 9, "attachment", info["id"])[0]["owner_id"] == 7
    response = await store.download_response(asset, info["name"], 4)
    assert Path(response.path).read_bytes() == b"file"
    async def disconnect(_message):
        raise ConnectionError
    with pytest.raises(ConnectionError):
        await response({"type": "http", "method": "GET", "headers": []}, None, disconnect)
    assert not Path(response.path).exists()
    assert (await manage_assets(sessions, **scope, action="restore"))["counts"]["recoverable"] == 1
    assert not asset.path.exists()
    assert (await manage_assets(sessions, **scope, action="restore", apply=True))["counts"]["restored"] == 1
    assert asset.path.read_bytes() == b"file"
    asset.path.write_bytes(b"EDIT")
    assert (await manage_assets(sessions, **scope, action="restore", apply=True))["counts"]["mismatch"] == 1
    assert asset.path.read_bytes() == b"EDIT"
    assert (await manage_assets(sessions, **scope, action="mirror", apply=True))["issues"] == 1
    assert bucket[asset.key] == b"file"
    bucket[asset.key] = b"oops"
    with pytest.raises(HTTPException) as corrupt:
        await store.download_response(asset, "contract.txt", 4)
    assert corrupt.value.status_code == 409
    asset.path.unlink()
    assert (await manage_assets(sessions, **scope, action="restore", apply=True))["counts"]["mismatch"] == 1
    assert not asset.path.exists()


@pytest.mark.asyncio
async def test_knowledge_inventory_skips_ambiguous_paths_and_does_not_guess(sessions, roots, bucket):
    folder = roots / "docs"
    folder.mkdir()
    old = folder / "scan-0123456789ab.png"
    old.write_bytes(b"old")
    assert store.read_knowledge(1, str(old)) == b"old"
    a = store.save_knowledge(1, b"A")
    b = store.save_knowledge(2, b"B")
    for tenant, path in [(1, a), (1, a), (1, old), (2, old), (2, b), (1, None), (1, roots / "outside")]:
        await _doc(sessions, tenant, path)
    report = await manage_assets(sessions, tenant_id=1, kind="knowledge", action="mirror", apply=True)
    assert report["issues"] == 2
    counts = report["counts"]
    assert counts["duplicate_references"] == counts["no_reference"] == counts["ambiguous"] == 1
    assert counts["unrecognized"] == counts["mirrored"] == 1
    assert list(bucket.values()) == [b"A"]
    assert not old.with_name(old.name+".mf.json").exists()
    assert Path(a).read_bytes() == b"A" and Path(b).read_bytes() == b"B"


@pytest.mark.asyncio
async def test_failed_upload_does_not_publish_partial_assets(roots, monkeypatch):
    def fail(*args):
        raise remote.RemoteError("provider diagnostic must stay private")
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "mirror")
    monkeypatch.setattr(remote, "put_verified", fail)
    with pytest.raises(HTTPException) as form:
        await _form()
    with pytest.raises(store.AssetError) as doc:
        store.save_knowledge(1, b"test")
    assert form.value.status_code == doc.value.status_code == 503
    assert "provider" not in str(form.value) + str(doc.value)
    assert not [p for p in roots.rglob("*") if p.is_file()]


@pytest.mark.parametrize("args", [
    "--kind knowledge --tenant-id 0", "--kind forms --tenant-id 1",
    "--kind knowledge --tenant-id 1 --tenant-id 2", "--kind knowledge --tenant-id 1 --form-id 1",
    "--kind knowledge --tenant-id 1 --apply", "--kind forms --tenant-id 1 --form-id -1",
])
def test_scope_is_explicit(args):
    with pytest.raises(SystemExit):
        parse_args(args.split())


@pytest.mark.skipif(os.getenv("ASSET_STORAGE_INTEGRATION") != "1", reason="requires an isolated loopback MinIO bucket")
@pytest.mark.asyncio
async def test_minio_round_trip_and_no_overwrite(roots, monkeypatch, sessions):
    assert settings.ASSET_S3_ENDPOINT == "http://127.0.0.1:9000" and settings.ASSET_S3_BUCKET == "mf-scratch"
    monkeypatch.setattr(settings, "ASSET_S3_PREFIX", "probe-" + uuid4().hex)
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "mirror")
    payload = b"0123456789" * 210000
    info, asset = await _form(payload)
    assert "sha256" not in info and "key" not in info
    assert store.receipt_for(asset).mirrored
    path = store.save_knowledge(1, b"")
    await _doc(sessions, 1, path)
    assert store.read_knowledge(1, path) == b""
    store.register(asset)  # If-None-Match collision with identical content
    different = roots / "different"
    different.write_bytes(b"other")
    with pytest.raises(remote.IntegrityError):
        remote.put_verified(asset.key, different, 5, hashlib.sha256(b"other").hexdigest())
    for scope in [dict(kind="forms", form_id=9), dict(kind="knowledge")]:
        assert (await manage_assets(sessions, tenant_id=1, action="verify", **scope))["issues"] == 0
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "s3")
    asset.path.unlink()
    Path(path).unlink()
    assert store.read_knowledge(1, path) == b""
    response = await store.download_response(asset, info["name"], info["size"])
    assert Path(response.path).read_bytes() == payload
    Path(response.path).unlink()
    for scope in [dict(kind="forms", form_id=9), dict(kind="knowledge")]:
        assert (await manage_assets(sessions, tenant_id=1, action="restore", apply=True, **scope))["issues"] == 0
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "local")
    assert asset.path.read_bytes() == payload and store.read_knowledge(1, path) == b""


@pytest.mark.asyncio
@pytest.mark.parametrize("alternate", ["./scan-0123456789ab.png", "SCAN-0123456789ab.png"])
async def test_legacy_path_alias_is_not_proof_of_tenant_ownership(sessions, roots, bucket, alternate):
    folder = roots / "docs"
    folder.mkdir()
    old = folder / "scan-0123456789ab.png"
    old.write_bytes(b"old")
    alias = f"{folder}/{alternate}"
    await _doc(sessions, 1, old)
    await _doc(sessions, 2, alias)
    for tenant_id in (1, 2):
        report = await manage_assets(sessions, tenant_id=tenant_id, kind="knowledge", action="mirror", apply=True)
        assert report["counts"]["ambiguous"] == 1 and not bucket
    assert not list(folder.glob("*.mf.json"))
    if alternate.startswith("./"):
        with pytest.raises(store.AssetError):
            store.read_knowledge(2, alias)


@pytest.mark.asyncio
async def test_missing_new_receipts_cannot_rebaseline_damaged_originals(sessions, bucket):
    path = store.save_knowledge(1, b"private")
    await _doc(sessions, 1, path)
    doc = store.knowledge_asset(1, path)
    info, form = await _form()
    for asset in (doc, form):
        asset.receipt.unlink()
        asset.path.write_bytes(b"EDIT")
    with pytest.raises(store.AssetError) as error:
        store.read_knowledge(1, path)
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        form_files.attachment(1, 9, "attachment", info["id"])
    assert error.value.status_code == 409
    for scope in (dict(kind="forms", form_id=9), dict(kind="knowledge")):
        for action in ("scan", "mirror", "verify", "restore"):
            report = await manage_assets(sessions, tenant_id=1, action=action, apply=action == "mirror", **scope)
            assert report["issues"] > 0
    assert not doc.receipt.exists() and not form.receipt.exists() and not bucket


@pytest.mark.asyncio
async def test_loss_of_form_receipt_after_reference_lookup_fails_closed(roots, bucket):
    info, original = await _form()
    _, authorized = form_files.attachment(1, 9, "attachment", info["id"])
    _, inventoried = form_files.read_info(original)
    original.receipt.unlink()
    original.path.write_bytes(b"EDIT")
    with pytest.raises(HTTPException) as error:
        await store.download_response(authorized, info["name"], 4)
    assert error.value.status_code == 409
    with pytest.raises(store.AssetError) as error:
        store.register(inventoried, mirror=True, size=4)
    assert error.value.status_code == 409 and not bucket and not original.receipt.exists()


def test_case_aliases_share_checked_key_and_receipt(roots, bucket, monkeypatch):
    directory = roots / "docs"
    directory.mkdir()
    first = store.knowledge_asset(1, str(directory / "Scan-0123456789ab.png"))
    alias = store.knowledge_asset(1, str(directory / "scan-0123456789ab.png"))
    first.path.write_bytes(b"source")
    store.register(first, mirror=True)
    # Simulate a case-insensitive volume on Linux.
    if not alias.path.exists():
        alias.path.hardlink_to(first.path)
        alias.receipt.hardlink_to(first.receipt)
    assert store.register(alias, mirror=True) == store.receipt_for(first)
    assert first.key == alias.key and len(bucket) == 1
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "s3")
    for original in (first, alias):
        assert store.read_knowledge(1, str(original.path)) == b"source"


def test_distinct_case_sensitive_legacy_payloads_cannot_overwrite_one_another(roots, bucket):
    directory = roots / "docs"
    directory.mkdir()
    first = store.knowledge_asset(1, str(directory / "Scan-0123456789ab.png"))
    alias = store.knowledge_asset(1, str(directory / "scan-0123456789ab.png"))
    first.path.write_bytes(b"first")
    if alias.path.exists():
        pytest.skip("requires two distinct case-sensitive names")
    alias.path.write_bytes(b"other")
    store.register(first, mirror=True)
    receipt = first.receipt.read_bytes()
    with pytest.raises(store.AssetError) as error:
        store.register(alias, mirror=True)
    assert error.value.status_code == 409
    assert bucket == {first.key: b"first"}
    assert first.receipt.read_bytes() == receipt and not alias.receipt.exists()
    assert alias.path.read_bytes() == b"other"
