"""Batch grouping in the tenant-scoped administrative audit API."""

import json
from datetime import datetime

import pytest
import pytest_asyncio
from fastapi import FastAPI, Header
from httpx import ASGITransport, AsyncClient
from sqlalchemy import null
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import admin
from app.api.deps import get_current_user
from app.core import db
from app.models.relational import AuditLog, Form


@pytest_asyncio.fixture
async def audit_client(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(AuditLog.__table__.create)
        await connection.run_sync(Form.__table__.create)
    sessions = async_sessionmaker(engine)
    monkeypatch.setattr(db, "AsyncSessionLocal", sessions)

    timestamp = datetime(2026, 11, 25, 14, 57, 2)
    batch = dict(tenant_id=1, user_id=10, action="import", resource_type="form", resource_id=42, timestamp=timestamp)
    record = dict(tenant_id=1, user_id=10, action="create", resource_type="physical_record", timestamp=timestamp)
    old_data = json.dumps({"form_id": 42, "source": "bulk-import"})
    async with sessions() as session:
        session.add_all([
            Form(id=42, tenant_id=1, code="batch", name="当前批次表单"),
            Form(id=43, tenant_id=2, code="private", name="其他租户表单"),
            Form(id=44, tenant_id=3, code="purchases", name="采购单"),
            Form(id=45, tenant_id=3, code="inventory", name="库存台账"),
            AuditLog(id=1, **batch, ip_address="2001:db8::10", operation_source="import",
                new_values=json.dumps({"count": 2, "form_id": 42, "form_name": "原批次表单"})),
            AuditLog(id=7, **{**batch, "tenant_id": 2, "user_id": 20},
                operation_source="ai", ai_run_id="example-run"),
        ])
        await session.flush()
        session.add_all([
            AuditLog(id=2, **record, resource_id=201, parent_event_id=1, ip_address="2001:db8::10",
                new_values='{"code": "batch-value-A", "form_id": 42}'),
            AuditLog(id=3, **record, resource_id=202, parent_event_id=1,
                old_values='{"code": "batch-value-B", "form_id": "42"}'),
            AuditLog(id=4, **record, resource_id=203, new_values=old_data, operation_source=null()),
            AuditLog(id=5, **record, resource_id=204, new_values=old_data, operation_source="ai", ai_run_id="example-run"),
            AuditLog(id=6, tenant_id=1, user_id=10, action="login_success", resource_type="auth",
                timestamp=timestamp, ip_address="192.0.2.10"),
            AuditLog(id=8, **{**record, "tenant_id": 2, "user_id": 20}, resource_id=201, parent_event_id=7),
            AuditLog(id=9, **{**record, "tenant_id": 2, "user_id": 20}, resource_id=205,
                parent_event_id=1, new_values='{"code": "other-tenant-value"}'),
        ])
        for event_id, action, resource, resource_id, old_values, new_values in [
            (10, "publish", "form", 44, None, '{"version": 8}'),
            (11, "create", "physical_record", 3, None, '{"form_id": 44, "data": {"name": "业务记录名称"}}'),
            (12, "delete", "physical_record", 3, '{"form_id": 45}', "damaged JSON"),
            (13, "create", "dynamic_record", 4, None, '{"form_id": 43}'),
            (14, "update", "dynamic_record", 5, '{"form_id": 46, "form_name": "历史表单"}', None),
            (15, "approve", "form_application:44", 3, None, "{}"),
            (16, "close", "alert:45", 3, None, "{}"),
            (17, "submit", "material:44", 3, None, "{}"),
            (18, "approve", "form_application:44:5", 3, None, '{"form_id": 44}'),
            (19, "create", "physical_record", 44, None, '{"data": {"form_id": 44, "form_name": "业务数据"}}'),
            (20, "create", "physical_record", 44, None, '{"form_id": 3000000000}'),
        ]:
            session.add(AuditLog(
                id=event_id, tenant_id=3, action=action, resource_type=resource, resource_id=resource_id,
                old_values=old_values, new_values=new_values, timestamp=timestamp,
            ))
        await session.commit()

    application = FastAPI()
    application.include_router(admin.router, prefix="/admin")

    async def principal(x_test_tenant: int = Header(default=1)):
        return {"tenant_id": x_test_tenant, "uid": 10 * x_test_tenant, "is_admin": True}

    application.dependency_overrides[get_current_user] = principal
    try:
        async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as client:
            yield client
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_audit_source_and_ai_run_filter_never_assume_legacy_source(audit_client):
    response = await audit_client.get("/admin/audit-logs", params={
        "group_batches": True, "operation_source": "ai", "keyword": "example-run",
    })
    assert response.status_code == 200, response.text
    events = response.json()["data"]
    assert [(event["id"], event["operation_source"], event["ai_run_id"]) for event in events] == [
        (5, "ai", "example-run"),
    ]

    response = await audit_client.get("/admin/audit-logs", params={"operation_source": "unrecorded"})
    assert response.status_code == 200, response.text
    events = response.json()["data"]
    assert [(event["id"], event["operation_source"], event["ai_run_id"]) for event in events] == [
        (4, None, None),
    ]


@pytest.mark.asyncio
async def test_grouped_list_counts_batches_once_and_keeps_same_time_legacy_rows(audit_client):
    response = await audit_client.get("/admin/audit-logs")
    assert response.status_code == 200, response.text
    ungrouped = response.json()
    assert ungrouped["total"] == 6
    assert ungrouped["summary"]["action_counts"] == {"create": 4, "import": 1, "login_success": 1}
    assert [row["id"] for row in ungrouped["data"]] == [6, 5, 4, 3, 2, 1]

    response = await audit_client.get("/admin/audit-logs", params={"group_batches": True})
    assert response.status_code == 200, response.text
    grouped = response.json()
    assert grouped["total"] == 4
    assert grouped["summary"] == {
        "resource_counts": {"physical_record": 2, "form": 1, "auth": 1},
        "action_counts": {"create": 2, "import": 1, "login_success": 1},
        "category_counts": {"business": 2, "data": 1, "auth": 1},
        "risk_counts": {"normal": 3, "high": 1},
    }
    assert [row["id"] for row in grouped["data"]] == [6, 5, 4, 1]
    assert [row["id"] for row in grouped["data"] if row["has_details"]] == [1]
    assert grouped["data"][-1]["form_name"] == "原批次表单"
    assert {row["id"]: row["ip_address"] for row in grouped["data"]} == {
        6: "192.0.2.10", 5: None, 4: None, 1: "2001:db8::10",
    }


@pytest.mark.asyncio
async def test_grouped_keyword_matches_same_tenant_batch_details_once(audit_client):
    params = {"group_batches": True, "keyword": "BATCH-VALUE", "category": "data", "risk": "high"}
    response = await audit_client.get("/admin/audit-logs", params=params)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["total"] == 1
    assert [row["id"] for row in payload["data"]] == [1]
    assert payload["summary"]["action_counts"] == {"import": 1}

    response = await audit_client.get("/admin/audit-logs", params={**params, "keyword": "other-tenant-value"})
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 0


@pytest.mark.asyncio
async def test_batch_details_paginate_and_keep_tenants_isolated(audit_client):
    for page, expected_ids in [(1, [2]), (2, [3]), (3, [])]:
        response = await audit_client.get("/admin/audit-logs/1/details", params={"page": page, "page_size": 1})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert (payload["total"], payload["page"], payload["page_size"]) == (2, page, 1)
        assert [row["id"] for row in payload["data"]] == expected_ids
        assert all(row["tenant_id"] == 1 for row in payload["data"])
        assert all((row["form_id"], row["form_name"]) == (42, "当前批次表单") for row in payload["data"])
        assert [row["ip_address"] for row in payload["data"]] == {
            1: ["2001:db8::10"], 2: [None], 3: [],
        }[page]

    other_tenant = {"X-Test-Tenant": "2"}
    assert (await audit_client.get("/admin/audit-logs/1/details", headers=other_tenant)).status_code == 404
    assert (await audit_client.get("/admin/audit-logs/7/details")).status_code == 404
    assert (await audit_client.get("/admin/audit-logs/2/details")).status_code == 404

    response = await audit_client.get("/admin/audit-logs/7/details", headers=other_tenant)
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 1
    assert [row["id"] for row in response.json()["data"]] == [8]


@pytest.mark.asyncio
async def test_form_context_resolves_without_confusing_record_ids_or_tenants(audit_client):
    response = await audit_client.get("/admin/audit-logs", headers={"X-Test-Tenant": "3"})
    assert response.status_code == 200, response.text
    contexts = {
        row["id"]: (row["form_id"], row["form_name"])
        for row in response.json()["data"]
    }
    assert contexts == {
        10: (44, "采购单"),
        11: (44, "采购单"),
        12: (45, "库存台账"),
        13: (43, None),
        14: (46, "历史表单"),
        15: (44, "采购单"),
        16: (45, "库存台账"),
        17: (44, "采购单"),
        18: (None, None),
        19: (None, None),
        20: (None, None),
    }
