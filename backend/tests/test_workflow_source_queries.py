"""Workflow source compatibility and query budgets on an isolated SQLite database."""
import json

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import workflow
from app.config import settings
from app.models.relational import (
    Base, DynamicRecord, Form, Tenant, User, WorkflowBinding, WorkflowDef,
    WorkflowDefVersion, WorkflowInstance,
)
from app.services.form_workflow_start import _protect_pending_form_record, _start_form_workflows


USER = {"tenant_id": 1, "uid": 7, "is_admin": True}
STEPS = [{"type": "approval", "name": "Review", "node_id": "review",
          "assignee_rules": [{"type": "user", "value": ["7"]}]}]
MANAGED = json.dumps({"domainCode": "form-approval:11", "steps": STEPS})
ORDINARY = json.dumps({"steps": STEPS})


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add_all([
                Tenant(id=1, name="One", slug="one"),
                Tenant(id=2, name="Two", slug="two"),
                User(id=7, tenant_id=1, username="reviewer", hashed_password="unused", is_admin=True),
                Form(id=11, tenant_id=1, code="order", name="Order", status="published"),
                DynamicRecord(id=31, tenant_id=1, form_id=11, data={}, created_by=7),
                WorkflowBinding(tenant_id=1, form_id=11, workflow_id=1, trigger_action="submit"),
            ])
            for workflow_id, config in [(1, MANAGED), (2, ORDINARY)]:
                session.add(WorkflowDef(id=workflow_id, tenant_id=1, name=f"Workflow {workflow_id}",
                                        version=1, config=config, status="published"))
                session.add(WorkflowDefVersion(tenant_id=1, workflow_id=workflow_id, version=1,
                                               config=config, status="published"))
            await session.commit()
            yield session
    finally:
        await engine.dispose()


def instance(record_id, *, legacy=False, workflow_id=1, tenant_id=1, status="pending", version=1):
    # Historical guards accept numeric strings in workflow_state.variables.
    variables = {"form_id": "11", "record_id": str(record_id)} if legacy else {
        "form_id": 11, "record_id": record_id,
    }
    return WorkflowInstance(
        tenant_id=tenant_id, workflow_id=workflow_id, workflow_version=version, title="Review",
        status=status, form_id=None if legacy else 11, record_id=None if legacy else record_id,
        workflow_state=json.dumps({"variables": variables}),
    )


async def assert_protected(db, record_id):
    with pytest.raises(HTTPException) as error:
        await _protect_pending_form_record(db, 1, 11, record_id)
    assert error.value.status_code == 409


@pytest.fixture(params=["legacy", "compare", "compatible"])
def lookup_mode(request, monkeypatch):
    monkeypatch.setattr(settings, "WORKFLOW_SOURCE_LOOKUP", request.param)
    return request.param


@pytest.mark.asyncio
async def test_guard_handles_mixed_sources_and_restricts_tenant_form_and_status(db, lookup_mode):
    db.add_all([
        instance(31), instance(32, legacy=True, status="in_progress"),
        instance(33, status="approved"), instance(34, legacy=True, status="rejected"),
        instance(35, tenant_id=2), instance(36, tenant_id=2, legacy=True),
    ])
    await db.flush()
    await assert_protected(db, 31)
    await assert_protected(db, 32)
    for record_id in (31, 32, 35, 36):
        await _protect_pending_form_record(db, 1, 12, record_id)
        # Neither a foreign instance nor a foreign definition may protect this tenant.
        await _protect_pending_form_record(db, 2, 11, record_id)
    for record_id in (33, 34, 35, 36, 37):
        await _protect_pending_form_record(db, 1, 11, record_id)


@pytest.mark.asyncio
async def test_guard_pins_the_snapshot_and_falls_back_only_when_missing(db, lookup_mode):
    # Both live definitions now have the opposite policy from their v1 snapshots.
    (await db.get(WorkflowDef, 1)).config = ORDINARY
    (await db.get(WorkflowDef, 2)).config = MANAGED
    db.add_all([
        # A snapshot from a mismatched tenant must not override the live fallback.
        WorkflowDefVersion(tenant_id=2, workflow_id=2, version=9, config=ORDINARY, status="published"),
        instance(31), instance(32, legacy=True),
        instance(33, workflow_id=2), instance(34, workflow_id=2, legacy=True),
        instance(35, workflow_id=2, version=None), instance(36, workflow_id=2, version=9, legacy=True),
    ])
    await db.flush()
    for record_id in (31, 32, 35, 36):
        await assert_protected(db, record_id)
    for record_id in (33, 34):
        await _protect_pending_form_record(db, 1, 11, record_id)
    definition = await db.get(WorkflowDef, 2)
    assert await workflow._instance_config(db, definition, 9) == json.loads(MANAGED)
    target = instance(36, workflow_id=2, version=9, legacy=True)
    target.id = 123
    assert await workflow._configs_for_instances(db, [target], {2: definition}) == {123: json.loads(MANAGED)}


@pytest.mark.asyncio
async def test_invalid_state_and_inferred_resource_cannot_create_new_locks(db, lookup_mode):
    inferred = instance(31)
    inferred.workflow_state = json.dumps({"resource_type": "dynamic_record", "resource_id": 31})
    invalid = instance(32, legacy=True)
    invalid.workflow_state = "[" * 2000 + "]" * 2000
    partial = instance(33, legacy=True)
    partial.form_id = 11
    db.add_all([inferred, invalid, partial])
    await db.flush()
    for record_id in (31, 32):
        await _protect_pending_form_record(db, 1, 11, record_id)
    await assert_protected(db, 33)


@pytest.mark.asyncio
async def test_compare_warns_on_drift_and_retains_original_decision(db, monkeypatch, caplog):
    monkeypatch.setattr(settings, "WORKFLOW_SOURCE_LOOKUP", "compare")
    conflict = instance(31)
    conflict.record_id = 32
    db.add(conflict)
    await db.flush()
    await assert_protected(db, 31)
    await _protect_pending_form_record(db, 1, 11, 32)
    assert caplog.text.count(f"Workflow source mismatch tenant=1 instance={conflict.id}") == 2
    assert "variables" not in caplog.text


@pytest.mark.asyncio
async def test_guard_select_count_does_not_grow_with_candidates(db, lookup_mode):
    # Ordinary workflows force the guard to check every candidate without an early 409.
    statements = []

    def count_selects(conn, cursor, sql, params, context, executemany):
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            statements.append(sql)

    engine = db.bind.sync_engine
    event.listen(engine, "before_cursor_execute", count_selects)
    try:
        counts = []
        for versions in (range(2, 4), range(4, 64)):
            for version in versions:
                db.add(WorkflowDefVersion(tenant_id=1, workflow_id=2, version=version,
                                          config=ORDINARY, status="published"))
                db.add(instance(31, legacy=bool(version % 2), workflow_id=2, version=version))
            await db.flush()
            statements.clear()
            await _protect_pending_form_record(db, 1, 11, 31)
            counts.append(len(statements))
        assert counts[0] == counts[1]
        assert counts[1] == 1
        assert ("UNION ALL" in statements[0]) == (lookup_mode == "compatible")
    finally:
        event.remove(engine, "before_cursor_execute", count_selects)


async def stored_source(db, instance_id):
    row = (await db.execute(text(
        "SELECT form_id, record_id, workflow_state FROM workflow_instances WHERE id = :id"
    ), {"id": instance_id})).one()
    return (row.form_id, row.record_id), json.loads(row.workflow_state)


@pytest.mark.asyncio
async def test_bound_start_persists_both_source_columns_and_routing_variables(db):
    started = await _start_form_workflows(
        db, tenant_id=1, form=await db.get(Form, 11), record_payload={"id": 31, "data": {}}, user=USER,
    )
    await db.commit()
    source, state = await stored_source(db, started[0]["instance_id"])
    assert source == (11, 31)
    assert state["variables"]["form_id"] == 11
    assert state["variables"]["record_id"] == state["resource_id"] == 31
    await assert_protected(db, 31)


@pytest.mark.asyncio
async def test_manual_start_preserves_explicit_partial_and_unlinked_sources(db, monkeypatch):
    async def use_test_session(query):
        return await query(db)

    monkeypatch.setattr(workflow, "_try_db", use_test_session)

    async def start(**kwargs):
        body = workflow.WorkflowStartRequest(title="Manual review", **kwargs)
        result = await workflow.start_instance(2, body, user=USER)
        return await stored_source(db, result["instance_id"])

    source, state = await start(variables={"form_id": 11, "record_id": 31})
    assert source == (11, 31)
    assert state["variables"]["form_id"] == 11 and state["variables"]["record_id"] == 31
    source, state = await start(variables={"form_id": 11}, resource_type="dynamic_record", resource_id=31)
    assert source == (11, 31)
    assert state["variables"]["form_id"] == 11 and state["resource_id"] == 31
    assert (await start(variables={"form_id": 11}))[0] == (11, None)
    assert (await start(resource_type="external", resource_id=31))[0] == (None, None)
    assert (await start())[0] == (None, None)
