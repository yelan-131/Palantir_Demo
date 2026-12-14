"""Approval versions and detail row identities on synthetic records only."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import forms, workflow
from app.models.relational import (
    Base, Form, Tenant, User, WorkflowBinding, WorkflowDef, WorkflowDefVersion, WorkflowInstance,
)
from app.services import designer_permissions, form_application_lifecycle, records
from app.services.form_schemas import DynamicRecordUpdate, FormApplicationSubmit
from app.services.form_workflow_start import _start_form_workflows


USER = {"tenant_id": 1, "uid": 7}


@pytest.mark.parametrize("invalid", [0, -1, False, True, 1.0, "1"])
def test_versions_and_detail_ids_require_strict_positive_integers(invalid):
    with pytest.raises(ValidationError):
        FormApplicationSubmit(expected_status="draft", expected_row_version=invalid)
    with pytest.raises(ValidationError):
        DynamicRecordUpdate(expected_row_version=invalid)
    for key in ("detail_row_ids", "deleted_detail_row_ids"):
        with pytest.raises(ValidationError):
            DynamicRecordUpdate(**{key: {"lines": [invalid]}})


def test_only_new_detail_rows_allow_null_ids_and_legacy_requests_remain_valid():
    body = DynamicRecordUpdate(
        expected_row_version=4, detail_row_ids={"lines": [6, None]},
        deleted_detail_row_ids={"lines": [5]},
    )
    assert body.detail_row_ids == {"lines": [6, None]}
    with pytest.raises(ValidationError):
        DynamicRecordUpdate(deleted_detail_row_ids={"lines": [None]})
    assert DynamicRecordUpdate(data={}).expected_row_version is None
    assert FormApplicationSubmit(expected_status="rejected").expected_row_version is None


def test_delete_forwards_optional_version_and_rejects_nonpositive_query(monkeypatch):
    app = FastAPI()
    app.include_router(forms.router, prefix="/forms")
    db = object()
    app.dependency_overrides[forms.get_db] = lambda: db
    app.dependency_overrides[forms.get_current_user] = lambda: USER
    delete = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(records, "delete_record", delete)
    with TestClient(app) as client:
        path = "/forms/11/records/31"
        assert client.delete(path + "?expected_row_version=0").status_code == 422
        delete.assert_not_awaited()
        assert client.delete(path + "?expected_row_version=4").status_code == 200
        delete.assert_awaited_once_with(11, 31, db, USER, expected_row_version=4)
        assert client.delete(path).status_code == 200
        delete.assert_awaited_with(11, 31, db, USER, expected_row_version=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("status, expected", [("draft", None), ("draft", 1), ("rejected", 1)])
async def test_stale_submit_stops_before_workflow_or_audit(monkeypatch, status, expected):
    db = AsyncMock()
    form = SimpleNamespace(id=11, tenant_id=1)
    db.get.return_value = form
    read = AsyncMock(return_value={
        "id": 31, "row_version": 2, "schema_version": 5, "detail_row_ids": {"lines": [8]},
        "status": status, "data": {"lines": [{"amount": 3}]},
    })
    monkeypatch.setattr(records, "read_raw", read)
    monkeypatch.setattr(records, "require_record_permission", AsyncMock())
    monkeypatch.setattr(forms, "_ensure_form_permission", AsyncMock())
    monkeypatch.setattr(designer_permissions, "require_action", AsyncMock())
    monkeypatch.setattr(form_application_lifecycle, "enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(form_application_lifecycle, "metadata", AsyncMock(return_value={
        "status": status, "can_submit": True,
    }))
    monkeypatch.setattr(form_application_lifecycle, "audit", AsyncMock())
    monkeypatch.setattr(forms, "_start_form_workflows", AsyncMock())
    body = FormApplicationSubmit(expected_status=status, expected_row_version=expected)
    with pytest.raises(HTTPException) as error:
        await forms.submit_form_application(11, 31, body, db=db, user=USER)
    assert error.value.status_code == 409
    read.assert_awaited_once_with(db, form, 31, lock=True)
    forms._start_form_workflows.assert_not_awaited()
    form_application_lifecycle.audit.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_each_submission_freezes_its_own_content_and_ids_without_overwriting_business_keys():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            form = Form(id=11, tenant_id=1, name="Orders", code="orders", status="published")
            config = json.dumps({"domainCode": "form-approval:11", "steps": [{
                "type": "approval", "name": "Review", "node_id": "review",
                "assignee_rules": [{"type": "user", "value": ["7"]}],
            }]})
            db.add_all([
                Tenant(id=1, name="One", slug="one"), form,
                User(id=7, tenant_id=1, username="reviewer", hashed_password="unused"),
                WorkflowBinding(tenant_id=1, form_id=11, workflow_id=1, trigger_action="submit"),
                WorkflowDef(id=1, tenant_id=1, name="Review", version=2,
                            config=config, status="published"),
                WorkflowDefVersion(tenant_id=1, workflow_id=1, version=2,
                                   config=config, status="published"),
            ])
            await db.flush()
            for version in (3, 4):
                payload = {
                    "id": 31, "row_version": version, "schema_version": 5,
                    "detail_row_ids": {"lines": [100 + version]},
                    "data": {"row_version": "business", "lines": [{"amount": version}]},
                }
                await _start_form_workflows(
                    db, tenant_id=1, form=form, record_payload=payload, user=USER,
                )
            await _start_form_workflows(
                db, tenant_id=1, form=form, record_payload={"id": 32, "data": {}}, user=USER,
            )
            await db.commit()
            rows = (await db.scalars(select(WorkflowInstance).order_by(WorkflowInstance.id))).all()
            assert len(rows) == 3
            for version, row in zip((3, 4), rows):
                assert row.workflow_version == 2
                assert json.loads(row.form_data) == {
                    "row_version": "business", "lines": [{"amount": version}],
                }
                state = json.loads(row.workflow_state)
                assert state["source_schema_version"] == 5
                assert state["source_row_version"] == version
                assert state["source_detail_row_ids"] == {"lines": [100 + version]}
            legacy = json.loads(rows[-1].workflow_state)
            metadata = {"source_schema_version", "source_row_version", "source_detail_row_ids"}
            assert not metadata & legacy.keys()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("admin", [False, True])
async def test_historical_ids_exclude_hidden_or_masked_fields(monkeypatch, admin):
    db = AsyncMock()
    db.get.return_value = SimpleNamespace(id=11, tenant_id=1, name="Orders")
    frozen_ids = {"lines": [41], "hidden": [42], "masked": [43]}
    frozen_data = {key: [{"amount": 1}] for key in frozen_ids}
    instance = SimpleNamespace(
        id=9, initiator_id=7, title="Order", form_data=json.dumps(frozen_data),
        workflow_state=json.dumps({
            "variables": {"form_id": 11, "record_id": 31}, "source_row_version": 3,
            "source_schema_version": 5, "source_detail_row_ids": frozen_ids,
        }),
    )
    monkeypatch.setattr(records, "read_raw", AsyncMock(return_value={
        "id": 31, "data": {"lines": [{"amount": 2}]}, "detail_row_ids": {"lines": [99]},
        "row_version": 4, "schema_version": 6,
    }))
    monkeypatch.setattr(records, "record_allowed", AsyncMock(return_value=True))

    async def project(db, user, form, historical):
        assert historical["data"] == frozen_data and historical["detail_row_ids"] == frozen_ids
        assert historical["row_version"] == 3 and historical["schema_version"] == 5
        return {**historical, "data": {"lines": frozen_data["lines"], "masked": "***"}}

    monkeypatch.setattr(records, "project_record", project)
    actor = {**USER, "is_admin": admin}
    data, state, _ = await workflow._instance_read_view(db, instance, [], actor)
    assert "hidden" not in data and data["masked"] == "***"
    assert state["source_detail_row_ids"] == {"lines": [41]}
    assert state["source_row_version"] == 3 and state["source_schema_version"] == 5
