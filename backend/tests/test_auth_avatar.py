"""The self-service avatar belongs to the authenticated account."""

import base64
from io import BytesIO

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import auth
from app.core import db as core_db
from app.core.security import create_access_token, hash_password
from app.models.relational import Base, Tenant, User

PASSWORD = "TestAvatarPassword41!"
AVATAR_PATH = "/auth/me/avatar"


def _bearer(user_id: int, tenant_id: int = 1) -> dict[str, str]:
    token = create_access_token("avatar-test", extra={"uid": user_id, "tenant_id": tenant_id})
    return {"Authorization": f"Bearer {token}"}


def _image_url(image: Image.Image, image_format: str = "PNG") -> str:
    content = BytesIO()
    image.save(content, format=image_format)
    return _data_url(image_format.lower(), content.getvalue())


def _data_url(format_name: str, content: bytes) -> str:
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:image/{format_name};base64,{encoded}"


@pytest_asyncio.fixture
async def avatar_client(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'avatar.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(core_db, "AsyncSessionLocal", factory)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with factory.begin() as db:
            db.add_all([Tenant(id=1, name="Avatar", slug="avatar"), Tenant(id=2, name="Another", slug="another")])
            db.add_all([
                User(id=1, tenant_id=1, username="avatar-test", hashed_password=hash_password(PASSWORD)),
                User(id=2, tenant_id=2, username="avatar-test", hashed_password="unused"),
                User(id=3, tenant_id=1, username="pending-test", hashed_password="unused", force_password_change=True),
            ])

        app = FastAPI()
        app.include_router(auth.router, prefix="/auth")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_own_avatar_persists_in_profile_and_login_and_can_be_removed(avatar_client):
    client = avatar_client
    owner = _bearer(1)
    for image_format in ("JPEG", "WEBP", "PNG"):
        avatar = _image_url(Image.effect_noise((64, 64), 75).convert("RGB"), image_format)
        assert len(avatar) > 1000
        response = await client.put(AVATAR_PATH, json={"avatar_url": avatar}, headers=owner)
        assert response.status_code == 200, response.text
        assert response.json() == {"avatar_url": avatar}

        profile = await client.get("/auth/me", headers=owner)
        assert profile.status_code == 200, profile.text
        assert profile.json()["avatar_url"] == avatar

    other_tenant_profile = await client.get("/auth/me", headers=_bearer(2, tenant_id=2))
    assert other_tenant_profile.json()["avatar_url"] is None
    login = await client.post("/auth/login", json={
        "username": "avatar-test", "tenant_slug": "avatar", "password": PASSWORD,
    })
    assert login.status_code == 200, login.text
    assert login.json()["user"]["avatar_url"] == avatar

    removed = await client.put(AVATAR_PATH, json={"avatar_url": None}, headers=owner)
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"avatar_url": None}
    assert (await client.get("/auth/me", headers=owner)).json()["avatar_url"] is None


@pytest.mark.asyncio
async def test_avatar_input_rejects_remote_unsupported_malformed_and_oversized_images(avatar_client):
    owner = _bearer(1)
    png = _image_url(Image.new("RGB", (32, 32)))
    for invalid, status in [
        ("https://example.test/avatar.png", 422),
        (_data_url("svg+xml", b"<svg/>"), 422),
        ("data:image/png;base64,@@@", 422),
        (png.replace("image/png", "image/jpeg"), 422),
        (_image_url(Image.new("RGB", (1025, 32))), 422),
        (_data_url("png", b"x" * (256 * 1024 + 1)), 413),
    ]:
        response = await avatar_client.put(AVATAR_PATH, json={"avatar_url": invalid}, headers=owner)
        assert response.status_code == status, response.text

    assert (await avatar_client.get("/auth/me", headers=owner)).json()["avatar_url"] is None


@pytest.mark.asyncio
async def test_avatar_requires_current_tenant_account_without_password_change_pending(avatar_client):
    request = {"avatar_url": None}
    assert (await avatar_client.put(AVATAR_PATH, json=request)).status_code == 401
    assert (await avatar_client.put(AVATAR_PATH, json=request, headers=_bearer(2))).status_code == 401
    missing_avatar = await avatar_client.put(AVATAR_PATH, json={}, headers=_bearer(1))
    assert missing_avatar.status_code == 422
    targeting = await avatar_client.put(AVATAR_PATH, json={**request, "id": 2}, headers=_bearer(1))
    assert targeting.status_code == 422

    pending = await avatar_client.put(AVATAR_PATH, json=request, headers=_bearer(3))
    assert pending.status_code == 403
    assert pending.headers["X-Error-Code"] == "AUTH_PASSWORD_CHANGE_REQUIRED"
