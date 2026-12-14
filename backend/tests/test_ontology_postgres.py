"""Run against an explicitly selected, migrated disposable database. Creates a fresh test tenant."""

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text

from app.api.ontology_operations import configure_interface
from app.api.workflow import StepApprovalRequest, _act_on_step
from app.config import settings
from app.database import AsyncSessionLocal
from app.models.relational import AuditLog, Notification, Tenant, User, WorkflowApproval, WorkflowInstance
from app.services.ontology_actions import CompleteAction, SubmitAction, complete, offers, submit
from app.services.ontology_analysis import calculate
from app.services.ontology_interfaces import InterfaceBody, interface_for
from app.services.ontology_record_service import _published_type
from app.services.ontology_sets import Address, AnalysisRequest
from scripts.import_relationship_demo import import_fixture, verify

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(os.getenv("RUN_ONTOLOGY_POSTGRES") != "1", reason="Requires a disposable migrated PostgreSQL database"),
]


async def race(operation, count=2):
    ready = asyncio.Barrier(count)

    async def attempt():
        try:
            async with AsyncSessionLocal.begin() as db:
                await db.connection()
                await asyncio.wait_for(ready.wait(), timeout=15)
                return await operation(db)
        except HTTPException as exc:
            assert exc.status_code == 409, exc.detail
            return None

    results = await asyncio.wait_for(asyncio.gather(*(attempt() for _ in range(count))), timeout=60)
    assert results.count(None) == count - 1
    return next(item for item in results if item is not None)


async def test_concurrent_ontology_action_is_applied_once(monkeypatch):
    if settings.DATABASE_BACKEND != "postgresql" or not settings.POSTGRES_DB.startswith("ontology_verify_"):
        pytest.fail("Use a dedicated PostgreSQL database with the ontology_verify_ prefix")
    async with AsyncSessionLocal.begin() as db:
        if await db.scalar(text("SELECT current_database()")) != settings.POSTGRES_DB:
            pytest.fail("Connected to the wrong test database")
        tenant = Tenant(name="Validation", slug="ontology-" + uuid4().hex)
        db.add(tenant)
        await db.flush()
        actors = []
        for i in range(2):
            user = User(username=f"review-{i}", tenant_id=tenant.id, is_admin=True, hashed_password="disabled")
            db.add(user)
            await db.flush()
            actors.append(dict(uid=user.id, tenant_id=tenant.id, is_admin=True, sub=user.username))
        fixture = Path(__file__).resolve().parents[2] / "data" / "seed" / "material_fit_demo.json"
        demo = json.loads(fixture.read_text(encoding="utf-8"))
        await import_fixture(db, actors[0], demo)
        assert (await verify(db, actors[0], demo))["record_links"] == 7
    # From this point on the app is running with ordinary runtime settings.
    monkeypatch.setattr(settings, "FORM_DDL_ENABLED", False)
    submitter, reviewer = actors
    async with AsyncSessionLocal() as db:
        fit = await _published_type(db, tenant.id, code="demo_relation_process_fit")
        material = await _published_type(db, tenant.id, code="demo_relation_material_grade")
        request = AnalysisRequest(kind="match", roots=[Address(object_id=fit.id, key="FIT-01")],
                                  material=Address(object_id=material.id, key="FIT-MAT-B"))
        policy = InterfaceBody.model_validate(interface_for(fit))
        policy.action.enabled = True
        await configure_interface(fit.id, policy, db, submitter)
    async with AsyncSessionLocal() as db:
        graph, result = await calculate(db, submitter, request)
        offer, = await offers(graph, result)
        body = SubmitAction(analysis=request, target_instance_id=offer["target"]["instance_id"],
                            token=offer["token"], reason="并发验证")

    submitted = await race(lambda db: submit(db, submitter, body), count=3)
    wid = submitted["id"]
    review = StepApprovalRequest(expected_node_id="review", expected_step=1)
    await race(lambda db: _act_on_step(wid, review, "approve", reviewer, db=db))
    await race(lambda db: complete(db, submitter, wid, CompleteAction(outcome="已完成复核")))
    async with AsyncSessionLocal() as db:
        for model, condition, count in (
            (WorkflowInstance, WorkflowInstance.tenant_id == tenant.id, 1),
            (WorkflowApproval, WorkflowApproval.instance_id == wid, 1),
            (Notification, Notification.tenant_id == tenant.id, 2),
        ):
            assert await db.scalar(select(func.count()).select_from(model).where(condition)) == count
        events = await db.scalars(select(AuditLog.action).filter_by(
            tenant_id=tenant.id, resource_type="ontology_action",
        ).order_by(AuditLog.id))
        assert list(events) == ["submit", "approve", "complete"]
        graph, result = await calculate(db, submitter, request)
        offer, = await offers(graph, result)
        assert offer["history"][0]["outcome"] == "已完成复核"
        assert result["material_grade"]["key"] == "FIT-MAT-A"
