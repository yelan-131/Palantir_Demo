"""The organization tree reorders and reparents whole branches atomically."""

import asyncio
import json

import pytest
import pytest_asyncio
from fastapi import FastAPI, Header
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import admin
from app.api.deps import get_current_user
from app.core import db
from app.models.relational import AuditLog, OrgUnit, Tenant, UserOrgMembership


@pytest_asyncio.fixture
async def org_environment(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'org-tree.db'}")
    sessions = async_sessionmaker(engine)
    monkeypatch.setattr(db, "AsyncSessionLocal", sessions)
    try:
        async with engine.begin() as connection:
            for model in (Tenant, OrgUnit, UserOrgMembership, AuditLog):
                await connection.run_sync(model.__table__.create)
        async with sessions.begin() as session:
            session.add_all([
                Tenant(id=1, name="Tenant A", slug="tenant-a"),
                Tenant(id=2, name="Tenant B", slug="tenant-b"),
            ])
            session.add_all([
                OrgUnit(id=org_id, tenant_id=tenant_id, parent_id=parent_id, sort_order=sort_order,
                        code=f"org-{org_id}", name=f"组织 {org_id}")
                for org_id, tenant_id, parent_id, sort_order in [
                    (1, 1, None, 10),
                    (2, 1, None, 10),
                    (3, 1, 1, 10),
                    (4, 1, 1, 10),
                    (5, 1, 3, 10),
                    (6, 1, 2, 10),
                    (7, 2, None, 10),
                ]
            ])

        application = FastAPI()
        application.include_router(admin.router, prefix="/admin")

        async def principal(x_test_admin: bool = Header(default=True)):
            return {"tenant_id": 1, "uid": 10, "is_admin": x_test_admin}

        application.dependency_overrides[get_current_user] = principal
        async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
            yield client, sessions
    finally:
        await engine.dispose()


async def move(client, org_id, target_id, placement):
    return await client.post(f"/admin/org-units/{org_id}/move", json={"target_id": target_id, "placement": placement})


async def children(client, parent_id):
    response = await client.get("/admin/org-units")
    assert response.status_code == 200, response.text
    return [org["id"] for org in response.json()["data"] if org["parent_id"] == parent_id]


@pytest.mark.asyncio
async def test_reorder_handles_tied_ranks_and_retries_without_extra_audit(org_environment):
    client, sessions = org_environment
    assert await children(client, 1) == [3, 4]

    for _ in range(2):
        response = await move(client, 4, 3, "before")
        assert response.status_code == 200, response.text
        assert response.json() == {"id": 4, "parent_id": 1, "sort_order": 0}
    assert await children(client, 1) == [4, 3]

    async with sessions() as session:
        event = (await session.scalars(select(AuditLog))).one()
        assert (event.tenant_id, event.user_id, event.resource_type, event.resource_id) == (1, 10, "org_unit", 4)
        assert json.loads(event.old_values)["sort_order"] == 10
        assert json.loads(event.new_values)["placement"] == "before"


@pytest.mark.asyncio
async def test_moves_branch_under_target_then_back_to_root(org_environment):
    client, sessions = org_environment
    response = await move(client, 3, 2, "inside")
    assert response.status_code == 200, response.text
    assert await children(client, 1) == [4]
    assert await children(client, 2) == [6, 3]
    assert await children(client, 3) == [5]

    response = await move(client, 3, 1, "after")
    assert response.status_code == 200, response.text
    assert response.json()["parent_id"] is None
    assert await children(client, None) == [1, 3, 2]
    assert await children(client, 2) == [6]
    assert await children(client, 3) == [5]

    async with sessions() as session:
        foreign_org = await session.get(OrgUnit, 7)
        assert (foreign_org.parent_id, foreign_org.sort_order) == (None, 10)


@pytest.mark.asyncio
async def test_invalid_and_non_admin_moves_leave_tree_unchanged(org_environment):
    client, sessions = org_environment
    for org_id, target_id, placement, expected_status in [
        (1, 1, "inside", 400),
        (1, 5, "before", 400),
        (1, 5, "inside", 400),
        (1, 7, "before", 404),
        (7, 1, "inside", 404),
        (1, 2, "top", 422),
    ]:
        assert (await move(client, org_id, target_id, placement)).status_code == expected_status

    denied = await client.post(
        "/admin/org-units/1/move", json={"target_id": 2, "placement": "inside"},
        headers={"X-Test-Admin": "false"},
    )
    assert denied.status_code == 403
    assert (await client.put("/admin/org-units/1", json={"parent_id": 5})).status_code == 400
    assert await children(client, None) == [1, 2]
    assert await children(client, 1) == [3, 4]
    async with sessions() as session:
        assert not (await session.scalars(select(AuditLog))).all()


@pytest.mark.asyncio
async def test_concurrent_opposite_moves_cannot_create_cycle(org_environment):
    client, _sessions = org_environment
    results = await asyncio.gather(move(client, 1, 2, "inside"), move(client, 2, 1, "inside"))
    assert sorted(response.status_code for response in results) == [200, 400]
    roots = await children(client, None)
    assert len(roots) == 1
    root_id = roots[0]
    moved_id = 2 if root_id == 1 else 1
    assert moved_id in await children(client, root_id)
