from copy import deepcopy
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_current_user


BASE_URL = "https://catalog.example.invalid/v1"
DISCOVERY_PATH = "/api/v1/ai/settings/models"
DRAFT_KEY = "catalog-test-draft-key"
SAVED_KEY = "catalog-test-stored-key"
PLATFORM_ADMIN = {"uid": 1, "tenant_id": 1, "is_admin": True}


@pytest.fixture
def discovery_api(monkeypatch):
    from app.api import ai_assistant
    from app.services.ai import provider_catalog

    saved_settings = {
        "modelServices": [
            {"id": "saved-model-service", "provider": "openai-compatible", "baseUrl": BASE_URL, "apiKey": SAVED_KEY}
        ]
    }
    persisted_snapshot = deepcopy(saved_settings)
    save = AsyncMock()
    monkeypatch.setattr(ai_assistant, "AI_SYSTEM_SETTINGS", saved_settings)
    monkeypatch.setattr(ai_assistant, "_load_effective_ai_settings", AsyncMock())
    monkeypatch.setattr(ai_assistant, "save_persisted_ai_settings", save)

    app = FastAPI()
    app.include_router(ai_assistant.router, prefix="/api/v1/ai")
    app.dependency_overrides[get_current_user] = lambda: PLATFORM_ADMIN
    upstream_client = httpx.AsyncClient

    def substitute_upstream(handler):
        def make_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return upstream_client(*args, **kwargs)

        monkeypatch.setattr(provider_catalog.httpx, "AsyncClient", make_client)

    with TestClient(app) as client:
        yield app, client, substitute_upstream

    save.assert_not_awaited()
    assert saved_settings == persisted_snapshot


def draft_service(**fields):
    return {
        "id": "saved-model-service",
        "provider": "openai-compatible",
        "baseUrl": BASE_URL,
        "apiKey": DRAFT_KEY,
        **fields,
    }


def test_provider_catalog_uses_draft_connection_without_saving(discovery_api):
    _, client, substitute_upstream = discovery_api

    def upstream(request):
        assert request.method == "GET"
        assert str(request.url) == "https://draft.example.invalid/v1/models"
        assert request.headers["Authorization"] == f"Bearer {DRAFT_KEY}"
        return httpx.Response(200, json={"data": [{"id": "model-a"}, {"id": "model-a"}, {"id": "model-b"}]})

    substitute_upstream(upstream)
    response = client.post(DISCOVERY_PATH, json={"service": draft_service(baseUrl="https://draft.example.invalid/v1/")})
    assert response.status_code == 200
    assert sorted(model["id"] for model in response.json()["data"]["models"]) == ["model-a", "model-b"]
    assert DRAFT_KEY not in response.text and SAVED_KEY not in response.text


def test_provider_catalog_can_reuse_saved_key_for_unchanged_service(discovery_api):
    _, client, substitute_upstream = discovery_api

    def upstream(request):
        assert str(request.url) == f"{BASE_URL}/models"
        assert request.headers["Authorization"] == f"Bearer {SAVED_KEY}"
        return httpx.Response(200, json={"data": [{"id": "available-model"}]})

    substitute_upstream(upstream)
    response = client.post(DISCOVERY_PATH, json={"service": draft_service(apiKey="********")})
    assert response.status_code == 200
    assert response.json()["data"]["models"][0]["id"] == "available-model"
    assert SAVED_KEY not in response.text


def test_provider_catalog_preserves_supported_deepseek_metadata(discovery_api):
    _, client, substitute_upstream = discovery_api

    def upstream(request):
        assert str(request.url) == "https://api.deepseek.com/v1/models"
        assert request.headers["OpenAI-Organization"] == "fixture-org"
        assert request.headers["OpenAI-Project"] == "fixture-project"
        return httpx.Response(200, json={"data": [
            {"id": "deepseek-v4-flash-vision-exp", "name": "DeepSeek Vision",
             "input_modalities": ["text", "image"], "context_window": 1048576,
             "max_output_tokens": 393216, "effort": {"default_level": "high"}},
            {"id": "audio-model", "input_modalities": ["audio"]},
            {"id": DRAFT_KEY},
        ]})

    substitute_upstream(upstream)
    response = client.post(DISCOVERY_PATH, json={"service": draft_service(
        provider="deepseek", baseUrl="https://api.deepseek.com/v1/chat/completions",
        organization="fixture-org", project="fixture-project",
    )})
    assert response.status_code == 200
    assert response.json()["data"]["models"] == [{
        "id": "deepseek-v4-flash-vision-exp", "name": "DeepSeek Vision", "inputTypes": ["text", "image"],
        "contextWindow": 1048576, "maxTokens": 393216, "reasoningEffort": "high",
    }]
    assert DRAFT_KEY not in response.text


@pytest.mark.parametrize("change", [
    {"id": "other-service"},
    {"baseUrl": "https://catalog.example.invalid/other/v1"},
    {"provider": "openai"},
])
def test_provider_catalog_never_sends_saved_key_for_changed_service(discovery_api, change):
    _, client, substitute_upstream = discovery_api

    def upstream(_request):
        pytest.fail("A changed connection must not receive the saved credential")

    substitute_upstream(upstream)
    response = client.post(DISCOVERY_PATH, json={"service": draft_service(apiKey="********", **change)})
    assert response.status_code == 422
    assert SAVED_KEY not in response.text


@pytest.mark.parametrize("actor", [
    {"uid": 2, "tenant_id": 2, "is_admin": True},
    {"uid": 3, "tenant_id": 1, "is_admin": False},
])
def test_only_platform_admin_can_query_model_catalog(discovery_api, actor):
    app, client, substitute_upstream = discovery_api
    app.dependency_overrides[get_current_user] = lambda: actor

    def upstream(_request):
        pytest.fail("Model discovery requested a provider before authorizing the caller")

    substitute_upstream(upstream)
    assert client.post(DISCOVERY_PATH, json={"service": draft_service()}).status_code == 403


@pytest.mark.parametrize("upstream_status", [401, 404, 307])
def test_provider_catalog_failures_do_not_expose_credentials_or_follow_redirects(discovery_api, upstream_status):
    _, client, substitute_upstream = discovery_api
    calls = []

    def upstream(request):
        calls.append(str(request.url))
        return httpx.Response(
            upstream_status,
            headers={"Location": "https://other.example.invalid/v1/models"},
            json={"error": f"Test provider echoed {DRAFT_KEY}"},
        )

    substitute_upstream(upstream)
    response = client.post(DISCOVERY_PATH, json={"service": draft_service()})
    assert response.status_code >= 400
    assert DRAFT_KEY not in response.text and SAVED_KEY not in response.text
    assert calls == [f"{BASE_URL}/models"]
