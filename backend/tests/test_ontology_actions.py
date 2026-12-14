import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, select

from app.api import workflow
from app.api.deps import get_current_user
from app.models.relational import (
    AuditLog, DynamicRecord, Form, FormPermission, FormVersion, Notification, OntologyRecordLink, OntologyRelation, Role,
    User, UserRole, WorkflowDef, WorkflowInstance,
)
from app.services import records
from app.services.ontology_approval import visible_approval
from app.services.ontology_sets import Graph
from tests.test_ontology_analysis import ANALYSIS, analyze, load_demo
from tests.test_ontology_records import ROOT, configure, instance, object_client, published_field  # noqa: F401

pytestmark = pytest.mark.asyncio
ACTIONS = f"{ROOT}/ontology-actions"


async def prepare(sessions, reviewer=True):
    async with sessions.begin() as db:
        (await db.get(User, 1)).is_admin = True
        db.add(User(id=3, tenant_id=2, username="other", hashed_password="test", is_admin=True))
        if reviewer:
            db.add(User(id=2, tenant_id=1, username="second", hashed_password="test", is_admin=True))
            db.add(Role(id=2, tenant_id=1, name="quality", label="质量审核"))
            db.add(UserRole(tenant_id=1, user_id=2, role_id=2))


def workflow_client(monkeypatch, sessions, user):
    async def isolated(query):
        async with sessions() as db:
            return await query(db)
    monkeypatch.setattr(workflow, "_try_db", isolated)
    app = FastAPI()
    app.include_router(workflow.router)
    app.dependency_overrides[get_current_user] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def enable(client, ids, role, **policy):
    model = next(row for row in (await client.get(f"{ROOT}/ontology-objects")).json()["data"] if row["db_id"] == ids[role])
    body = {**model["business_interface"], "action": {"enabled": True, **policy}}
    saved = await client.put(f"{ROOT}/ontology-objects/{ids[role]}/interface", json=body)
    assert saved.status_code == 200, saved.text


def submit_body(request, result):
    offer = result["actions"][0]
    assert not offer["reason"], offer
    return {"analysis": request, "target_instance_id": offer["target"]["instance_id"],
            "reason": "复核已确认的追溯范围", "token": offer["token"]}


async def material_request(client, sessions, user, **policy):
    ids = await load_demo(sessions, user, "material_fit")
    await enable(client, ids, "process_fit", **policy)
    return {"kind": "match", "roots": [{"object_id": ids["process_fit"], "key": "FIT-01"}],
            "material": {"object_id": ids["material_grade"], "key": "FIT-MAT-B"}}


async def test_legacy_duplicate_trial_number_outside_material_cannot_authorize_submission(object_client):
    client, sessions, user = object_client
    await prepare(sessions)
    ids = await load_demo(sessions, user, "material_fit")
    await enable(client, ids, "process_fit")
    async with sessions.begin() as db:
        db.add_all([
            Form(id=99, tenant_id=1, code="external_tests", name="外部试验", status="published"),
            FormVersion(tenant_id=1, form_id=99, version=1, status="published", snapshot={"fields": [
                published_field(99, "ref", unique=True), published_field(99, "grade"),
            ]}),
        ])
    body = {"form_id": 99, "key_field": "ref", "property_fields": {"record_no": "ref", "grade_code": "grade"}}
    response = await client.post(f"{ROOT}/ontology-objects/{ids['aging_test']}/record-sources", json=body)
    assert response.status_code == 200, response.text
    request = {"kind": "match", "roots": [{"object_id": ids["process_fit"], "key": "FIT-01"}],
               "material": {"object_id": ids["material_grade"], "key": "FIT-MAT-B"}}
    application = submit_body(request, await analyze(client, **request))
    # Simulate legacy rows predating the union-source uniqueness guard.
    async with sessions.begin() as db:
        db.add(DynamicRecord(tenant_id=1, form_id=99, status="active", data={"ref": "FIT-TEST-B", "grade": "OTHER"}))
    result = await analyze(client, **request)
    assert result["trial_count"] == 1 and result["selected_trial"] is None
    assert result["status"] == "pending" and "token" not in result["actions"][0]
    assert (await client.post(ACTIONS, json=application)).status_code == 409


async def test_only_the_reached_manual_edge_can_make_a_trial_incomplete(object_client, monkeypatch):
    client, sessions, user = object_client
    await prepare(sessions)
    request = await material_request(client, sessions, user)
    monkeypatch.setattr("app.services.ontology_sets.MAX_ROWS", 32)
    async with sessions.begin() as db:
        relation = await db.scalar(select(OntologyRelation).filter_by(source_object_code="demo_relation_aging_test"))
        relation_id = relation.id
        source = await db.scalar(select(Form.id).filter_by(code=relation.source_object_code))
        target = await db.scalar(select(Form.id).filter_by(code=relation.target_object_code))
        # Historical endpoints no longer belong to the active projection. They
        # must not exhaust the traversal limit or hide later reachable links.
        await db.execute(insert(OntologyRecordLink), [
            dict(tenant_id=1, relation_id=relation_id, source_form_id=source, target_form_id=target,
                 source_record_id=i, target_record_id=i, source_created_at="old", target_created_at="old")
            for i in range(100, 133)
        ])

    async def manual(trial, grade):
        response = await client.post(f"{ROOT}/ontology-links", json={
            "relation_id": relation_id, "source_key": "FIT-TEST-" + trial, "target_key": "FIT-MAT-" + grade,
        })
        assert response.status_code == 200, response.text

    async def archive(code, key):
        async with sessions.begin() as db:
            form = await db.scalar(select(Form).filter_by(code="demo_relation_" + code))
            row, = [r async for r in records.iter_raw(db, form, equals=("record_no", key))]
            await records.set_record_status(db, form, row, "archived", user)

    await manual("C", "C")
    await archive("aging_test", "FIT-TEST-C")
    assert (await analyze(client, **request))["complete"]
    await archive("material_grade", "FIT-MAT-C")
    baseline = await analyze(client, **request)
    assert baseline["complete"] and baseline["selected_trial"]["key"] == "FIT-TEST-B"
    application = submit_body(request, baseline)
    await manual("D", "B")
    await archive("aging_test", "FIT-TEST-D")
    partial = await analyze(client, **request)
    assert not partial["complete"] and partial["selected_trial"] is None
    assert partial["status"] == "pending" and "token" not in partial["actions"][0]
    assert "FIT-TEST-D" not in str(partial)
    assert (await client.post(ACTIONS, json=application)).status_code == 409
    async with sessions() as db:
        assert await db.scalar(select(WorkflowInstance.id)) is None


async def test_submit_approve_complete_and_preserve_original_records(object_client, monkeypatch):
    client, sessions, user = object_client
    await prepare(sessions)
    request = await material_request(client, sessions, user, submit_role_id=1, review_role_id=2)
    result = await analyze(client, **request)
    body = submit_body(request, result)
    assert (await client.post(ACTIONS, json={**body, "status": "approved"})).status_code == 422
    assert (await client.post(ACTIONS, json={**body, "token": "0" * 64})).status_code == 409
    assert (await client.post(ACTIONS, json={**body, "reason": "  "})).status_code == 422
    submitted = await client.post(ACTIONS, json=body)
    assert submitted.status_code == 200, submitted.text
    data = submitted.json()["data"]
    assert data["kind"] == "material_substitution" and data["status"] == "pending"
    assert (await client.post(ACTIONS, json=body)).status_code == 409
    wid = data["id"]
    finish = f"{ACTIONS}/{wid}/complete"
    detail = f"/instances/{wid}"
    feedback = {"outcome": "已完成小批验证，记录归档"}
    assert (await client.post(finish, json=feedback)).status_code == 409
    async with workflow_client(monkeypatch, sessions, user) as wf:
        assert (await wf.post(detail + "/approve", json={"user_id": 2})).status_code == 403
        assert (await wf.get("/definitions")).json()["data"] == []
        safe = (await wf.get(detail)).json()
        assert "ontology_action" not in safe["workflow_state"] and "digest" not in json.dumps(safe)
        forbidden = await wf.post(f"/definitions/{safe['workflow_id']}/start", json={"title": "伪造"})
        assert forbidden.status_code == 409
        user["uid"] = 2
        assert (await client.post(ACTIONS, json=body)).status_code == 403
        queue = (await wf.get("/business-items", params={"view": "pending"})).json()["data"]["items"]
        assert len(queue) == 1 and queue[0]["workflow"]["id"] == wid
        assert "objectInstance=" in queue[0]["route_path"]
        assert "FIT-MAT-B" in str(queue[0]["fields"])
        assert "FIT-MAT-A" in str(queue[0]["fields"]) and "FIT-TEST-B" in str(queue[0]["fields"])
        assert "MPa" in str(queue[0]["fields"]) and "digest" not in str(queue[0])
        details = {field["label"]: field["value"] for field in queue[0]["fields"]}
        assert all(details[check["label"]] == check["explanation"] for check in result["checks"])
        assert queue[0]["summary"] == "FIT-01 · FIT-MAT-B"
        review = (await analyze(client, **request))["actions"][0]["history"][0]
        assert review["view"] == "pending" and not review["can_complete"]
        approved = await wf.post(detail + "/approve", json={"comment": "同意复核", "expected_node_id": "review"})
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "approved"
        assert (await wf.post(detail + "/approve", json={})).status_code == 409
        assert (await client.post(finish, json=feedback)).status_code == 403
    user["uid"] = 1
    pending = (await analyze(client, **request))["actions"][0]
    assert pending["history"][0]["can_complete"] and "token" not in pending
    assert (await client.post(finish, json=feedback)).json()["data"]["status"] == "completed"
    assert (await client.post(finish, json=feedback)).status_code == 409
    assert (await client.post(ACTIONS, json=body)).status_code == 409  # cannot replay after completion
    final = await analyze(client, **request)
    assert final["actions"][0]["history"][0]["outcome"] == feedback["outcome"]
    assert final["material_grade"]["key"] == "FIT-MAT-A"
    row = await instance(client, request["roots"][0]["object_id"], "FIT-01")
    assert row["record_metadata"] == {"tags": None, "properties": []}
    async with sessions() as db:
        logs = (await db.scalars(select(AuditLog).filter_by(resource_type="ontology_action"))).all()
        assert [entry.action for entry in logs] == ["submit", "approve", "complete"]
        assert not any(body["reason"] in entry.new_values for entry in logs)
        notices = (await db.scalars(select(Notification).filter_by(resource_id=wid))).all()
        assert {row.user_id for row in notices} == {1, 2}
        assert all("FIT-MAT" not in row.content for row in notices)


async def test_quality_review_dates_rejection_and_resubmission(object_client, monkeypatch):
    client, sessions, user = object_client
    await prepare(sessions)

    def in_service(rows):
        rows["retirement"][0]["retired_on"] = "2099-01-01"
        rows["product_instance"][0]["operational_status"] = "在役"

    ids = await load_demo(sessions, user, "product_lifecycle", in_service)
    request = {"kind": "trace", "roots": [{"object_id": ids["material_lot"], "key": "PLM-IN-01"}]}
    assert "token" not in (await analyze(client, **request))["actions"][0]
    await enable(client, ids, "product_instance")
    for day in ("2025-12-13", "2099-03-02"):
        assert "token" not in (await analyze(client, **request, as_of=day))["actions"][0]
    body = submit_body(request, await analyze(client, **request))
    fake = {**body, "analysis": {**request, "as_of": "2025-12-13"}}
    assert (await client.post(ACTIONS, json=fake)).status_code == 409
    submitted = (await client.post(ACTIONS, json=body)).json()["data"]
    assert submitted["kind"] == "quality_review"
    async with workflow_client(monkeypatch, sessions, user) as wf:
        user["uid"] = 2
        reject = f"/instances/{submitted['id']}/reject"
        assert (await wf.post(reject, json={})).status_code == 422
        assert (await wf.post(reject, json={"comment": "请补充检测报告"})).json()["status"] == "rejected"
        user["uid"] = 1
        assert (await client.post(ACTIONS, json=body)).status_code == 409
        refreshed = await analyze(client, **request)
        assert refreshed["actions"][0]["history"][0]["status"] == "rejected"
        next_item = (await client.post(ACTIONS, json=submit_body(request, refreshed))).json()["data"]
        assert next_item["id"] != submitted["id"]
        assert (await wf.post(f"/instances/{next_item['id']}/cancel")).json()["status"] == "cancelled"
    async with sessions() as db:
        assert len((await db.scalars(select(WorkflowDef))).all()) == 1


async def test_inputs_rechecked_at_submit_and_approval_and_revocation(object_client, monkeypatch):
    client, sessions, user = object_client
    await prepare(sessions)
    request = await material_request(client, sessions, user, review_role_id=2)
    body = submit_body(request, await analyze(client, **request))

    async def strength(value):
        async with sessions.begin() as db:
            form = await db.scalar(select(Form).filter_by(code="demo_relation_aging_test"))
            row = await records.read_raw(db, form, 2)
            await records.write_fields(db, form, row, {"tensile_strength": value}, user=user, system=True)

    await strength(59)
    assert (await client.post(ACTIONS, json=body)).status_code == 409
    fresh = await analyze(client, **request)
    submitted = (await client.post(ACTIONS, json=submit_body(request, fresh))).json()["data"]
    await strength(25)
    detail = f"/instances/{submitted['id']}"
    async with workflow_client(monkeypatch, sessions, user) as wf:
        user["uid"] = 2
        held = (await wf.get(detail)).json()
        assert "证据或审批配置已变化" in str(held) and "25 MPa" not in str(held)
        assert (await wf.post(detail + "/approve", json={})).status_code == 409
        async with sessions.begin() as db:
            role = await db.scalar(select(UserRole).filter_by(user_id=2))
            await db.delete(role)
        assert (await wf.get(detail)).status_code == 403
        revoked = (await analyze(client, **request))["actions"][0]
        assert not revoked["history"] and "token" not in revoked
        assert (await wf.post(detail + "/reject", json={"comment": "已复核"})).status_code == 403
        user.update(uid=3, tenant_id=2)
        assert (await wf.get(detail)).status_code == 404
        assert (await client.post(f"{ACTIONS}/{submitted['id']}/complete", json={"outcome": "越权"})).status_code == 404
    async with sessions() as db:
        assert (await db.get(WorkflowInstance, submitted["id"])).status == "pending"


async def test_inbox_rows_do_not_share_another_analysis_scan_budget(object_client, monkeypatch):
    client, sessions, user = object_client
    await prepare(sessions)
    await configure(client)
    request = await material_request(client, sessions, user)
    body = submit_body(request, await analyze(client, **request))
    wid = (await client.post(ACTIONS, json=body)).json()["data"]["id"]
    user["uid"] = 2
    monkeypatch.setattr("app.services.ontology_sets.MAX_ROWS", 11)
    async with sessions() as db:
        graph = await Graph.open(db, user)
        await graph.rows("WorkOrder")
        entry = await db.get(WorkflowInstance, wid)
        data, _, _ = await visible_approval(db, user, entry, json.loads(entry.workflow_state), graph=graph)
        assert data.get("依据试验") == "FIT-TEST-B"
        assert "复核提示" not in data


async def test_feedback_history_requires_original_source_access_after_role_change(object_client, monkeypatch):
    client, sessions, user = object_client
    await prepare(sessions)
    ids = await load_demo(sessions, user, "material_fit")
    await enable(client, ids, "process_fit", submit_role_id=1)
    # Start from the specification. Later the submitter still sees the fit but
    # loses access to the source specification and cannot read the private outcome.
    request = {"kind": "match", "roots": [{"object_id": ids["product_spec"], "key": "FIT-SPEC-01"}],
               "material": {"object_id": ids["material_grade"], "key": "FIT-MAT-B"}}
    body = submit_body(request, await analyze(client, **request))
    wid = (await client.post(ACTIONS, json=body)).json()["data"]["id"]
    async with workflow_client(monkeypatch, sessions, user) as wf:
        user["uid"] = 2
        assert (await wf.post(f"/instances/{wid}/approve", json={})).status_code == 200
        user["uid"] = 1
        assert (await client.post(f"{ACTIONS}/{wid}/complete", json={"outcome": "内部复核结论"})).status_code == 200
        async with sessions.begin() as db:
            (await db.get(User, 1)).is_admin = False
            forms = await db.scalars(select(Form).where(Form.code.like("demo_relation_%")))
            for form in forms:
                if form.code != "demo_relation_product_spec":
                    db.add(FormPermission(tenant_id=1, form_id=form.id, role_id=1, action="view", effect="allow"))
        user["is_admin"] = False
        result = await analyze(client, kind="match", roots=[{"object_id": ids["process_fit"], "key": "FIT-01"}])
        assert result["actions"][0]["history"] == [] and "内部复核结论" not in str(result)
        assert (await wf.get(f"/instances/{wid}")).status_code == 403


async def test_missing_independent_approver_never_creates_partial_workflow(object_client):
    client, sessions, user = object_client
    await prepare(sessions, reviewer=False)
    request = await material_request(client, sessions, user)
    body = submit_body(request, await analyze(client, **request))
    assert (await client.post(ACTIONS, json=body)).status_code == 409
    async with sessions() as db:
        assert not await db.scalar(select(WorkflowInstance))
        assert not await db.scalar(select(WorkflowDef))
        assert not await db.scalar(select(Notification))
