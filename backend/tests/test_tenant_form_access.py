"""Form-code reuse must not grant access to another tenant's records or DDL."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api import admin
from app.core.permissions import allowed_form_fields, evaluate_form_permission
from app.models.relational import Form, RolePermission, User
from app.services.form_creation import stage_form_definition
from app.services.form_schemas import FormCreate
from tests.test_record_service import environment


@pytest.mark.asyncio
async def test_permissions_resolve_the_tenant_before_matching_code_or_admin(environment, monkeypatch):
    db, _, own, principal, _ = environment
    db.add(Form(id=52, tenant_id=2, code=own.code, name="Other tenant"))
    db.add(RolePermission(tenant_id=1, role_id=1, resource_type="form", resource_key=own.code,
                          action="view", effect="allow"))
    await db.flush()
    monkeypatch.setattr(admin, "write_audit_log", AsyncMock())
    for is_admin in (False, True):
        actor = {**principal, "is_admin": is_admin}
        (await db.get(User, actor["uid"])).is_admin = is_admin
        cache = {}
        assert (await evaluate_form_permission(actor, own.id, "view", db, cache=cache))["allowed"]
        for foreign_id in (52, 404):
            decision = await evaluate_form_permission(actor, foreign_id, "view", db, cache=cache)
            assert not decision["allowed"] and not decision["matched"]
            assert not await allowed_form_fields(actor, foreign_id, "view",
                                                 [SimpleNamespace(field_name="title")], db, cache=cache)
            response = await admin.simulate_permission(admin.PermissionSimulateRequest(
                user_id=actor["uid"], form_id=foreign_id, resource_type="form",
                resource_key=own.code, action="view",
            ), user_ctx={**actor, "is_admin": True}, db=db)
            assert not response["data"]["allowed"]


@pytest.mark.asyncio
async def test_designer_table_names_are_tenant_scoped_and_cannot_be_reclaimed(environment):
    db, _, _, principal, _ = environment
    db.add(User(id=3, tenant_id=2, username="other-owner", hashed_password="unused"))
    await db.flush()

    async def create(tenant, code, **kwargs):
        return await stage_form_definition(
            FormCreate(name="Example", code=code, **kwargs), db,
            {**principal, "tenant_id": tenant, "uid": 1 if tenant == 1 else 3, "is_admin": True}, fields=[],
        )

    for tenant in (1, 2):
        target = await create(tenant, "shared-code")
        assert target.table_name == f"t{tenant}_business_shared_code"
    with pytest.raises(HTTPException) as conflict:
        await create(1, "shared_code")
    assert conflict.value.status_code == 409
    with pytest.raises(HTTPException) as denied:
        await create(2, "other", table_name="t1_business_shared_code", storage_mode="physical_table")
    assert denied.value.status_code == 403
    await db.execute(text("CREATE TABLE business_orphan(id INTEGER)"))
    with pytest.raises(HTTPException) as existing:
        await create(1, "orphan", table_name="business_orphan", storage_mode="physical_table")
    assert existing.value.status_code == 409
    with pytest.raises(HTTPException) as truncated:
        await create(1, "a" * 80)
    assert truncated.value.status_code == 400
    # PostgreSQL fixture teardown rolls back the staged tables and their references.
    await db.rollback()
