from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import semantic_assets
from app.api.deps import get_current_user, get_db
from app.models.relational import (
    Application,
    AuditLog,
    Base,
    DataSource,
    DataSourceMetadata,
    Form,
    KnowledgeObjectLink,
    OntologyCandidate,
    OntologyField,
    OntologyMapping,
    OntologyMappingLayout,
    OntologyObject,
    OntologyObjectSource,
    OntologyPublishLog,
    OntologyRecordLink,
    OntologyRelation,
    OntologyRelationRule,
    OntologySourceProperty,
    OntologyVersion,
    Tenant,
)

OBJECTS_URL = "/api/v1/semantic-assets/ontology-objects"
RELATIONS_URL = "/api/v1/semantic-assets/ontology-relations"
MODEL_TABLES = (
    OntologyObject, OntologyField, OntologyRelation, OntologyMapping,
    OntologyObjectSource, OntologySourceProperty, OntologyRelationRule, OntologyRecordLink,
)


def record_source(form_id, key_field, properties):
    return OntologyObjectSource(tenant_id=1, form_id=form_id, key_field=key_field, properties=[
        OntologySourceProperty(field=field, form_field=form_field) for field, form_field in properties
    ])


def match_rule(source_field, target_field):
    return OntologyRelationRule(tenant_id=1, rule_type="property_match", source_field=source_field, target_field=target_field)


@asynccontextmanager
async def semantic_client(*models, user=None):
    user = user if user is not None else {"uid": 1, "tenant_id": 1, "is_admin": True}
    if {OntologyObject, OntologyRelation} & set(models):
        models = tuple(dict.fromkeys((*models, *MODEL_TABLES)))
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                Base.metadata.create_all,
                tables=[model.__table__ for model in (Tenant, *models)],
            )
        async with sessions.begin() as db:
            db.add(Tenant(id=1, name="Demo", slug="demo"))

        async def open_session():
            async with sessions() as db:
                yield db

        async def current_user():
            return user

        app = FastAPI()
        app.include_router(semantic_assets.router, prefix="/api/v1/semantic-assets")
        app.dependency_overrides[get_db] = open_session
        app.dependency_overrides[get_current_user] = current_user
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, sessions
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_asset_catalog_reads_sqlite_tables_and_skips_views():
    async with semantic_client(Application, DataSource) as (client, sessions):
        async with sessions.begin() as db:
            await db.execute(text("CREATE VIEW knowledge_object_links AS SELECT 1 AS id"))
            db.add(Application(tenant_id=1, code="catalog-test", name="Catalog test"))
        response = await client.get("/api/v1/semantic-assets/data-assets")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["source"] == "database"
    tables = {table["name"]: table for asset in payload["data"] for table in asset["tables"]}
    assert tables["applications"]["rows"] == 1
    assert "knowledge_object_links" not in tables


@pytest.mark.asyncio
async def test_create_and_update_ontology_object_return_persisted_fields():
    url = "/api/v1/semantic-assets/ontology-objects"
    body = {
        "code": "mes_work_order",
        "name": "MES 工单",
        "fields": [{"code": "work_order_id", "label": "工单号"}],
    }
    async with semantic_client(OntologyObject, OntologyField) as (client, _sessions):
        created = await client.post(url, json=body)
        assert created.status_code == 200, created.text
        persisted = created.json()["data"]
        assert [(field["code"], field["label"]) for field in persisted["fields"]] == [
            ("work_order_id", "工单号"),
        ]

        body["fields"] = [
            {"code": "work_order_id", "label": "外部工单号"},
            {"code": "planned_qty", "label": "计划量", "field_type": "integer"},
        ]
        updated = await client.put(f"{url}/{persisted['id']}", json=body)
        assert updated.status_code == 200, updated.text
        assert [(field["code"], field["label"], field["type"]) for field in updated.json()["data"]["fields"]] == [
            ("work_order_id", "外部工单号", "string"),
            ("planned_qty", "计划量", "integer"),
        ]

        readback = await client.get(url)
        assert readback.status_code == 200, readback.text
        assert readback.json()["data"] == [updated.json()["data"]]


@pytest.mark.asyncio
async def test_semantic_mapping_workbench_returns_object_field_nodes():
    async with semantic_client(
        OntologyObject,
        OntologyField,
        DataSource,
        DataSourceMetadata,
        OntologyCandidate,
        OntologyMapping,
        OntologyMappingLayout,
    ) as (client, sessions):
        async with sessions.begin() as db:
            db.add(OntologyObject(
                tenant_id=1,
                code="mes_work_order",
                name="MES 工单",
                status="published",
                fields=[OntologyField(tenant_id=1, code="work_order_id", name="工单号")],
            ))
            db.add(DataSource(id=5, tenant_id=1, name="MES", source_type="postgresql", connection_config="{}"))
            db.add(DataSourceMetadata(
                tenant_id=1,
                source_id=5,
                entity_name="work_orders",
                fields=[{"name": "work_order_id", "type": "text"}],
            ))
        response = await client.get(
            "/api/v1/semantic-assets/semantic-mapping/workbench",
            params={"source_id": 5, "object_code": "mes_work_order"},
        )

    assert response.status_code == 200, response.text
    workbench = response.json()["data"]
    node_id = "object-field:mes_work_order.work_order_id"
    nodes = {node["id"]: node for node in workbench["nodes"]}
    assert "source-field:5:work_orders.work_order_id" in nodes
    assert nodes[node_id]["label"] == "工单号"
    assert nodes[node_id]["data"] == {
        "object_code": "mes_work_order",
        "field": {"code": "work_order_id", "label": "工单号", "type": "string"},
    }
    assert any(edge["target"] == node_id for edge in workbench["edges"])


@pytest.mark.asyncio
async def test_manual_mapping_preserves_existing_attributes_and_adds_missing_ones():
    base_url = "/api/v1/semantic-assets"
    workbench_url = f"{base_url}/semantic-mapping/workbench"
    candidates_url = f"{base_url}/semantic-mapping/candidates"
    scope = {"source_id": 5, "object_code": "mes_work_order"}
    planned_id = "source-field:5:work_orders.planned_qty"
    completed_id = "source-field:5:work_orders.completed_qty"
    unused_id = "source-field:5:work_orders.unmapped"
    async with semantic_client(
        OntologyObject, OntologyField, DataSource, DataSourceMetadata,
        OntologyCandidate, OntologyMapping, OntologyMappingLayout, OntologyPublishLog, AuditLog,
    ) as (client, sessions):
        async with sessions.begin() as db:
            db.add(OntologyObject(
                tenant_id=1, code="mes_work_order", name="MES 工单", status="published",
                fields=[OntologyField(
                    tenant_id=1, code="planned", name="计划产量", field_type="integer", source_ref="existing",
                )],
            ))
            db.add(DataSource(id=5, tenant_id=1, name="MES", source_type="postgresql", connection_config="{}"))
            db.add(DataSourceMetadata(
                tenant_id=1, source_id=5, entity_name="work_orders",
                fields=[{"name": f"column_{index}"} for index in range(12)] + [
                    {"name": name, "type": "integer"} for name in ("planned_qty", "completed_qty", "unmapped")
                ],
            ))

        async def make_candidate(source, field):
            response = await client.post(candidates_url, json={
                "source_node": {"data": {
                    "source_id": 5, "entity_name": "work_orders", "field_name": source, "field": {"type": "integer"},
                }},
                "target_node": {"data": {"object_code": "mes_work_order", "field": field}},
            })
            assert response.status_code == 200, response.text
            return response.json()["data"]

        planned = await make_candidate("planned_qty", {"code": "planned", "label": "错误名称", "type": "string"})
        completed = await make_candidate("completed_qty", {"code": "completed", "label": "已完成量", "type": "integer"})
        assert "field" not in planned["payload"]
        assert completed["payload"]["field"]["code"] == "completed"

        pending = await client.get(workbench_url, params=scope)
        assert pending.status_code == 200, pending.text
        pending_data = pending.json()["data"]
        pending_nodes = {node["id"] for node in pending_data["nodes"]}
        assert planned_id in pending_nodes
        assert any(edge["id"] == f"candidate:{planned['id']}" for edge in pending_data["edges"])
        assert all(edge["source"] in pending_nodes and edge["target"] in pending_nodes for edge in pending_data["edges"])

        for candidate in (planned, completed):
            approved = await client.post(f"{candidates_url}/{candidate['id']}/approve")
            assert approved.status_code == 200, approved.text
            assert approved.json()["data"]["created"]["mapping"]["status"] == "approved"

        workbench = await client.get(workbench_url, params=scope)
        assert workbench.status_code == 200, workbench.text
        data = workbench.json()["data"]

    properties = {field["code"]: field for field in data["objects"][0]["fields"]}
    assert (properties["planned"]["label"], properties["planned"]["type"], properties["planned"]["source_field"]) == (
        "计划产量", "integer", "existing",
    )
    assert (properties["completed"]["label"], properties["completed"]["type"]) == ("已完成量", "integer")
    nodes = {node["id"] for node in data["nodes"]}
    assert {planned_id, completed_id}.issubset(nodes)
    assert unused_id not in nodes
    assert {edge["source"] for edge in data["edges"] if edge["type"] == "semantic_mapping"} == {planned_id, completed_id}


@pytest.mark.asyncio
async def test_model_writes_require_admin():
    user = {"uid": 2, "tenant_id": 1, "is_admin": False}
    async with semantic_client(*MODEL_TABLES, user=user) as (client, _sessions):
        writes = [
            ("post", OBJECTS_URL, {"code": "Asset", "name": "资产"}),
            ("put", f"{OBJECTS_URL}/1", {"code": "Asset", "name": "资产"}),
            ("post", RELATIONS_URL, {"name": "关联", "source_object_code": "A", "target_object_code": "B"}),
            ("put", f"{RELATIONS_URL}/1", {"name": "关联", "relation_type": "USES", "source_object_code": "A", "target_object_code": "B"}),
            ("delete", f"{RELATIONS_URL}/1", None),
            ("post", "/api/v1/semantic-assets/ontology/publish", {}),
            ("post", "/api/v1/semantic-assets/ontology-candidates/1/approve", {}),
        ]
        for method, url, body in writes:
            response = await client.request(method, url, json=body)
            assert response.status_code == 403, (url, response.text)
        listed = await client.get(OBJECTS_URL)
        assert listed.status_code == 200, listed.text


@pytest.mark.asyncio
async def test_deprecating_keeps_property_names_and_code_cannot_be_reused():
    async with semantic_client(*MODEL_TABLES) as (client, _sessions):
        created = await client.post(OBJECTS_URL, json={
            "code": "Asset", "name": "资产", "status": "published",
            "fields": [{"code": "asset_no", "label": "资产编号"}],
        })
        assert created.status_code == 200, created.text
        obj = created.json()["data"]

        duplicate = await client.post(OBJECTS_URL, json={"code": "Asset", "name": "另一个资产"})
        assert duplicate.status_code == 409, duplicate.text

        deprecated = await client.put(f"{OBJECTS_URL}/{obj['id']}", json={**obj, "status": "deprecated"})
        assert deprecated.status_code == 200, deprecated.text
        assert [(field["code"], field["label"]) for field in deprecated.json()["data"]["fields"]] == [("asset_no", "资产编号")]

        reused = await client.post(OBJECTS_URL, json={"code": "Asset", "name": "新资产"})
        assert reused.status_code == 409, reused.text
        assert "已废弃" in reused.json()["detail"]


@pytest.mark.asyncio
async def test_updating_properties_removes_omitted_ones_unless_in_use():
    async with semantic_client(*MODEL_TABLES) as (client, sessions):
        async with sessions.begin() as db:
            fields = [OntologyField(tenant_id=1, code=code, name=label) for code, label in (
                ("asset_no", "资产编号"), ("supplier", "供应商"), ("notes", "备注"), ("spare", "备用"),
            )]
            db.add(OntologyObject(
                id=7, tenant_id=1, code="Asset", name="资产", status="published",
                sources=[record_source(1, "no", [(fields[0], "no")])], fields=fields,
            ))
            db.add(OntologyMapping(
                tenant_id=1, source_system="1", source_entity="assets", source_field="supplier_name",
                target_object_code="Asset", target_field_code="supplier", status="approved",
            ))
        url = f"{OBJECTS_URL}/7"
        body = {"code": "Asset", "name": "资产", "status": "published"}

        blocked = await client.put(url, json={**body, "fields": [{"code": "notes", "label": "备注"}]})
        assert blocked.status_code == 409, blocked.text
        assert "资产编号" in blocked.json()["detail"] and "供应商" in blocked.json()["detail"]

        kept = [{"code": code, "label": label} for code, label in (("asset_no", "资产编号"), ("supplier", "供应商"), ("notes", "备注"))]
        updated = await client.put(url, json={**body, "fields": kept})
        assert updated.status_code == 200, updated.text
        assert [field["code"] for field in updated.json()["data"]["fields"]] == ["asset_no", "supplier", "notes"]

        described = await client.put(url, json={**body, "description": "只改说明"})
        assert described.status_code == 200, described.text
        assert [field["code"] for field in described.json()["data"]["fields"]] == ["asset_no", "supplier", "notes"]


@pytest.mark.asyncio
async def test_relation_create_rejects_duplicates_and_unknown_objects():
    async with semantic_client(*MODEL_TABLES) as (client, sessions):
        async with sessions.begin() as db:
            db.add_all([
                OntologyObject(tenant_id=1, code="Valve", name="阀门", status="published"),
                OntologyObject(tenant_id=1, code="Material", name="材料", status="published"),
                OntologyObject(tenant_id=1, code="Legacy", name="旧对象", status="deprecated"),
            ])
        body = {"name": "阀体材料", "source_object_code": "Valve", "target_object_code": "Material"}
        first = await client.post(RELATIONS_URL, json=body)
        assert first.status_code == 200, first.text
        assert first.json()["data"]["code"] == "Valve_RELATED_TO_Material"

        second = await client.post(RELATIONS_URL, json={**body, "name": "阀盖材料"})
        assert second.status_code == 409, second.text
        coded = await client.post(RELATIONS_URL, json={**body, "name": "阀盖材料", "code": "valve_cover_material"})
        assert coded.status_code == 200, coded.text

        for target in ("Missing", "Legacy"):
            dangling = await client.post(RELATIONS_URL, json={**body, "target_object_code": target})
            assert dangling.status_code == 422, dangling.text

        listed = await client.get(RELATIONS_URL)
    assert {item["code"]: item["label"] for item in listed.json()["data"]} == {
        "Valve_RELATED_TO_Material": "阀体材料", "valve_cover_material": "阀盖材料",
    }


@pytest.mark.asyncio
async def test_relation_edit_keeps_code_and_delete_removes_it():
    async with semantic_client(*MODEL_TABLES, OntologyPublishLog, AuditLog) as (client, sessions):
        async with sessions.begin() as db:
            material, grade = OntologyField(tenant_id=1, code="material", name="材料"), OntologyField(tenant_id=1, code="grade", name="牌号")
            db.add_all([
                OntologyObject(tenant_id=1, code="Valve", name="阀门", status="published", fields=[material]),
                OntologyObject(tenant_id=1, code="Material", name="材料", status="published", fields=[grade]),
                OntologyObject(tenant_id=1, code="Supplier", name="供应商", status="published"),
            ])
            db.add(OntologyRelation(
                id=5, tenant_id=1, code="valve_material", name="阀体材料", relation_type="USES",
                source_object_code="Valve", target_object_code="Material", status="published",
                rules=[match_rule(material, grade)],
            ))
        url = f"{RELATIONS_URL}/5"
        body = {"name": "阀体选材", "relation_type": "MADE_OF", "source_object_code": "Valve", "target_object_code": "Material"}

        renamed = await client.put(url, json=body)
        assert renamed.status_code == 200, renamed.text
        data = renamed.json()["data"]
        assert (data["code"], data["label"], data["type"], data["record_linked"]) == ("valve_material", "阀体选材", "MADE_OF", True)

        moved = await client.put(url, json={**body, "target_object_code": "Supplier"})
        assert moved.status_code == 200, moved.text
        assert moved.json()["data"]["record_linked"] is False

        dangling = await client.put(url, json={**body, "target_object_code": "Missing"})
        assert dangling.status_code == 422, dangling.text

        deleted = await client.delete(url)
        assert deleted.status_code == 200, deleted.text
        assert (await client.get(RELATIONS_URL)).json()["data"] == []
        assert (await client.delete(url)).status_code == 404


@pytest.mark.asyncio
async def test_publish_promotes_drafts_into_snapshot():
    async with semantic_client(*MODEL_TABLES, OntologyCandidate, OntologyVersion, OntologyPublishLog, AuditLog) as (client, sessions):
        async with sessions.begin() as db:
            db.add_all([
                OntologyObject(
                    tenant_id=1, code="Valve", name="阀门", status="draft",
                    fields=[OntologyField(tenant_id=1, code="model", name="型号", status="draft")],
                ),
                OntologyObject(tenant_id=1, code="Material", name="材料", status="published"),
                OntologyObject(tenant_id=1, code="Legacy", name="旧对象", status="deprecated"),
                OntologyRelation(
                    tenant_id=1, code="valve_material", name="阀体材料", relation_type="USES",
                    source_object_code="Valve", target_object_code="Material", status="draft",
                ),
                OntologyRelation(
                    tenant_id=1, code="legacy_material", name="旧关系", relation_type="USES",
                    source_object_code="Legacy", target_object_code="Material", status="draft",
                ),
            ])
        response = await client.post("/api/v1/semantic-assets/ontology/publish", json={"title": "v1"})
        assert response.status_code == 200, response.text
        data = response.json()["data"]

    assert data["promoted"] == {"objects": 1, "fields": 1, "relations": 1}
    assert {item["code"]: item["status"] for item in data["snapshot"]["objects"]} == {"Material": "published", "Valve": "published"}
    assert {item["code"]: item["status"] for item in data["snapshot"]["relations"]} == {
        "legacy_material": "draft", "valve_material": "published",
    }


@pytest.mark.asyncio
async def test_impact_analysis_follows_configured_references():
    async with semantic_client(*MODEL_TABLES, Form, KnowledgeObjectLink) as (client, sessions):
        async with sessions.begin() as db:
            model, material, notes = (OntologyField(tenant_id=1, code=code, name=code) for code in ("model", "material", "notes"))
            grade = OntologyField(tenant_id=1, code="grade", name="牌号")
            db.add_all([
                Form(id=3, tenant_id=1, name="阀门台账", code="valve_ledger"),
                Form(id=4, tenant_id=1, name="同名表单", code="Valve"),
                OntologyObject(
                    tenant_id=1, code="Valve", name="阀门", status="published",
                    sources=[record_source(3, "no", [(model, "model_no")])], fields=[model, material, notes],
                ),
                OntologyObject(tenant_id=1, code="Material", name="材料", status="published", fields=[grade]),
                OntologyRelation(
                    tenant_id=1, code="valve_material", name="阀体材料", relation_type="USES",
                    source_object_code="Valve", target_object_code="Material", status="published",
                    rules=[match_rule(material, grade)],
                ),
            ])

        async def impact(**params):
            response = await client.get("/api/v1/semantic-assets/ontology/impact", params={"object_code": "Valve", **params})
            assert response.status_code == 200, response.text
            return response.json()["data"]

        whole = await impact()
        model = (await impact(field_code="model"))["items"]
        material = (await impact(field_code="material"))["items"]
        notes = await impact(field_code="notes")

    assert whole["blocking"] is True
    assert [item["code"] for item in whole["items"]["forms"]] == ["valve_ledger"]
    assert [item["code"] for item in whole["items"]["relations"]] == ["valve_material"]
    assert [item["code"] for item in model["forms"]] == ["valve_ledger"] and model["relations"] == []
    assert material["forms"] == [] and [item["code"] for item in material["relations"]] == ["valve_material"]
    assert notes["blocking"] is False
