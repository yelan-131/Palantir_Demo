"""Request IP attribution for audit rows and request-derived work."""

import asyncio

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.core import db
from app.core.audit import write_audit_log
from app.core.audit_context import AuditIPMiddleware, bind_audit_origin, current_audit_ip_address, current_audit_source
from app.models.relational import AuditLog


@pytest_asyncio.fixture
async def audit_env(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(AuditLog.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "AsyncSessionLocal", sessions)
    app = FastAPI()
    app.add_middleware(AuditIPMiddleware)

    @app.post("/events")
    async def events():
        await write_audit_log(action="helper", resource_type="test")
        async with sessions() as session:
            session.add(AuditLog(action="direct", resource_type="test"))
            await session.commit()
        return {"ok": True}

    try:
        yield app, sessions
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_audit_writers_use_the_server_client_address_and_ignore_forged_headers(audit_env):
    app, sessions = audit_env
    address = "2001:0db8::45"
    async with AsyncClient(
        transport=ASGITransport(app=app, client=(address, 40123)), base_url="http://test",
    ) as client:
        response = await client.post("/events", headers={
            "X-Forwarded-For": "203.0.113.50",
            "X-Real-IP": "203.0.113.51",
            "Forwarded": "for=203.0.113.52",
        })
        assert response.status_code == 200, response.text

    await write_audit_log(action="without_request", resource_type="test")
    async with sessions() as session:
        rows = (await session.execute(select(AuditLog.action, AuditLog.ip_address, AuditLog.operation_source))).all()
    assert {action: (ip, source) for action, ip, source in rows} == {
        "helper": ("2001:db8::45", "human"),
        "direct": ("2001:db8::45", "human"),
        "without_request": (None, "system"),
    }


@pytest.mark.asyncio
async def test_audit_origin_attributes_ai_run_and_does_not_leak_to_detached_work(audit_env):
    app, sessions = audit_env
    release = asyncio.Event()
    tasks = []

    async def detached():
        await release.wait()
        await write_audit_log(action="detached", resource_type="test")

    @app.post("/with-origin")
    async def events():
        with bind_audit_origin("ai", run_id="audit-run-id"):
            await write_audit_log(action="ai", resource_type="test")
            tasks.append(asyncio.create_task(detached()))
        assert current_audit_source() == "human"
        return {"ok": True}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/with-origin")
        assert response.status_code == 200, response.text
    release.set()
    await asyncio.gather(*tasks)

    async with sessions() as session:
        rows = (await session.execute(select(AuditLog.action, AuditLog.operation_source, AuditLog.ai_run_id))).all()
    assert {action: (source, run_id) for action, source, run_id in rows} == {
        "ai": ("ai", "audit-run-id"), "detached": ("system", None),
    }


@pytest.mark.asyncio
async def test_audit_ip_honors_the_asgi_servers_proxy_trust_boundary(audit_env):
    app, sessions = audit_env
    proxied = ProxyHeadersMiddleware(app, trusted_hosts=["192.0.2.10"])
    for peer in ("192.0.2.10", "192.0.2.11"):
        async with AsyncClient(
            transport=ASGITransport(app=proxied, client=(peer, 40000)), base_url="http://test",
        ) as client:
            response = await client.post("/events", headers={"X-Forwarded-For": "203.0.113.90, 198.51.100.81"})
            assert response.status_code == 200, response.text

    async with sessions() as session:
        addresses = (await session.scalars(select(AuditLog.ip_address).order_by(AuditLog.id))).all()
    assert addresses == ["198.51.100.81", "198.51.100.81", "192.0.2.11", "192.0.2.11"]


@pytest.mark.asyncio
async def test_detached_work_drops_request_ip_and_ai_confirmation_keeps_its_actor_ip(audit_env):
    from app.api.ai_assistant import _start_confirmation_stream
    from app.services.ai.confirmation_stream import ConfirmationStream

    app, _ = audit_env
    release = asyncio.Event()
    observed = {}
    tasks = []
    confirmation_done = asyncio.Event()

    async def observe(label):
        await release.wait()
        observed[label] = current_audit_ip_address()

    async def confirm():
        await observe("confirmation")
        confirmation_done.set()

    @app.post("/background")
    async def background():
        tasks.append(asyncio.create_task(observe("detached")))
        _start_confirmation_stream(ConfirmationStream(None), None, confirm)
        return {"ip_address": current_audit_ip_address()}

    async with AsyncClient(
        transport=ASGITransport(app=app, client=("198.51.100.2", 40123)), base_url="http://test",
    ) as client:
        response = await client.post("/background")
        assert response.status_code == 200, response.text
        assert response.json() == {"ip_address": "198.51.100.2"}

    assert current_audit_ip_address() is None
    release.set()
    await asyncio.gather(*tasks)
    await asyncio.wait_for(confirmation_done.wait(), timeout=2)
    assert observed == {"detached": None, "confirmation": "198.51.100.2"}
