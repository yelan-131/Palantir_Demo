from __future__ import annotations

import asyncio
import time
import uuid

import pytest
from fastapi.testclient import TestClient


@pytest.mark.asyncio
async def test_get_current_user_accepts_bearer_token(tmp_path, monkeypatch):
    from app.api import deps
    from app.core.security import create_access_token
    from contextlib import asynccontextmanager
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.models.relational import Base, Tenant, User
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "auth.db"}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add(Tenant(id=1, name='Auth', slug='auth'))
        db.add(User(id=321, tenant_id=1, username='auth-hardening-user', hashed_password='test', is_active=True))
        await db.commit()
    @asynccontextmanager
    async def session():
        async with factory() as db:
            yield db
    monkeypatch.setattr(deps, 'db_session', session)

    token = create_access_token(
        "auth-hardening-user",
        extra={"uid": 321, "tenant_id": 1, "is_admin": False},
    )

    try:
        payload = await deps.get_current_user(authorization=f"Bearer {token}", access_token=None)
    finally:
        await engine.dispose()

    assert payload["sub"] == "auth-hardening-user"
    assert payload["tenant_id"] == 1


def test_query_string_token_is_not_accepted_for_current_user():
    from app.core.security import create_access_token
    from app.main import app

    token = create_access_token(
        "auth-hardening-user",
        extra={"uid": 321, "tenant_id": 1, "is_admin": False},
    )

    with TestClient(app) as client:
        response = client.get(f"/api/v1/auth/me?token={token}")

    assert response.status_code == 401
    assert response.json()["detail"] == "Missing bearer token"


def test_force_password_change_restricts_existing_and_new_sessions_until_changed():
    from app.core.db import db_session
    from app.core.security import hash_password
    from app.main import app
    from app.models.relational import Tenant, User
    from app.services.iam import _hotp, generate_totp_secret

    tenant_slug = f"force-password-{uuid.uuid4().hex[:8]}"
    username = "password-change-admin"
    password = "InitialPassword234!"
    temporary_password = "TemporaryPassword345!"
    new_password = "ReplacementPassword456!"
    mfa_secret = generate_totp_secret()

    async def seed_account() -> int:
        async with db_session() as db:
            tenant = Tenant(name="Password change", slug=tenant_slug)
            db.add(tenant)
            await db.flush()
            account = User(
                tenant_id=tenant.id,
                username=username,
                hashed_password=hash_password(password),
                is_admin=True,
                is_active=True,
                mfa_enabled=True,
                mfa_secret=mfa_secret,
            )
            db.add(account)
            await db.commit()
            return account.id

    with TestClient(app) as client:
        user_id = asyncio.run(seed_account())
        credentials = {"username": username, "tenant_slug": tenant_slug}
        login = client.post("/api/v1/auth/login", json={
            **credentials, "password": password, "mfa_code": _hotp(mfa_secret, int(time.time() // 30)),
        })
        assert login.status_code == 200, login.text
        existing_session = {"Authorization": f"Bearer {login.json()['token']}"}
        business_path = "/api/v1/admin/iam/settings"
        assert client.get(business_path, headers=existing_session).status_code == 200

        reset = client.put(f"/api/v1/admin/users/{user_id}/security", json={"password": temporary_password})
        assert reset.status_code == 200, reset.text
        blocked = client.get(business_path, headers=existing_session)
        assert blocked.status_code == 403
        assert blocked.headers["X-Error-Code"] == "AUTH_PASSWORD_CHANGE_REQUIRED"
        assert client.post("/api/v1/auth/logout", headers=existing_session).status_code == 200
        assert client.get("/api/v1/auth/me", headers=existing_session).status_code == 401

        challenge = client.post("/api/v1/auth/login", json={**credentials, "password": temporary_password})
        assert challenge.json()["requires_mfa"] is True
        assert "token" not in challenge.json()
        login = client.post("/api/v1/auth/login", json={
            **credentials, "password": temporary_password, "mfa_code": _hotp(mfa_secret, int(time.time() // 30)),
        })
        assert login.status_code == 200, login.text
        assert login.json()["requires_password_change"] is True
        assert client.get("/api/v1/auth/me").json()["force_password_change"] is True
        assert client.get(business_path).headers["X-Error-Code"] == "AUTH_PASSWORD_CHANGE_REQUIRED"

        change_path = "/api/v1/auth/change-password"
        invalid = client.post(change_path, json={"old_password": password, "new_password": new_password})
        assert invalid.status_code == 401
        assert invalid.headers["X-Error-Code"] == "AUTH_CURRENT_PASSWORD_INCORRECT"
        reused = client.post(change_path, json={"old_password": temporary_password, "new_password": temporary_password})
        assert reused.status_code == 422
        assert client.get(business_path).status_code == 403

        changed = client.post(change_path, json={"old_password": temporary_password, "new_password": new_password})
        assert changed.status_code == 200, changed.text
        assert client.get("/api/v1/auth/me").json()["force_password_change"] is False
        assert client.get(business_path).status_code == 200


def test_oidc_login_url_requires_tenant_identity():
    from app.main import app

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/oidc/login-url",
            json={"redirect_uri": "http://localhost/login"},
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "Tenant identity required for OIDC login"


def test_username_login_requires_disambiguation_for_shared_username():
    from app.core.db import db_session
    from app.core.security import hash_password
    from app.main import app
    from app.models.relational import Tenant, TenantDomain, User

    suffix = uuid.uuid4().hex[:8]
    username = f"shared_{suffix}"
    password = "SharedTenant123!"

    async def seed_users() -> tuple[int, int]:
        async with db_session() as session:
            tenant_a = Tenant(name=f"Shared A {suffix}", slug=f"shared-a-{suffix}", status="active", config={}, limits={})
            tenant_b = Tenant(name=f"Shared B {suffix}", slug=f"shared-b-{suffix}", status="active", config={}, limits={})
            session.add_all([tenant_a, tenant_b])
            await session.flush()
            tenant_a_id = tenant_a.id
            tenant_b_id = tenant_b.id
            session.add_all(
                [
                    TenantDomain(tenant_id=tenant_a_id, domain=f"shared-a-{suffix}.example.com"),
                    TenantDomain(tenant_id=tenant_b_id, domain=f"shared-b-{suffix}.example.com"),
                    User(
                        tenant_id=tenant_a_id,
                        username=username,
                        email=f"{username}@shared-a-{suffix}.example.com",
                        display_name="Shared A",
                        hashed_password=hash_password(password),
                        is_active=True,
                    ),
                    User(
                        tenant_id=tenant_b_id,
                        username=username,
                        email=f"{username}@shared-b-{suffix}.example.com",
                        display_name="Shared B",
                        hashed_password=hash_password(password),
                        is_active=True,
                    ),
                ]
            )
            await session.commit()
            return tenant_a_id, tenant_b_id

    with TestClient(app) as client:
        _tenant_a_id, tenant_b_id = asyncio.run(seed_users())
        ambiguous = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        disambiguated = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password, "tenant_id": tenant_b_id},
        )

    assert ambiguous.status_code == 400
    assert ambiguous.json()["detail"] == "Username login is ambiguous; use email address or specify the tenant"
    assert disambiguated.status_code == 200
    assert disambiguated.json()["user"]["tenant_id"] == tenant_b_id
