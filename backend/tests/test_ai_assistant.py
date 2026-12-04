"""Smoke tests for the AI assistant API module."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


def test_detect_intent_oee_and_general():
    from app.api.ai_assistant import detect_intent

    assert detect_intent("show OEE for this week") == "oee"
    assert detect_intent("hello assistant") == "general"


def test_ai_timestamp_serialization_marks_database_utc_values():
    from datetime import datetime

    from app.api.ai_assistant import _now_iso

    assert _now_iso(datetime(2026, 5, 27, 14, 21, 0)) == "2026-05-27T14:21:00+00:00"


@pytest.mark.asyncio
async def test_legacy_chat_uses_the_authenticated_harness_and_preserves_response_contract(monkeypatch):
    from app.api import ai_assistant as api
    from app.services.ai.schemas import AgentResponse
    runner = AsyncMock(return_value=AgentResponse(answer="Harness reply", run_id="run-test"))
    monkeypatch.setattr(api, "_run_agent_for_user", runner)
    user = {"sub": "tester", "tenant_id": 1, "is_admin": True}
    result = await api.chat(api.ChatRequest(message="hello", session_id="demo-session"), user)
    assert result["session_id"] == "demo-session"
    assert result["intent"] == "agent"
    assert result["response"] == "Harness reply"
    runner.assert_awaited_once()
    assert runner.call_args.args[1]["sub"] == "tester"


@pytest.mark.asyncio
async def test_smart_analyze_routes_through_authenticated_harness(monkeypatch):
    from app.api import ai_assistant as api
    from app.services.ai.schemas import AgentResponse
    runner = AsyncMock(return_value=AgentResponse(answer="Analysis"))
    monkeypatch.setattr(api, "_run_agent_for_user", runner)
    result = await api.smart_analyze(api.AnalyzeRequest(query="analyze risk"), {"sub": "tester", "tenant_id": 1, "is_admin": True})
    assert result["analysis_type"] == "agent"
    assert result["response"] == "Analysis"
    runner.assert_awaited_once()


@pytest.mark.asyncio
async def test_agent_stream_stages_original_attachments_and_cleans_up(monkeypatch):
    from app.api import ai_assistant as api
    from app.services.ai.schemas import AgentResponse

    app = FastAPI()
    app.include_router(api.router, prefix="/ai")
    user = {"sub": "tester", "tenant_id": 1, "is_admin": True}
    app.dependency_overrides[api.get_current_user] = lambda: user
    monkeypatch.setattr(api, "_normalize_user", AsyncMock(return_value=user))
    monkeypatch.setattr(api, "_load_effective_ai_settings", AsyncMock())
    monkeypatch.setattr(api, "_raise_for_ai_decision", lambda decision: None)

    samples = {
        "large.txt": b"x" * (1024 * 1024 + 1) + b"tail",
        "legacy.doc": b"arbitrary binary bytes\x00\xff",
        "empty.bin": b"",
        "fourth.csv": b"one,two\n",
    }
    staged_paths = []
    received = []

    async def run(body, current_user, event_sink=None):
        assert current_user == user
        received.append({file.name: file.path.read_bytes() for file in body.attachment_files})
        staged_paths.extend(file.path for file in body.attachment_files)
        assert "attachment_files" not in body.model_dump()
        if body.message == "simulate failure":
            raise RuntimeError("simulated run failure")
        return AgentResponse(answer="OK", run_id="run-test")

    monkeypatch.setattr(api, "_run_agent_for_user", run)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        files = [("files", (name, data, "application/octet-stream")) for name, data in samples.items()]
        json_response = await client.post("/ai/agent/stream", json={"message": "ordinary chat"})
        uploaded = await client.post("/ai/agent/stream", data={"request": json.dumps({"message": "read"})}, files=files)
        failed = await client.post("/ai/agent/stream", data={"request": json.dumps({"message": "simulate failure"})}, files=files)
        invalid = await client.post("/ai/agent/stream", data={"request": "invalid JSON"}, files=files)

    assert json_response.status_code == uploaded.status_code == failed.status_code == 200
    assert "event: run.completed" in json_response.text and "event: run.completed" in uploaded.text
    assert "event: run.failed" in failed.text
    assert invalid.status_code == 422
    assert received == [{}, samples, samples]
    assert staged_paths and all(not file.exists() for file in staged_paths)
