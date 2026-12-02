import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.database
from app.api import ontology
from app.api.deps import get_current_user


def timeline_client(user: dict) -> AsyncClient:
    api = FastAPI()
    api.include_router(ontology.router, prefix="/api/v1/ontology")

    async def current_user():
        return user

    api.dependency_overrides[get_current_user] = current_user
    return AsyncClient(transport=ASGITransport(app=api), base_url="http://test")


@pytest.mark.asyncio
async def test_timeline_requires_admin():
    async with timeline_client({"uid": 2, "tenant_id": 1, "is_admin": False}) as client:
        response = await client.get("/api/v1/ontology/timeline/810000")
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_timeline_reports_unavailable_graph_instead_of_demo_data(monkeypatch):
    monkeypatch.setattr(app.database, "neo4j_driver", None)
    async with timeline_client({"uid": 1, "tenant_id": 1, "is_admin": True}) as client:
        response = await client.get("/api/v1/ontology/timeline/810000")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "GRAPH_UNAVAILABLE"


@pytest.mark.asyncio
async def test_legacy_entity_endpoints_are_gone():
    async with timeline_client({"uid": 1, "tenant_id": 1, "is_admin": True}) as client:
        for method, url in (
            ("get", "/api/v1/ontology/entities"),
            ("get", "/api/v1/ontology/entities/Factory/instances"),
            ("post", "/api/v1/ontology/relations"),
        ):
            assert (await client.request(method, url)).status_code in (404, 405), url
