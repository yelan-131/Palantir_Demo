import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api import admin
from app.api.deps import get_current_user
from app.core import db as core_db
from app.models.relational import AuditLog, FormPermission, Role, User, WorkflowDef
from tests.test_record_service import environment, seed


@pytest.mark.asyncio
async def test_record_export_audits_success_and_denial_without_payload(environment):
    db, factory, _, user, client = environment
    await seed(db, "Sensitive filter")
    await seed(db, "Outside selection")
    user["is_admin"] = True

    url = "/forms/1/records-export"
    response = await client.get(url, params={"search": "Sensitive filter"})
    assert response.status_code == 200
    assert "Sensitive filter" in response.text
    assert "Outside selection" not in response.text

    db.add(FormPermission(tenant_id=1, form_id=1, role_id=1, action="export", effect="deny"))
    await db.commit()
    user["is_admin"] = False
    assert (await client.get(url, params={"search": "Sensitive filter"})).status_code == 403
    assert (await client.get("/forms/999/records-export")).status_code == 404

    async with factory() as check:
        events = (await check.scalars(select(AuditLog).where(
            AuditLog.action.in_(["export", "export_denied"]),
        ).order_by(AuditLog.id))).all()
        assert [(item.action, item.user_id, item.tenant_id, item.resource_type, item.resource_id)
                for item in events] == [("export", 1, 1, "form", 1), ("export_denied", 1, 1, "form", 1)]
        assert json.loads(events[0].new_values) == {"format": "csv", "row_count": 1}
        assert json.loads(events[1].new_values) == {"format": "csv", "reason": "permission_denied"}


@pytest.mark.asyncio
async def test_form_permission_crud_audits_changes_only(environment):
    _, factory, _, user, client = environment
    user["is_admin"] = True

    response = await client.post("/forms/1/permissions", json={
        "role_id": 1, "action": "edit", "effect": "allow", "field_name": "qty",
    })
    assert response.status_code == 200, response.text
    initial = response.json()["data"]
    url = f"/forms/1/permissions/{initial['id']}"
    response = await client.put(url, json={"effect": "deny", "field_name": None})
    assert response.status_code == 200, response.text
    updated = response.json()["data"]
    assert (await client.put(url, json={"effect": "deny"})).status_code == 200
    assert (await client.delete(url)).status_code == 200

    async with factory() as check:
        events = (await check.scalars(select(AuditLog).order_by(AuditLog.id))).all()
        assert [item.action for item in events] == [
            "create_form_permission", "update_form_permission", "delete_form_permission",
        ]
        assert all((item.tenant_id, item.user_id, item.resource_type, item.resource_id) == (1, 1, "form", 1)
                   for item in events)
        assert json.loads(events[0].new_values) == json.loads(events[1].old_values) == initial
        assert json.loads(events[1].new_values) == json.loads(events[2].old_values) == updated
        assert await check.get(FormPermission, initial["id"]) is None


@pytest.mark.asyncio
async def test_form_workflow_binding_audits_form_and_workflow_changes(environment):
    db, factory, form, user, client = environment
    definition = WorkflowDef(tenant_id=1, name="Approval", status="draft")
    db.add(definition)
    await db.commit()
    user["is_admin"] = True

    url = f"/forms/{form.id}/workflow-bindings"
    response = await client.post(url, json={"workflow_id": definition.id, "trigger_action": "submit"})
    assert response.status_code == 200, response.text
    binding_id = response.json()["data"]["id"]
    url = f"{url}/{binding_id}"
    update = {"enabled": False, "config": {"private": "not included in the audit"}}
    assert (await client.put(url, json=update)).status_code == 200
    assert (await client.put(url, json=update)).status_code == 200
    assert (await client.delete(url)).status_code == 200

    async with factory() as check:
        events = (await check.scalars(select(AuditLog).where(
            AuditLog.resource_type == "workflow_binding",
        ).order_by(AuditLog.id))).all()
        assert [(item.action, item.resource_id) for item in events] == [
            ("create", binding_id), ("update", binding_id), ("delete", binding_id),
        ]
        initial = {"form_id": form.id, "workflow_id": definition.id, "trigger_action": "submit", "enabled": True}
        current = {**initial, "enabled": False}
        assert json.loads(events[0].new_values) == json.loads(events[1].old_values) == initial
        assert json.loads(events[1].new_values) == {**current, "config_changed": True}
        assert json.loads(events[2].old_values) == current


@pytest.mark.asyncio
async def test_user_access_and_deletions_are_audited(environment, monkeypatch):
    db, factory, _, actor, _ = environment
    db.add(Role(id=2, tenant_id=1, name="reviewer", label="Reviewer"))
    await db.commit()
    monkeypatch.setattr(core_db, "AsyncSessionLocal", factory)
    actor["is_admin"] = True
    app = FastAPI()
    app.include_router(admin.router, prefix="/admin")
    app.dependency_overrides[get_current_user] = lambda: actor
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        user_url = "/admin/users/2"
        update = {"is_active": False, "is_admin": True, "role_ids": [2], "email": "private@example.test"}
        response = await client.put(user_url, json=update)
        assert response.status_code == 200, response.text
        assert (await client.put(user_url, json=update)).status_code == 200
        assert (await client.delete(user_url)).status_code == 200
        assert (await client.delete("/admin/roles/2")).status_code == 200

    async with factory() as check:
        events = (await check.scalars(select(AuditLog).order_by(AuditLog.id))).all()
        assert [(item.action, item.resource_type, item.resource_id) for item in events] == [
            ("update_user_access", "user", 2), ("delete_user", "user", 2), ("delete_role", "role", 2),
        ]
        assert all((item.tenant_id, item.user_id) == (1, 1) for item in events)
        assert json.loads(events[0].old_values) == {"is_active": True, "is_admin": False, "role_ids": [1]}
        assert json.loads(events[0].new_values) == {"is_active": False, "is_admin": True, "role_ids": [2]}
        assert await check.get(User, 2) is None
        assert await check.get(Role, 2) is None
