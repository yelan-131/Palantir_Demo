import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.relational import Base, OntologyObject, Tenant, User
from app.services.ontology_record_service import get_instance
from scripts.import_relationship_demo import import_fixture, validate_fixture, verify


@pytest.mark.asyncio
async def test_product_lifecycle_follows_matched_records_from_opportunity_to_closure():
    fixture_path = Path(__file__).resolve().parents[2] / "data" / "seed" / "product_lifecycle_demo.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    validate_fixture(fixture)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    actor = {"tenant_id": 1, "uid": 1, "is_admin": True}
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            db.add(Tenant(id=1, name="Lifecycle test", slug="default"))
            db.add(User(id=1, tenant_id=1, username="lifecycle-test", hashed_password="test", is_admin=True))
            await db.flush()
            await import_fixture(db, actor, fixture)
            report = await verify(db, actor, fixture)
            assert report["object_types"] == len(fixture["objects"])
            assert report["relation_types"] == len(fixture["relations"])

            types = {obj.code: obj.id for obj in (await db.scalars(select(OntologyObject))).all()}
            path = fixture["main_path"]
            assert path[0] == "plm_lifecycle_opportunity"
            assert path[-1] == "plm_lifecycle_closure"
            key = "PLM-OPP-01"
            for source, target in zip(path, path[1:]):
                detail = await get_instance(db, actor, types[source], key)
                link = next((relation for relation in detail["relations"]
                             if relation["direction"] == "outgoing" and relation["related_object_id"] == types[target]), None)
                assert link and link["state"] == "matched" and link["total"] == 1, (source, target, key)
                key = link["records"][0]["key"]

            assert key == "PLM-CLOSE-01"
            closure = await get_instance(db, actor, types[path[-1]], key)
            assert all(relation["direction"] == "incoming" for relation in closure["relations"])
    finally:
        await engine.dispose()
