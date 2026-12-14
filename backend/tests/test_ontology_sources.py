from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.models.relational import DynamicRecord, Form, FormPermission, FormVersion, OntologyField
from app.services import records
from app.services.form_schemas import DynamicRecordUpdate
from app.services.ontology_sets import Address, Graph, service_state
from tests.test_ontology_records import ORDER, ROOT, configure, instance, object_client, published_field  # noqa: F401

pytestmark = pytest.mark.asyncio
SOURCES = f"{ROOT}/ontology-objects/1/record-sources"
DETAIL = f"{ROOT}/ontology-objects/1/record"


async def add_source(client, sessions):
    await configure(client)
    async with sessions.begin() as db:
        db.add_all([
            Form(id=4, tenant_id=1, code="delivery", name="交付计划", status="published"),
            FormVersion(tenant_id=1, form_id=4, version=1, status="published", snapshot={"fields": [
                published_field(4, "ref", unique=True), published_field(4, "due", kind="date"),
            ]}),
            OntologyField(tenant_id=1, object_id=1, code="due_date", name="交期", field_type="date"),
            FormPermission(tenant_id=1, form_id=4, role_id=1, action="view", effect="allow"),
            DynamicRecord(id=20, tenant_id=1, form_id=4, status="active", data={"ref": ORDER, "due": "2027-01-02"}),
            DynamicRecord(id=21, tenant_id=1, form_id=4, status="active", data={"ref": "JUST-PLAN", "due": "2027-02-02"}),
        ])
    body = {"form_id": 4, "mode": "supplement", "key_field": "ref",
            "property_fields": {"work_order_id": "ref", "due_date": "due"}}
    conflict = {**body, "property_fields": {"work_order_id": "ref", "planned": "due"}}
    assert (await client.post(SOURCES, json=conflict)).status_code == 409
    added = await client.post(SOURCES, json=body)
    assert added.status_code == 200, added.text
    row = added.json()["data"]["record_sources"][1]
    assert row["mode"] == "supplement"
    return row["id"]


async def test_supplement_is_read_only_and_only_enriches_visible_primary_rows(object_client):
    client, sessions, user = object_client
    source_id = await add_source(client, sessions)
    row = await instance(client, 1, ORDER)
    assert row["values"]["due_date"] == "2027-01-02"
    assert row["sources"]["due_date"]["source_name"] == "交付计划"
    assert row["binding_form"]["id"] == 1
    listing = (await client.get(DETAIL + "s")).json()["data"]
    assert listing["total"] == 1
    assert listing["items"][0]["values"] == row["values"]
    assert (await client.get(DETAIL, params={"key": "JUST-PLAN"})).status_code == 404
    edit = (await client.get(DETAIL + "-edit", params={"key": ORDER})).json()["data"]
    assert "due_date" not in edit["values"]
    user["is_admin"] = False
    assert (await instance(client, 1, ORDER))["values"]["due_date"] == "2027-01-02"
    async with sessions.begin() as db:
        db.add(FormPermission(tenant_id=1, form_id=4, role_id=1, action="view", field_name="due", effect="deny"))
    safe = await instance(client, 1, ORDER)
    assert "due_date" not in safe["values"] and "supplemental_sources" not in safe
    assert "due_date" not in safe["sources"]
    assert (await client.get(DETAIL + "s", params={"q": "2027-01-02"})).json()["data"]["total"] == 0
    user["is_admin"] = True
    async with sessions.begin() as db:
        db.add(DynamicRecord(id=22, tenant_id=1, form_id=4, status="active", data={"ref": ORDER, "due": "2027-03-02"}))
    assert (await client.get(DETAIL, params={"key": ORDER})).status_code == 409
    assert (await client.get(DETAIL + "s")).status_code == 409
    assert (await client.delete(f"{SOURCES}/{source_id}")).status_code == 200
    assert "due_date" not in (await instance(client, 1, ORDER))["values"]


async def test_empty_supplement_is_distinguished_from_a_denied_reference(object_client):
    client, sessions, user = object_client
    await add_source(client, sessions)
    async with sessions.begin() as db:
        order = await db.get(DynamicRecord, 1)
        order.data = {**order.data, "eta": "2020-08-04", "category": "在役"}
        (await db.get(DynamicRecord, 20)).data = {"ref": ORDER, "due": None}
    contract = {"role": "product_instance", "fields": {
        "commissioned_on": "eta", "operational_status": "category", "retirement_no": "due_date",
    }}
    response = await client.put(f"{ROOT}/ontology-objects/1/interface", json=contract)
    assert response.status_code == 200, response.text
    user["is_admin"] = False
    address = Address(object_id=1, key=ORDER)
    async with sessions.begin() as db:
        graph = await Graph.open(db, user)
        node = await graph.locate(address)
        assert node.item["values"]["due_date"] is None
        assert (await service_state(graph, node))["state"] == "active"
        db.add(FormPermission(tenant_id=1, form_id=4, role_id=1, action="view", field_name="due", effect="deny"))
    async with sessions() as db:
        graph = await Graph.open(db, user)
        node = await graph.locate(address)
        assert "due_date" in node.masked and "due_date" not in str(node.item)
        assert (await service_state(graph, node))["state"] == "unknown"


async def test_hidden_supplement_cannot_resolve_a_retirement_conflict(object_client):
    client, sessions, user = object_client
    await add_source(client, sessions)
    async with sessions.begin() as db:
        order = await db.get(DynamicRecord, 1)
        order.data = {**order.data, "eta": "2020-08-04", "category": "在役"}
        (await db.get(DynamicRecord, 3)).data = {"defect_id": "2024-08-04", "order_ref": ORDER}
        (await db.get(DynamicRecord, 4)).status = "archived"
        await db.execute(delete(FormPermission).filter_by(form_id=2, field_name="order_ref"))
    for object_id, role, fields in [
        (1, "product_instance", {"commissioned_on": "eta", "operational_status": "category", "retirement_no": "due_date"}),
        (2, "retirement", {"retired_on": "defect_id"}),
    ]:
        response = await client.put(f"{ROOT}/ontology-objects/{object_id}/interface", json={"role": role, "fields": fields})
        assert response.status_code == 200, response.text
    user["is_admin"] = False

    async def state():
        result = await client.post(f"{ROOT}/ontology-analysis", json={
            "kind": "trace", "roots": [{"object_id": 1, "key": ORDER}], "as_of": "2025-03-01",
        })
        assert result.status_code == 200, result.text
        product, = result.json()["data"]["items"]
        assert product["retirement"]["key"] == "2024-08-04"
        return product["state"]

    assert await state() == "unknown"
    async with sessions.begin() as db:
        db.add(FormPermission(tenant_id=1, form_id=4, role_id=1, action="view", field_name="due", effect="deny"))
    assert "due_date" not in (await instance(client, 1, ORDER))["values"]
    assert await state() == "unknown"
    for value in ("2024-08-04", None):
        async with sessions.begin() as db:
            await db.execute(delete(FormPermission).filter_by(form_id=4, field_name="due"))
            (await db.get(DynamicRecord, 20)).data = {"ref": ORDER, "due": value}
        assert await state() == "retired"


async def test_stable_address_survives_rename_but_not_replacement_or_wrong_type(object_client):
    client, sessions, _ = object_client
    await configure(client)
    before = (await instance(client, 1, ORDER))["instance_id"]
    async with sessions.begin() as db:
        order = await db.get(DynamicRecord, 1)
        order.data = {**order.data, "order_no": "RENAMED"}
    assert (await instance(client, 1, "RENAMED"))["instance_id"] == before
    ref = {"instance_id": before}
    assert (await client.get(DETAIL, params=ref)).json()["data"]["key"] == "RENAMED"
    assert (await client.get(DETAIL.replace("/1/", "/2/"), params=ref)).status_code == 404
    assert (await client.get(DETAIL, params={**ref, "key": ORDER})).status_code == 422
    async with sessions.begin() as db:
        order = await db.scalar(select(DynamicRecord).where(DynamicRecord.id == 1))
        order.created_at = datetime.now() + timedelta(days=1)
    assert (await client.get(DETAIL, params=ref)).status_code == 404


async def test_sqlite_long_instance_ids_round_trip_and_out_of_range_is_missing(object_client):
    client, sessions, _ = object_client
    await configure(client)
    async with sessions.begin() as db:
        db.add(DynamicRecord(id=10**18, tenant_id=1, form_id=1, status="active", data={"order_no": "LARGE"}))
    ref = (await instance(client, 1, "LARGE"))["instance_id"]
    assert (await client.get(DETAIL, params={"instance_id": ref})).json()["data"]["key"] == "LARGE"
    invalid = ref.replace(str(10**18), str(2**63))
    assert (await client.get(DETAIL, params={"instance_id": invalid})).status_code == 404


async def test_key_changes_cannot_silently_merge_another_record(object_client):
    client, sessions, user = object_client
    source_id = await add_source(client, sessions)
    with pytest.raises(HTTPException) as error:
        async with sessions.begin() as db:
            await records.update_record(4, 20, DynamicRecordUpdate(data={"ref": "NEW"}), db, user, defer_commit=True)
    assert error.value.status_code == 409 and "补充" in error.value.detail
    assert (await client.delete(f"{SOURCES}/{source_id}")).status_code == 200
    async with sessions.begin() as db:
        row = await db.get(DynamicRecord, 20)
        row.data = {**row.data, "ref": "OTHER"}
    added = await client.post(SOURCES, json={"form_id": 4, "key_field": "ref", "property_fields": {"work_order_id": "ref"}})
    assert added.status_code == 200, added.text
    with pytest.raises(HTTPException) as error:
        async with sessions.begin() as db:
            await records.update_record(4, 20, DynamicRecordUpdate(data={"ref": ORDER}), db, user, defer_commit=True)
    assert error.value.status_code == 409 and "其他记录来源" in error.value.detail
    assert (await instance(client, 1, "OTHER"))["key"] == "OTHER"
