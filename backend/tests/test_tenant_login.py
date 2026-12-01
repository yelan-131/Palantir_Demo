from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from tests.test_saas_hardening import _admin_token, _headers


def _create_tenant(client, headers, name, email):
    slug = f"{name.lower().replace(' ', '-')}-{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/v1/platform/tenants",
        headers=headers,
        json={"name": name, "slug": slug, "admin_email": email},
    )
    assert response.status_code < 400, response.text
    tenant = response.json()["data"]
    return tenant, tenant["adminInvite"]["inviteUrl"].split("token=", 1)[1]


def test_unbound_tenant_login_mfa_and_password_reset():
    from app.main import app
    from app.services.iam import _hotp

    email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
    with TestClient(app) as client:
        platform = _headers(_admin_token())
        tenant_a, token_a = _create_tenant(client, platform, "Factory A", email)
        tenant_b, token_b = _create_tenant(client, platform, "Factory B", email)

        for tenant, token, password in (
            (tenant_a, token_a, "FactoryAPass123!"),
            (tenant_b, token_b, "FactoryBPass123!"),
        ):
            preview = client.post("/api/v1/auth/invite/preview", json={"token": token})
            assert preview.status_code == 200, preview.text
            data = preview.json()["data"]
            assert data["email"] == email
            assert data["tenantName"] == tenant["name"]
            assert data["tenantSlug"] == tenant["slug"]
            assert datetime.fromisoformat(data["expiresAt"]) > datetime.now(timezone.utc)
            accepted = client.post("/api/v1/auth/invite/accept", json={"token": token, "password": password})
            assert accepted.status_code == 200, accepted.text
            assert accepted.json()["user"]["tenant_slug"] == tenant["slug"]
            assert client.post("/api/v1/auth/invite/preview", json={"token": token}).status_code == 400

        credentials = {"username": email, "password": "FactoryAPass123!"}
        assert client.post("/api/v1/auth/login", json=credentials).status_code == 404
        assert client.post(
            "/api/v1/auth/login", json={**credentials, "tenant_slug": tenant_b["slug"]},
        ).status_code == 401

        credentials["tenant_slug"] = tenant_a["slug"]
        login = client.post("/api/v1/auth/login", json=credentials)
        assert login.json()["user"]["tenant_id"] == tenant_a["id"]
        auth_headers = _headers(login.json()["token"])
        assert client.get("/api/v1/auth/me", headers=auth_headers).json()["tenant_slug"] == tenant_a["slug"]

        policies = client.get("/api/v1/admin/iam/settings", headers=auth_headers)
        assert policies.status_code == 200, policies.text
        assert "client_secret" not in policies.json()["data"]["oidc"]
        denied = client.put("/api/v1/admin/iam/settings", headers=auth_headers, json={"oidc": {"enabled": False}})
        assert denied.status_code == 403

        setup = client.post("/api/v1/auth/mfa/setup", headers=auth_headers)
        assert setup.status_code == 200, setup.text
        secret = setup.json()["secret"]
        code = _hotp(secret, int(time.time() // 30))
        assert client.post("/api/v1/auth/mfa/enable", headers=auth_headers, json={"code": code}).status_code == 200
        assert client.post("/api/v1/auth/login", json=credentials).json()["requires_mfa"] is True
        confirmed = client.post("/api/v1/auth/login", json={**credentials, "mfa_code": code})
        assert confirmed.json()["user"]["tenant_id"] == tenant_a["id"]

        reset = client.post(
            "/api/v1/auth/password-reset/request", json={"email": email, "tenant_slug": tenant_a["slug"]},
        )
        assert reset.status_code == 200, reset.text
        reset_token = reset.json()["data"]["resetUrl"].split("token=", 1)[1]
        confirm_request = {"token": reset_token, "new_password": "NewFactoryPass123!"}
        reset_result = client.post("/api/v1/auth/password-reset/confirm", json=confirm_request)
        assert reset_result.json()["data"]["tenantSlug"] == tenant_a["slug"]
        assert client.post("/api/v1/auth/password-reset/confirm", json=confirm_request).status_code == 400

        credentials["password"] = confirm_request["new_password"]
        code = _hotp(secret, int(time.time() // 30))
        login_after_reset = client.post("/api/v1/auth/login", json={**credentials, "mfa_code": code})
        assert login_after_reset.json()["user"]["tenant_id"] == tenant_a["id"]
        assert client.post("/api/v1/auth/login", json={
            "username": email, "password": "FactoryBPass123!", "tenant_slug": tenant_b["slug"],
        }).json()["user"]["tenant_id"] == tenant_b["id"]


def test_invitation_claim_is_single_use_and_rolls_back_on_validation_failure():
    from app.main import app

    with TestClient(app) as client:
        email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
        _, token = _create_tenant(client, _headers(_admin_token()), "Factory", email)
        endpoint = "/api/v1/auth/invite/accept"
        invalid = client.post(endpoint, json={"token": token, "password": ""})
        assert invalid.status_code == 422

        def accept(password):
            return client.post(endpoint, json={"token": token, "password": password}).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = executor.map(accept, ["FactoryPass123!", "OtherFactoryPass123!"])
            assert sorted(results) == [200, 400]
