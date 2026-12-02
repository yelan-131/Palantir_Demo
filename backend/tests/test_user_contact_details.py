import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import admin
from app.api.deps import get_current_user
from app.core import db as core_db
from app.database import _ensure_sqlite_identity_access_columns
from tests.test_record_service import environment


@pytest.mark.asyncio
async def test_admin_user_phone_can_be_created_updated_and_cleared(environment, monkeypatch):
    _, factory, _, actor, _ = environment
    monkeypatch.setattr(core_db, "AsyncSessionLocal", factory)
    actor["is_admin"] = True
    app = FastAPI()
    app.include_router(admin.router, prefix="/admin")
    app.dependency_overrides[get_current_user] = lambda: actor

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/admin/users", json={
            "username": "contact-test", "password": "PhoneTestPassword42!", "phone": "  +1 202 555 0100  ",
        })
        assert response.status_code == 200, response.text
        user_id = response.json()["id"]
        user_url = f"/admin/users/{user_id}"

        async def listed_phone():
            listed = await client.get("/admin/users")
            assert listed.status_code == 200, listed.text
            return next(user["phone"] for user in listed.json()["data"] if user["id"] == user_id)

        assert await listed_phone() == "+1 202 555 0100"
        assert (await client.put(user_url, json={"role_ids": [1]})).status_code == 200
        assert await listed_phone() == "+1 202 555 0100"
        assert (await client.put(user_url, json={"phone": "9" * 41})).status_code == 422
        assert await listed_phone() == "+1 202 555 0100"

        for empty_phone in (None, "  "):
            assert (await client.put(user_url, json={"phone": "  020 555 0100 "})).status_code == 200
            assert await listed_phone() == "020 555 0100"
            assert (await client.put(user_url, json={"phone": empty_phone})).status_code == 200
            assert await listed_phone() is None


@pytest.mark.asyncio
async def test_existing_sqlite_users_gain_optional_phone():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
            await connection.execute(text("INSERT INTO users (id) VALUES (1)"))
            await _ensure_sqlite_identity_access_columns(connection)
            await _ensure_sqlite_identity_access_columns(connection)
            columns = await connection.execute(text("PRAGMA table_info(users)"))
            assert {row[1]: row[2] for row in columns}["phone"] == "VARCHAR(40)"
            phone = await connection.execute(text("SELECT phone FROM users WHERE id = 1"))
            assert phone.scalar_one() is None
    finally:
        await engine.dispose()
