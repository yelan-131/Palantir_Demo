"""Knowledge originals, private access and OCR restart behavior on synthetic files."""

import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import knowledge
from app.api.deps import get_current_user
from app.config import settings
from app.core import db as core_db
from app.models.relational import (
    Base, KnowledgeChunk, KnowledgeDocument, KnowledgeExtractionResult, KnowledgeIngestionJob,
    KnowledgeObjectLink, Tenant,
)
from app.services import asset_storage
from app.services.ai import knowledge_ingestion as ingestion, ontology_extraction


@pytest_asyncio.fixture
async def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "local")
    monkeypatch.setattr(knowledge, "load_persisted_ai_settings", AsyncMock())
    stores = (ingestion.ASSETS, ingestion.JOBS, ingestion.CHUNKS, ingestion.DOCUMENTS,
              ontology_extraction.EXTRACTION_JOBS)
    saved = [store.copy() for store in stores]
    for store in stores:
        store.clear()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(core_db, "AsyncSessionLocal", sessions)
    try:
        models = (Tenant, KnowledgeChunk, KnowledgeDocument, KnowledgeExtractionResult,
                  KnowledgeIngestionJob, KnowledgeObjectLink)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all, tables=[m.__table__ for m in models])
        async with sessions.begin() as session:
            session.add_all([Tenant(id=i, name=str(i), slug=str(i)) for i in (1, 2)])
        actor = {"uid": 7, "tenant_id": 1, "is_admin": False}
        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda: dict(actor)
        app.include_router(knowledge.router)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, actor, sessions
    finally:
        for store, before in zip(stores, saved):
            store.clear()
            store.update(before)
        await engine.dispose()


def evict():
    ingestion.DOCUMENTS.clear()
    ingestion.CHUNKS.clear()


def fake_ocr(name, data, *, force_vision=False):
    assert name == "scan.png" and data == b"synthetic-image"
    value = "enhanced" if force_vision else "initial"
    return {"markdown_content": "# " + value, "blocks": [{"id": "p1", "text": value}]}


@pytest.mark.asyncio
async def test_private_upload_enhances_after_restart_and_keeps_the_original_reference(storage, tmp_path, monkeypatch):
    client, actor, sessions = storage
    main_thread = threading.get_ident()
    writes, reads = [], []
    save, read = asset_storage.save_knowledge, asset_storage.read_knowledge

    def save_source(tenant, data):
        assert threading.get_ident() != main_thread
        writes.append(tenant)
        return save(tenant, data)

    def read_source(tenant, path):
        assert threading.get_ident() != main_thread
        reads.append((tenant, path))
        return read(tenant, path)

    monkeypatch.setattr(asset_storage, "save_knowledge", save_source)
    monkeypatch.setattr(asset_storage, "read_knowledge", read_source)
    monkeypatch.setattr(ingestion, "ocr_extract", fake_ocr)
    monkeypatch.setattr(knowledge, "ocr_extract", fake_ocr)
    upload = await client.post(
        "/assets/upload", params={"permission_scope": "private", "owner_user_id": "8"},
        files={"file": ("scan.png", b"synthetic-image", "image/png")},
    )
    assert upload.status_code == 200 and upload.json()["ok"]
    assert "source_path" not in upload.text and writes == [1]
    document_id = upload.json()["data"]["document"]["document_id"]
    async with sessions() as session:
        document = await session.scalar(select(KnowledgeDocument))
        assert document.owner_user_id == "7" and document.permission_scope == "private"
        path = Path(document.source_path)
        assert path.is_absolute() and path.parent == tmp_path / "tenants" / "1"
        assert path.read_bytes() == b"synthetic-image"
    base = f"/documents/{document_id}"
    for clear in (False, True):
        if clear:
            evict()
        actor.update(uid=8, tenant_id=1, is_admin=False)
        for suffix in ("", "/markdown", "/ocr", "/chunks"):
            assert (await client.get(base + suffix)).status_code == 404
        assert document_id not in (await client.get("/documents")).text
        assert document_id not in (await client.post("/search", json={"query": "initial"})).text
        assert (await client.post(base + "/ocr/enhance")).status_code == 404
        assert (await client.post(base + "/extraction-jobs")).status_code == 404
        actor.update(uid=7, tenant_id=2, is_admin=True)
        assert (await client.post(base + "/ocr/enhance")).status_code == 404
        assert not reads

    actor.update(uid=7, tenant_id=1, is_admin=False)
    enhanced = await client.post(base + "/ocr/enhance", params={"source_path": "/not/an/input"})
    assert enhanced.status_code == 200 and reads == [(1, str(path))]
    assert enhanced.json()["data"]["markdown_content"] == "# enhanced"
    evict()
    for route in (base, "/documents"):
        response = await client.get(route)
        assert document_id in response.text and "source_path" not in response.text
    assert "# enhanced" in (await client.get(base + "/markdown")).text
    async with sessions() as session:
        document = await session.scalar(select(KnowledgeDocument))
        assert document.source_path == str(path) and document.ocr_result["blocks"][0]["text"] == "enhanced"
        chunks = (await session.scalars(select(KnowledgeChunk))).all()
        assert [(c.chunk_text, c.permission_scope) for c in chunks] == [("# enhanced", "private")]
    actor.update(uid=8, is_admin=True)
    corrected = await client.put(base + "/ocr/corrections", json={
        "blocks": [{"id": "p1", "text": "enhanced", "corrected_text": "corrected"}],
    })
    assert corrected.status_code == 200
    evict()
    assert "corrected" in (await client.get(base + "/markdown")).text


@pytest.mark.asyncio
@pytest.mark.parametrize("alternate", ["./scan-0123456789ab.png", "SCAN-0123456789ab.png"])
async def test_legacy_private_original_requires_authorized_document_and_tenant_path(storage, tmp_path, monkeypatch, alternate):
    client, actor, sessions = storage
    monkeypatch.setattr(knowledge, "ocr_extract", fake_ocr)
    legacy = tmp_path / "scan-0123456789ab.png"
    legacy.write_bytes(b"synthetic-image")
    foreign = asset_storage.save_knowledge(2, b"synthetic-image")
    async with sessions.begin() as session:
        for key, path in (("old", str(legacy)), ("wrong-tenant", foreign)):
            session.add(KnowledgeDocument(
                document_id=key, tenant_id=1, owner_user_id="alice", permission_scope="private",
                title="Legacy", source_file_name="scan.png", source_type="image",
                source_path=path, markdown_content="# old",
            ))
    assert (await client.post("/documents/old/ocr/enhance")).status_code == 404
    actor["sub"] = "alice"
    denied = await client.post("/documents/wrong-tenant/ocr/enhance")
    assert denied.status_code == 404 and foreign not in denied.text
    enhanced = await client.post("/documents/old/ocr/enhance")
    assert enhanced.status_code == 200 and "enhanced" in enhanced.text
    async with sessions.begin() as session:
        stored = await session.scalar(select(KnowledgeDocument).where(KnowledgeDocument.document_id == "old"))
        stored.owner_user_id = "bob"
    reads = []
    monkeypatch.setattr(asset_storage, "read_knowledge", lambda *args: reads.append(args))
    assert (await client.post("/documents/old/ocr/enhance")).status_code == 404
    assert not reads
    for suffix in ("", "/markdown", "/ocr", "/chunks"):
        assert (await client.get("/documents/old" + suffix)).status_code == 404
    assert (await client.post("/documents/old/extraction-jobs")).status_code == 404
    assert "enhanced" not in (await client.get("/documents")).text
    assert not (await client.post("/search", json={"query": "enhanced"})).json()["data"]["results"]
    actor["sub"] = "bob"
    assert (await client.get("/documents/old/markdown")).status_code == 200
    async with sessions.begin() as session:
        session.add(KnowledgeDocument(
            document_id="other", tenant_id=2, title="Shared", source_file_name="scan.png",
            source_type="image", source_path=f"{tmp_path}/{alternate}", markdown_content="# old",
        ))
    assert (await client.post("/documents/old/ocr/enhance")).status_code == 404
    assert not reads


@pytest.mark.asyncio
async def test_extraction_stores_original_once_and_never_exposes_server_path(storage):
    client, actor, sessions = storage
    response = await client.post(
        "/extraction-jobs", files={"file": ("rules.md", b"# Rules\nSupplier: A", "text/markdown")},
        data={"permission_scope": "private", "owner_user_id": "99"},
    )
    assert response.status_code == 200 and "source_path" not in response.text
    document_id = response.json()["data"]["document"]["document_id"]
    job_id = response.json()["data"]["job"]["job_id"]
    async with sessions() as session:
        document = await session.scalar(select(KnowledgeDocument))
        assert document.owner_user_id == "7"
        path = Path(document.source_path)
        assert path.read_bytes() == b"# Rules\nSupplier: A"
    evict()
    second = await client.post(f"/documents/{document_id}/extraction-jobs")
    assert second.status_code == 200 and "source_path" not in second.text
    async with sessions() as session:
        assert await session.scalar(select(KnowledgeDocument.source_path)) == str(path)
    actor.update(uid=99)
    assert (await client.get(f"/extraction-jobs/{job_id}")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/assets/upload", "/extraction-jobs"])
async def test_storage_failure_is_not_an_indexed_upload(storage, route, monkeypatch):
    client, _, sessions = storage

    def fail(tenant, data):
        raise asset_storage.AssetError(503, "Storage unavailable")

    monkeypatch.setattr(asset_storage, "save_knowledge", fail)
    response = await client.post(route, files={"file": ("doc.md", b"# Test", "text/markdown")})
    assert response.status_code == 503 and response.json()["detail"] == "Storage unavailable"
    assert not ingestion.DOCUMENTS and not ingestion.CHUNKS
    async with sessions() as session:
        assert not await session.scalar(select(KnowledgeDocument))


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/assets/upload", "/extraction-jobs"])
async def test_failed_sqlite_commit_cannot_publish_success(storage, route, monkeypatch, tmp_path):
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.ext.asyncio import AsyncSession

    client, _, sessions = storage
    from app.services import asset_remote
    from scripts.manage_assets import manage_assets
    objects = {}
    monkeypatch.setattr(settings, "ASSET_STORAGE_MODE", "mirror")
    monkeypatch.setattr(asset_remote, "put_verified",
                        lambda key, path, size, sha: objects.setdefault(key, path.read_bytes()))
    monkeypatch.setattr(AsyncSession, "commit", AsyncMock(side_effect=SQLAlchemyError("commit failed")))
    response = await client.post(route, files={"file": ("doc.md", b"# Test", "text/markdown")})
    assert response.status_code == 503
    assert not ingestion.DOCUMENTS and not ingestion.CHUNKS and not ingestion.JOBS
    async with sessions() as session:
        assert not await session.scalar(select(KnowledgeDocument))
    report = await manage_assets(sessions, tenant_id=1, kind="knowledge")
    assert report["issues"] == 0 and report["counts"]["assets"] == 0
    assert report["counts"]["pending_review"] == 1
    folder = tmp_path / "tenants" / "1"
    receipt, = folder.glob("*.mf.json")
    import json
    assert objects == {json.loads(receipt.read_text())["key"]: b"# Test"}
    original = folder / receipt.name.split(".")[0]
    assert original.read_bytes() == b"# Test"
    # A transaction that finishes later can still publish the exact same original.
    async with sessions.begin() as db:
        db.add(KnowledgeDocument(tenant_id=1, document_id="late", title="late",
            source_file_name="doc.md", source_type="markdown", markdown_content="text", source_path=str(original)))
    report = await manage_assets(sessions, tenant_id=1, kind="knowledge")
    assert report["issues"] == 0 and report["counts"]["local_ok"] == 1
    assert not report["counts"].get("pending_review")
    assert asset_storage.read_knowledge(1, str(original)) == b"# Test"


@pytest.mark.asyncio
async def test_uncertain_commit_does_not_move_committed_original(storage, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.ext.asyncio import AsyncSession

    client, _, sessions = storage
    commit = AsyncSession.commit

    async def lost_response(session):
        await commit(session)
        raise SQLAlchemyError("response lost")

    monkeypatch.setattr(AsyncSession, "commit", lost_response)
    response = await client.post("/assets/upload", files={"file": ("doc.md", b"# Test", "text/markdown")})
    assert response.status_code == 503
    async with sessions() as session:
        doc = await session.scalar(select(KnowledgeDocument))
        assert asset_storage.read_knowledge(1, doc.source_path) == b"# Test"


@pytest.mark.asyncio
async def test_database_revocation_overrides_independent_in_memory_ingestion(storage):
    from app.services import knowledge_retrieval

    client, actor, sessions = storage
    result = ingestion.ingest_asset("secret.md", b"# confidentialcache", tenant_id=1)
    did = result["document"]["document_id"]
    assert did in ingestion.DOCUMENTS
    await ontology_extraction.persist_ingestion_result(result, tenant_id=1)
    assert did in (await client.post("/search", json={"query": "confidentialcache"})).text
    async with sessions.begin() as session:
        doc = await session.scalar(select(KnowledgeDocument))
        doc.permission_scope, doc.owner_user_id = "private", "9"
    assert did not in (await client.post("/search", json={"query": "confidentialcache"})).text
    assert not await knowledge_retrieval._document_context_payload_async(did, 1, user=actor)
    from app.services.ai.tool_handlers import ToolHandlerContext, _knowledge_search
    context = ToolHandlerContext("knowledge.search", actor, {})
    query = {"query": "confidentialcache", "document_id": did}
    assert not (await _knowledge_search(query, context))["results"]
    owner = ToolHandlerContext("knowledge.search", {**actor, "uid": 9}, {})
    assert (await _knowledge_search(query, owner))["results"][0]["document_id"] == did
    assert (await client.get(f"/documents/{did}/chunks")).status_code == 404
    assert (await client.post(f"/documents/{did}/extraction-jobs")).status_code == 404


@pytest.mark.asyncio
async def test_legacy_unicode_alias_has_identical_runtime_and_inventory_checks(storage, tmp_path):
    from app.services.knowledge_retrieval import _get_persisted_document
    from scripts.manage_assets import manage_assets

    _, actor, sessions = storage
    source = tmp_path / "K.v1-0123456789ab"
    source.write_bytes(b"source")
    async with sessions.begin() as session:
        for tenant, prefix in [(1, "K"), (2, "K")]:
            session.add(KnowledgeDocument(
                tenant_id=tenant, document_id="test", title="legacy", source_type="image",
                source_file_name="scan.png", source_path=str(tmp_path / (prefix + ".v1-0123456789ab")),
                markdown_content="private",
            ))
    assert not await _get_persisted_document("test", 1, user=actor, include_source=True)
    report = await manage_assets(sessions, tenant_id=1, kind="knowledge")
    assert report["counts"]["ambiguous"] == 1 and report["issues"] == 1
