import pytest
from sqlalchemy import select

from app.models.relational import DynamicRecord, OntologyField
from tests.test_ontology_records import ORDER, ROOT, configure, object_client  # noqa: F401


@pytest.mark.asyncio
async def test_relationship_start_filters_use_published_attributes_and_visible_values(object_client):
    client, sessions, user = object_client
    await configure(client)
    async with sessions.begin() as db:
        types = {"planned": "integer", "completed": "integer", "eta": "datetime", "urgent": "boolean"}
        for field in (await db.scalars(select(OntologyField).where(OntologyField.code.in_(types)))).all():
            field.field_type = types[field.code]
        record = await db.get(DynamicRecord, 1)
        record.data = {**record.data, "eta": "2026-12-02T14:30:00", "urgent": False}
        db.add(DynamicRecord(tenant_id=1, form_id=1, status="active", data={
            "order_no": "WO-SECOND", "completed": 400, "eta": "2026-12-03T00:00:00", "urgent": False,
        }))

    path = f"{ROOT}/ontology-objects/1/records/search"
    filters = [
        {"field": "", "operator": "contains", "value": "wo-"},
        {"field": "completed", "operator": "gte", "value": "350"},
        {"field": "eta", "operator": "lte", "value": "2026-12-02"},
        {"field": "urgent", "operator": "eq", "value": "false"},
    ]
    response = await client.post(path, json={"filters": filters, "page_size": 1})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["total"] == 1
    assert [item["key"] for item in response.json()["data"]["items"]] == [ORDER]

    response = await client.post(path, json={"filters": [{"field": "planned", "operator": "eq", "value": "800"}]})
    assert response.json()["data"]["total"] == 1
    user["is_admin"] = False
    response = await client.post(path, json={"filters": [{"field": "planned", "operator": "eq", "value": "800"}]})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["total"] == 0


@pytest.mark.asyncio
async def test_relationship_start_filters_reject_unknown_properties_and_bad_conditions(object_client):
    client, _, _ = object_client
    await configure(client)
    path = f"{ROOT}/ontology-objects/1/records/search"
    for condition in (
        {"field": "missing", "operator": "eq", "value": "a"},
        {"field": "", "operator": "gte", "value": "a"},
        {"field": "", "operator": "eq", "value": " "},
    ):
        response = await client.post(path, json={"filters": [condition]})
        assert response.status_code == 422, response.text
