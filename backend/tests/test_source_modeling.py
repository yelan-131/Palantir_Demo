import json
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.models.relational import (
    AuditLog, DataSource, DataSourceMetadata, OntologyCandidate, OntologyField, OntologyMapping,
    OntologyObject, OntologyPublishLog, OntologyRelation, OntologyVersion,
)
from app.services import source_modeling_service
from tests.test_semantic_assets import semantic_client

ROOT = "/api/v1/semantic-assets"
MODELING = f"{ROOT}/source-modeling"
MODELS = (AuditLog, DataSource, DataSourceMetadata, OntologyObject, OntologyCandidate, OntologyPublishLog, OntologyVersion)

REQUEST = {"source_id": 1, "entity_name": "jobs"}


async def add_metadata(sessions, *, config=None, fields=None, samples=None):
    async with sessions.begin() as db:
        db.add(DataSource(id=1, tenant_id=1, name="Operations", source_type="postgresql", connection_config=json.dumps(config or {})))
        db.add(DataSourceMetadata(
            tenant_id=1, source_id=1, source_type="database", entity_name="jobs", entity_label="工单",
            status="scanned", row_count=42,
            fields=fields if fields is not None else [
                {"name": "job_no", "label": "工单编号", "type": "varchar", "primary_key": True, "nullable": False},
                {"name": "quantity", "label": "数量", "type": "integer", "nullable": True},
                {"name": "parts", "label": "部件", "type": "jsonb"},
            ],
            sample_rows=samples if samples is not None else [
                {"job_no": "J-1", "quantity": 10, "parts": {"code": "P-1"}, "unscanned": "secret"},
                {"job_no": "J-2", "quantity": 10, "parts": {"code": "P-1"}},
                {"job_no": "J-3"},
            ],
        ))


@pytest.mark.asyncio
async def test_source_modeling_profile_suggestion_validation_and_publish():
    async with semantic_client(*MODELS) as (client, sessions):
        await add_metadata(sessions)

        profile = (await client.get(f"{MODELING}/profile", params=REQUEST)).json()["data"]
        assert (profile["row_count"], profile["sample_count"]) == (42, 3)
        quantity = next(field for field in profile["fields"] if field["name"] == "quantity")
        assert (quantity["non_null"], quantity["distinct"], quantity["sample_values"]) == (2, 1, [10])
        assert "unscanned" not in profile["sample_rows"][0]

        suggestion = (await client.post(f"{MODELING}/suggest", json=REQUEST)).json()["data"]
        assert suggestion["method"] == "metadata"
        draft = suggestion["draft"]
        assert draft["identity_field"] == "job_no"
        draft["fields"][1].update(code="quantity_received", unit="件", comparable=True)
        request = {**REQUEST, "draft": draft}
        validation = (await client.post(f"{MODELING}/validate", json=request)).json()["data"]
        assert validation["valid"]
        assert validation["preview_rows"][0]["quantity_received"] == 10
        assert validation["preview_rows"][2]["quantity_received"] is None

        async with sessions() as db:
            for model in (OntologyCandidate, OntologyObject, OntologyMapping):
                assert await db.scalar(select(func.count()).select_from(model)) == 0

        submitted = (await client.post(f"{MODELING}/submit", json=request)).json()["data"]
        assert submitted["status"] == "pending_review"
        assert (await client.post(f"{MODELING}/submit", json=request)).json()["data"] == submitted
        candidate_id = submitted["id"]
        async with sessions() as db:
            candidate = await db.get(OntologyCandidate, candidate_id)
            assert candidate.candidate_type == "source_model"
            assert "preview_rows" not in candidate.payload["validation"]
            assert "J-1" not in json.dumps(candidate.payload)

        approval = await client.post(f"{ROOT}/ontology-candidates/{candidate_id}/approve")
        assert approval.status_code == 200, approval.text
        assert (await client.get(f"{ROOT}/ontology-objects")).json()["data"] == []

        published = await client.post(f"{ROOT}/ontology/publish")
        assert published.status_code == 200, published.text
        async with sessions() as db:
            obj = await db.scalar(select(OntologyObject))
            assert obj.status == "published"
            assert obj.metadata_json["source_modeling_identities"]["1:jobs"]["object_field"] == "job_no"
            assert obj.metadata_json["similarity_features"] == [{"code": "quantity_received", "kind": "number", "tolerance": 1.0}]
            quantity = await db.scalar(select(OntologyField).where(OntologyField.code == "quantity_received"))
            assert quantity.metadata_json == {"unit": "件", "comparable": True}
            assert await db.scalar(select(func.count()).select_from(OntologyMapping)) == 3
            assert (await db.get(OntologyCandidate, candidate_id)).status == "published"


@pytest.mark.asyncio
async def test_source_modeling_enforces_tenant_and_permissions():
    user = {"uid": 1, "tenant_id": 1, "is_admin": True}
    async with semantic_client(*MODELS, user=user) as (client, sessions):
        await add_metadata(sessions, config={"allow_ontology": "false"})
        assert (await client.get(f"{MODELING}/profile", params=REQUEST)).status_code == 403
        assert (await client.post(f"{MODELING}/suggest", json=REQUEST)).status_code == 403

        user["tenant_id"] = 2
        assert (await client.get(f"{MODELING}/profile", params=REQUEST)).status_code == 404
        user.update(tenant_id=1, is_admin=False)
        assert (await client.get(f"{MODELING}/profile", params=REQUEST)).status_code == 403


@pytest.mark.asyncio
async def test_source_modeling_restricted_samples_and_ai_access(monkeypatch):
    async with semantic_client(*MODELS) as (client, sessions):
        await add_metadata(sessions, config={"sensitivity": "restricted", "allow_ai": False})
        profile = (await client.get(f"{MODELING}/profile", params=REQUEST)).json()["data"]
        assert (profile["sample_count"], profile["sample_rows"], profile["allow_ai"]) == (0, [], False)
        assert all(field["sample_values"] == [] and field["non_null"] is None for field in profile["fields"])

        async def unexpected_ai(*args):
            pytest.fail("AI was called for a data source with AI disabled")

        monkeypatch.setattr(source_modeling_service, "_ai_draft", unexpected_ai)
        assert (await client.post(f"{MODELING}/suggest", json={**REQUEST, "use_ai": True})).status_code == 403
        draft = (await client.post(f"{MODELING}/suggest", json=REQUEST)).json()["data"]["draft"]
        validation = (await client.post(f"{MODELING}/validate", json={**REQUEST, "draft": draft})).json()["data"]
        assert validation["valid"] and validation["preview_rows"] == []


@pytest.mark.asyncio
async def test_source_modeling_empty_metadata_and_identity_errors():
    async with semantic_client(*MODELS) as (client, sessions):
        await add_metadata(sessions, fields=[], samples=[])
        assert (await client.get(f"{MODELING}/profile", params=REQUEST)).json()["data"]["fields"] == []
        assert (await client.post(f"{MODELING}/suggest", json=REQUEST)).status_code == 422
    async with semantic_client(*MODELS) as (client, sessions):
        await add_metadata(sessions, samples=[{"job_no": "J-1"}, {"job_no": "J-1"}])
        draft = (await client.post(f"{MODELING}/suggest", json=REQUEST)).json()["data"]["draft"]
        request = {**REQUEST, "draft": draft}
        response = (await client.post(f"{MODELING}/validate", json=request)).json()["data"]
        assert not response["valid"]
        assert any("重复值" in error for error in response["errors"])
        assert (await client.post(f"{MODELING}/submit", json=request)).status_code == 422


@pytest.mark.asyncio
async def test_source_modeling_reuses_target_and_blocks_publication_on_source_drift():
    async with semantic_client(*MODELS) as (client, sessions):
        await add_metadata(sessions)
        async with sessions.begin() as db:
            db.add(OntologyObject(tenant_id=1, code="existing_jobs", name="已有工单", status="published", fields=[
                OntologyField(tenant_id=1, code="code", name="编号", field_type="text", status="published"),
            ]))

        draft = (await client.post(f"{MODELING}/suggest", json=REQUEST)).json()["data"]["draft"]
        draft.update(mode="reuse", object_code="existing_jobs", object_name="已有工单")
        draft["fields"][0].update(code="code", name="编号")
        request = {**REQUEST, "draft": draft}
        submitted = (await client.post(f"{MODELING}/submit", json=request)).json()["data"]
        candidate_id = submitted["id"]
        assert (await client.post(f"{ROOT}/ontology-candidates/{candidate_id}/approve")).status_code == 200

        async with sessions.begin() as db:
            metadata = await db.scalar(select(DataSourceMetadata))
            metadata.fields = [
                {**field, "nullable": True} if field["name"] == "job_no" else field for field in metadata.fields
            ]
        response = await client.post(f"{ROOT}/ontology/publish")
        assert response.status_code == 409, response.text
        async with sessions() as db:
            assert await db.scalar(select(func.count()).select_from(OntologyMapping)) == 0
            assert (await db.get(OntologyCandidate, candidate_id)).status == "pending_publish"

        assert (await client.post(f"{ROOT}/ontology-candidates/{candidate_id}/reject")).status_code == 200
        assert (await client.post(f"{MODELING}/submit", json=request)).json()["data"] == submitted
        assert (await client.post(f"{ROOT}/ontology-candidates/{candidate_id}/approve")).status_code == 200
        assert (await client.post(f"{ROOT}/ontology/publish")).status_code == 200
        async with sessions() as db:
            existing = await db.scalar(select(OntologyField).where(OntologyField.code == "code"))
            assert (existing.field_type, existing.name) == ("text", "编号")
            assert await db.scalar(select(func.count()).select_from(OntologyObject)) == 1


@pytest.mark.asyncio
async def test_source_modeling_suggests_and_publishes_relations_from_approved_target_mapping():
    async with semantic_client(*MODELS) as (client, sessions):
        await add_metadata(sessions)
        async with sessions.begin() as db:
            jobs = await db.scalar(select(DataSourceMetadata))
            jobs.fields = [*jobs.fields, {"name": "line_code", "label": "产线编码", "type": "varchar"}]
            jobs.relationships = [{
                "source_entity": "jobs", "source_field": "line_code",
                "target_entity": "lines", "target_field": "code", "relation_type": "REFERENCES",
            }]
            jobs.sample_rows = [{**row, "line_code": code} for row, code in zip(jobs.sample_rows, ("L-1", "L-2", None))]
            db.add(DataSourceMetadata(tenant_id=1, source_id=1, entity_name="lines", fields=[
                {"name": "code", "type": "varchar", "primary_key": True},
            ], sample_rows=[{"code": "L-1"}], status="scanned"))
            db.add(OntologyObject(tenant_id=1, code="line", name="产线", status="published", fields=[
                OntologyField(tenant_id=1, code="line_key", name="产线编码", field_type="string", status="published"),
            ]))
            db.add(OntologyMapping(
                tenant_id=1, source_system="1", source_entity="lines", source_field="code",
                target_object_code="line", target_field_code="line_key", status="approved",
            ))
        draft = (await client.post(f"{MODELING}/suggest", json=REQUEST)).json()["data"]["draft"]
        assert len(draft["relations"]) == 1
        relation = draft["relations"][0]
        assert (relation["source_field"], relation["target_object_code"], relation["target_field"]) == ("line_code", "line", "line_key")
        request = {**REQUEST, "draft": draft}
        validated = (await client.post(f"{MODELING}/validate", json=request)).json()["data"]
        assert validated["valid"]
        assert validated["relation_checks"] == [{"name": relation["name"], "matched": 1, "total": 2}]
        candidate_id = (await client.post(f"{MODELING}/submit", json=request)).json()["data"]["id"]
        assert (await client.post(f"{ROOT}/ontology-candidates/{candidate_id}/approve")).status_code == 200
        assert (await client.post(f"{ROOT}/ontology/publish")).status_code == 200
        async with sessions() as db:
            published = await db.scalar(select(OntologyRelation))
            assert (published.source_object_code, published.target_object_code) == ("jobs", "line")
            assert published.metadata_json["source_modeling_match"] == {
                "source_field": "line_code", "target_field": "line_key", "source_column": "line_code",
                "source_ref": "1:jobs", "mode": "property_match",
            }


@pytest.mark.asyncio
async def test_ai_preview_builds_valid_draft_without_persisting_or_using_restricted_samples(monkeypatch):
    class PreviewProvider:
        @staticmethod
        async def chat(messages, options):
            context = json.loads(messages[1].content)
            assert not context["metadata"]["sample_rows"]
            assert "J-1" not in messages[1].content
            context["draft"]["description"] = "根据结构字段识别工单。"
            return SimpleNamespace(content=json.dumps(context["draft"]))

    monkeypatch.setattr(source_modeling_service, "settings_to_provider_config",
                        lambda settings: SimpleNamespace(api_key="test", chat_model="test"))
    monkeypatch.setattr(source_modeling_service, "get_provider", lambda config: PreviewProvider())
    async with semantic_client(*MODELS) as (client, sessions):
        await add_metadata(sessions, config={"sensitivity": "restricted"})
        response = await client.post(f"{MODELING}/suggest", json={**REQUEST, "use_ai": True})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["method"] == "ai"
        assert response.json()["data"]["draft"]["description"] == "根据结构字段识别工单。"
        async with sessions() as db:
            assert await db.scalar(select(func.count()).select_from(OntologyCandidate)) == 0
