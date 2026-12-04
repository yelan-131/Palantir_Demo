"""AI Assistant API backed by explicit runtime storage and provider configuration."""

import anyio
import asyncio
import json
import re
import uuid
from contextlib import ExitStack, aclosing, nullcontext
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import desc, select, update
from starlette.background import BackgroundTask
from starlette.datastructures import UploadFile

from app.api.deps import (
    current_tenant_id,
    current_user_id,
    get_current_user,
    require_admin,
    require_platform_admin,
)
from app.core.audit_context import bind_audit_ip_address, bind_audit_origin, current_audit_ip_address
from app.core.db import db_session
from app.core.production_errors import coded_error, database_unavailable, seed_data_required
from app.models.relational import AIAgentRun, AIConversation, AIDraft, AIMessage, AIToolCall, ApplicationForm, Form
from app.services.ai.agent_runs import AGENT_RUNS, cancel_agent_run, confirm_agent_run, create_agent_run, get_agent_run
from app.services.ai.agent_definition import use_agent_registry
from app.services.ai.chat_attachments import stage_chat_attachments
from app.services.ai.agent_registry import AgentRegistryError, load_agent_registry, save_agent_registry_payload, seed_agent_registry_from_files
from app.services.ai.agent_items import (
    agent_response_status,
    confirmation_item,
    extract_actions,
    extract_confirmation_payload,
    from_legacy_step,
    items_from_steps,
)
from app.services.ai.audit import record_ai_event
from app.services.ai.query_audit import audit_query_policy_denial, list_query_audits
from app.services.ai.client import get_provider
from app.services.ai.page_controls import PageControlResult
from app.services.ai.configuration_review import ConfigurationReviewEdit, revise_configuration
from app.services.ai.record_review import RecordReviewEditRequest, RecordReviewRequest, review_record_fields, revise_record_review
from app.services.ai.relationship_tools import TOOL as RELATIONSHIP_QUERY_TOOL
from app.services.ai.confirmation_stream import ConfirmationStream
from app.services.ai.confirmations import consume_confirmation_token
from app.services.ai.agent_context_router import agent_context_router
from app.services.ai.context_builder import context_builder
from app.services.ai.dynamic_record_drafts import create_dynamic_record_draft_from_agent
from app.services.ai.memory import memory_service
from app.services.ai.orchestrator import run_agent
from app.services.ai.policies import decide_ai_permission, decide_skill_permission
from app.services.ai.provider_catalog import MASKED_API_KEY, ProviderCatalogService, fetch_provider_models
from app.services.ai.providers import ProviderConfigurationError
from app.services.ai.runtime import agent_runtime
from app.services.ai.schemas import AIProviderConfig, AgentRequest, AgentResponse, ChatMessage, ChatOptions, DraftSaveRequest
from app.services.ai.settings import (
    AI_SYSTEM_SETTINGS,
    audit_enabled,
    load_persisted_ai_settings,
    mask_settings as _mask_settings,
    maybe_mask_sensitive_payload,
    merge_ai_settings,
    record_tool_calls_enabled,
    runtime_status,
    save_persisted_ai_settings,
    settings_to_provider_config as _settings_to_provider_config,
)
from app.services.ai.skills import list_skills
from app.services.ai.skill_import import parse_skill_markdown, split_skill_markdown
from app.services.ai.skill_loader import bundled_skill_source
from app.services.ai.tenant_context import require_tenant_id
from app.services.ai.tool_executor import agent_tool_executor
from app.services.ai.tool_registry import list_tools

router = APIRouter()
_CONFIRMATION_TASKS: set[asyncio.Task] = set()
_ACTIVE_CONFIRMATIONS: dict[tuple[int, str, str, str], ConfirmationStream] = {}
_NATIVE_FORM_DRAFTS = '_native_form_drafts'
_CONFIRMATION_LINEAGE = '_confirmation_lineage'
_PRIVATE_CONVERSATION_METADATA = {_NATIVE_FORM_DRAFTS, _CONFIRMATION_LINEAGE}


class ChatRequest(BaseModel):
    message: str
    session_id: str | None = None


class AnalyzeRequest(BaseModel):
    query: str
    entity_type: str | None = None
    entity_id: int | None = None


class ProviderTestRequest(BaseModel):
    provider_config: AIProviderConfig


class AISettingsRequest(BaseModel):
    settings: dict


class AIModelCatalogRequest(BaseModel):
    service: ProviderCatalogService


class AIAgentRegistryRequest(BaseModel):
    skills: dict[str, Any] | list[dict[str, Any]]
    tools: dict[str, Any] | list[dict[str, Any]]


class SkillMarkdownRequest(BaseModel):
    markdown: str = Field(max_length=100_000)


class AgentRunConfirmRequest(BaseModel):
    confirmation_token: str | None = None
    confirmed: bool = True
    continue_conversation_id: str | None = Field(default=None, max_length=100)
    continue_route: str | None = Field(default=None, max_length=1000)
    follow_design_tools: bool = False


class AgentConversationRequest(BaseModel):
    title: str | None = None
    page: str | None = None
    document_id: str | None = None
    document_title: str | None = None
    context: dict[str, Any] | None = None


class AgentConversationUpdateRequest(BaseModel):
    title: str | None = None
    status: str | None = None


async def _load_effective_ai_settings():
    try:
        return await load_persisted_ai_settings(strict=True)
    except Exception as exc:
        raise database_unavailable("AI 设置读取失败，请稍后重试") from exc


def _roles_for_user(user: dict) -> list[dict]:
    if user.get("roles"):
        return user["roles"]
    if user.get("is_admin"):
        return [{"name": "admin", "label": "Admin"}]
    return []


async def _normalize_user(user: dict) -> dict:
    from app.services.ai.identity_context import resolve_ai_identity
    return await resolve_ai_identity(user)


def _user_key(user: dict[str, Any]) -> str:
    return str(user.get("sub") or user.get("username") or user.get("uid") or "guest")


def _now_iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return value.isoformat() if hasattr(value, "isoformat") else None


def _serialize_conversation(row: AIConversation) -> dict[str, Any]:
    return {
        "id": row.conversation_id,
        "tenant_id": row.tenant_id,
        "conversation_id": row.conversation_id,
        "user_id": row.user_id,
        "page": row.page,
        "document_id": row.document_id,
        "title": row.title,
        "status": row.status,
        "last_message": row.last_message,
        "metadata": {key: value for key, value in (row.metadata_json or {}).items() if key not in _PRIVATE_CONVERSATION_METADATA},
        "created_at": _now_iso(row.created_at),
        "updated_at": _now_iso(row.updated_at),
    }


def _serialize_message(row: AIMessage, run: AIAgentRun | None = None) -> dict[str, Any]:
    payload = {
        "id": row.message_id,
        "tenant_id": row.tenant_id,
        "message_id": row.message_id,
        "conversation_id": row.conversation_id,
        "role": row.role,
        "content": row.content,
        "evidence": row.evidence or [],
        "model_name": row.model_name,
        "usage": row.usage,
        "status": row.status,
        "error": row.error,
        "created_at": _now_iso(row.created_at),
        "updated_at": _now_iso(row.updated_at),
    }
    if run:
        items = getattr(run, "items", None) or []
        payload.update(
            {
                "run_id": run.run_id,
                "mode": run.mode,
                "items": items,
                "risk_level": run.risk_level,
                "requires_confirmation": run.requires_confirmation,
                "run_status": run.status,
            }
        )
    return payload


def _serialize_run(row: AIAgentRun) -> dict[str, Any]:
    items = getattr(row, "items", None) or []
    return {
        "id": row.run_id,
        "tenant_id": row.tenant_id,
        "run_id": row.run_id,
        "conversation_id": row.conversation_id,
        "user_message_id": row.user_message_id,
        "assistant_message_id": row.assistant_message_id,
        "status": row.status,
        "mode": row.mode,
        "input_message": row.input_message,
        "answer": row.answer,
        "items": items,
        "evidence": row.evidence or [],
        "risk_level": row.risk_level,
        "requires_confirmation": row.requires_confirmation,
        "created_at": _now_iso(row.created_at),
        "updated_at": _now_iso(row.updated_at),
    }


def _public_agent_run(run: dict[str, Any]) -> dict[str, Any]:
    items = run.get("items") if isinstance(run.get("items"), list) else []
    if not items and isinstance(run.get("steps"), list):
        items = items_from_steps(run.get("steps"), run_id=str(run.get("run_id") or ""))
    return {
        key: value
        for key, value in {
            **run,
            "items": items,
        }.items()
        if key not in {"steps", "actions", "confirmation_payload"}
    }


def _raise_for_ai_decision(decision):
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason or "AI action is not allowed")


def _audit_ai_event(user: dict, event_type: str, payload: dict):
    if not audit_enabled(AI_SYSTEM_SETTINGS):
        return None
    return record_ai_event(user, event_type, maybe_mask_sensitive_payload(payload, AI_SYSTEM_SETTINGS))


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _agent_note_for_step(step: dict[str, Any]) -> str | None:
    step_id = str(step.get("id") or "")
    if step_id == "step-identity":
        return "我先确认当前用户和权限边界。"
    if step_id == "step-ai-permission":
        return "权限检查通过后，我再继续读取上下文和业务信息。"
    if step_id == "step-context-intent":
        return "我会先判断这次问题需要普通对话、知识检索，还是业务数据上下文。"
    if step_id == "step-context-builder":
        sources = step.get("sources") if isinstance(step.get("sources"), dict) else {}
        return (
            "我已把最近消息、记忆和证据整理进本轮上下文。"
            if sources
            else "我已整理本轮可用的对话上下文。"
        )
    if step_id == "step-planner":
        return "我已经规划好接下来要走的任务路径。"
    if step_id == "step-knowledge-search":
        count = step.get("result_count")
        return f"我先检索知识库和证据，找到了 {count} 条相关结果。" if count is not None else "我先检索知识库和证据。"
    if step_id == "step-tool-contract":
        tool = step.get("tool") or "目标工具"
        return f"在准备执行前，我读取了 {tool} 的工具合约，确认必填字段和写入边界。"
    if step_id == "step-skill-selection":
        skill = step.get("skill")
        return f"我选择用 {skill} 来处理这个动作。" if skill else "我已选择可用工具来处理这个动作。"
    if step_id.startswith("step-skill-policy"):
        return "我又复核了一次工具权限，写入类动作会等待你确认。"
    if step_id == "step-confirmation":
        return "我已经整理好待确认动作，确认前不会写入系统。"
    if step_id == "step-answer":
        return "工具和上下文都整理完了，我开始生成最终回复。"
    if str(step.get("type") or "") == "tool":
        tool = step.get("tool")
        return f"我调用 {tool} 获取结果。" if tool else "我调用工具获取结果。"
    return None


def _tool_event_payload(step: dict[str, Any]) -> dict[str, Any] | None:
    if str(step.get("type") or "") != "tool":
        return None
    tool = step.get("tool")
    if not tool:
        return None
    payload = {
        "step_id": step.get("id"),
        "tool": tool,
        "status": step.get("status") or "completed",
    }
    if step.get("result_count") is not None:
        payload["result_count"] = step.get("result_count")
    if step.get("summary"):
        payload["summary"] = step.get("summary")
    return payload


async def _emit_agent_step(event_sink, step: dict[str, Any]) -> None:
    if event_sink:
        item = step if "item_id" in step and "payload" in step else from_legacy_step(step)
        note = _agent_note_for_step(step)
        if note:
            await event_sink("assistant.note", {"message": note, "item_id": item.get("item_id")})
        await event_sink("item.updated", item)


async def _execute_confirmed_agent_run(
    run: dict[str, Any],
    current_user: dict[str, Any],
    event_sink=None,
) -> dict[str, Any]:
    """Execute supported confirmed Agent actions through registered backend tools."""

    async def finalize_batch(session: AsyncSession, result: dict[str, Any]) -> None:
        await _sync_persisted_agent_run_final_state(
            result["run_id"], current_user, status=result["status"], run_state=result, session=session,
        )

    with bind_audit_origin("ai", run_id=run.get("run_id")):
        return await agent_tool_executor.execute_confirmed_run(
            run,
            current_user=current_user,
            persist_ai_draft=_persist_ai_draft,
            update_ai_draft_status=_update_ai_draft_status,
            audit_ai_event=_audit_ai_event if record_tool_calls_enabled(AI_SYSTEM_SETTINGS) else None,
            event_sink=event_sink,
            settings=AI_SYSTEM_SETTINGS,
            finalize_batch=finalize_batch,
        )


async def _persist_ai_draft(
    current_user: dict[str, Any],
    *,
    skill: str,
    payload: dict[str, Any],
    evidence: list[dict[str, Any]] | None = None,
    source: str = "manual_save",
    run_id: str | None = None,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    draft_id = f"draft-{uuid.uuid4().hex[:12]}"
    record = {
        "draft_id": draft_id,
        "status": "draft",
        "skill": skill,
        "payload": payload,
        "evidence": evidence or [],
        "created_by": _user_key(current_user),
        "created_at": datetime.now().isoformat(),
        "source": source,
        "run_id": run_id or None,
        "persisted": False,
    }
    try:
        async with (nullcontext(session) if session is not None else db_session()) as session:
            draft = AIDraft(
                tenant_id=current_tenant_id(current_user),
                draft_id=draft_id,
                skill=skill,
                status="draft",
                payload=payload,
                evidence=evidence or [],
                source=source,
                run_id=run_id or None,
                created_by=_user_key(current_user),
                metadata_json={},
            )
            session.add(draft)
            await session.commit()
            await session.refresh(draft)
            record["persisted"] = True
            record["id"] = draft.id
            record["created_at"] = _now_iso(draft.created_at) or record["created_at"]
    except SQLAlchemyError as exc:
        raise database_unavailable("AI draft storage is unavailable") from exc
    return record


async def _load_ai_draft_for_user(
    *,
    draft_id: str,
    current_user: dict[str, Any],
) -> dict[str, Any] | None:
    tenant_id = current_tenant_id(current_user)
    user_key = _user_key(current_user)
    try:
        async with db_session() as session:
            row = (
                await session.execute(
                    select(AIDraft).where(
                        AIDraft.tenant_id == tenant_id,
                        AIDraft.draft_id == draft_id,
                        AIDraft.created_by == user_key,
                    )
                )
            ).scalar_one_or_none()
            if not row:
                return None
            return {
                "id": row.id,
                "draft_id": row.draft_id,
                "status": row.status,
                "skill": row.skill,
                "payload": row.payload or {},
                "evidence": row.evidence or [],
                "source": row.source,
                "run_id": row.run_id,
                "created_by": row.created_by,
                "created_at": _now_iso(row.created_at),
                "metadata": row.metadata_json or {},
                "persisted": True,
            }
    except SQLAlchemyError as exc:
        raise database_unavailable("AI draft storage is unavailable") from exc
    return None


async def _update_ai_draft_status(
    *,
    draft_id: str | None,
    current_user: dict[str, Any],
    status: str,
    metadata: dict[str, Any] | None = None,
    session: AsyncSession | None = None,
) -> None:
    if not draft_id:
        return
    tenant_id = current_tenant_id(current_user)
    user_key = _user_key(current_user)
    try:
        async with (nullcontext(session) if session is not None else db_session()) as session:
            row = await session.scalar(
                select(AIDraft).where(
                    AIDraft.tenant_id == tenant_id,
                    AIDraft.draft_id == draft_id,
                    AIDraft.created_by == user_key,
                )
            )
            if not row:
                return
            row.status = status
            row.metadata_json = {**(row.metadata_json or {}), **(metadata or {})}
            await session.commit()
    except SQLAlchemyError as exc:
        raise database_unavailable("AI draft storage is unavailable") from exc


async def _sync_persisted_agent_run_final_state(
    run_id: str,
    current_user: dict[str, Any],
    *,
    status: str,
    run_state: dict[str, Any] | None = None,
    clear_pending_action_state: bool = True,
    session: AsyncSession | None = None,
) -> None:
    tenant_id = current_tenant_id(current_user)

    async def apply_state(session: AsyncSession) -> None:
        persisted_run = await session.scalar(
            select(AIAgentRun).where(
                AIAgentRun.tenant_id == tenant_id,
                AIAgentRun.run_id == run_id,
            )
        )
        if not persisted_run:
            return
        persisted_run.status = status
        if run_state and isinstance(run_state.get("items"), list):
            from app.services.ai.run_recovery import merge_execution_items
            persisted_run.items = merge_execution_items(persisted_run.items, run_state)
        if status in {"completed", "cancelled", "failed"}:
            persisted_run.requires_confirmation = False
        conversation = await session.scalar(
            select(AIConversation).where(
                AIConversation.tenant_id == tenant_id,
                AIConversation.conversation_id == persisted_run.conversation_id,
                AIConversation.user_id == _user_key(current_user),
            )
        )
        if conversation and clear_pending_action_state:
            metadata = dict(conversation.metadata_json or {})
            metadata.pop("pending_action_state", None)
            conversation.metadata_json = metadata

    if session is not None:
        await apply_state(session)
        return

    try:
        async with db_session() as session:
            await apply_state(session)
            await session.commit()
    except SQLAlchemyError:
        return

async def _load_persisted_agent_run_for_confirmation(
    run_id: str,
    token: str,
    current_user: dict[str, Any],
) -> dict[str, Any]:
    tenant_id = current_tenant_id(current_user)
    user_key = _user_key(current_user)
    async with db_session() as session:
        row = await session.scalar(
            select(AIAgentRun).where(
                AIAgentRun.tenant_id == tenant_id,
                AIAgentRun.run_id == run_id,
            )
        )
        if not row:
            raise ValueError("Agent run not found")
        if row.status == "cancelled":
            raise ValueError("Cancelled agent runs cannot be confirmed")
        if row.status in {"confirmed", "completed"}:
            raise ValueError("Agent run has already been confirmed")
        items = getattr(row, "items", None) or []
        confirmation_payload = extract_confirmation_payload(items)
        expected_token = str(confirmation_payload.get("confirmation_token") or "")
        if not expected_token or expected_token != token:
            raise ValueError("Confirmation token does not match this agent run")
        if str(confirmation_payload.get("user") or "") != user_key:
            raise ValueError("Confirmation token does not belong to the current user")
        expires_at = confirmation_payload.get("expires_at")
        if expires_at:
            try:
                if datetime.fromisoformat(str(expires_at)) < datetime.now():
                    raise ValueError("Confirmation token has expired")
            except ValueError as exc:
                if "expired" in str(exc):
                    raise
        # Claim before executing, so a recovered run cannot be confirmed twice
        # by concurrent requests or workers after an application restart.
        claimed = await session.execute(
            update(AIAgentRun).where(
                AIAgentRun.tenant_id == tenant_id,
                AIAgentRun.run_id == run_id,
                AIAgentRun.status == "waiting_confirmation",
            ).values(status="confirmed")
        )
        if claimed.rowcount != 1:
            raise ValueError("Agent run has already been confirmed")
        await session.commit()
        return {
            "run_id": row.run_id,
            "tenant_id": tenant_id,
            "status": "confirmed",
            "mode": row.mode,
            "message": row.input_message,
            "page": None,
            "context": {},
            "answer": row.answer,
            "evidence": row.evidence or [],
            "items": items,
            "actions": extract_actions(items),
            "requires_confirmation": row.requires_confirmation,
            "risk_level": row.risk_level,
            "created_by": user_key,
            "created_at": row.created_at.isoformat() if row.created_at else datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "confirmation": {**confirmation_payload, "status": "confirmed", "confirmed_at": datetime.now().isoformat()},
        }


# Simulated AI responses based on intent detection
INTENT_RESPONSES = {
    "oee": {
        "keywords": ["OEE", "oee", "设备综合效率", "综合效率"],
        "handler": "handle_oee_query",
    },
    "equipment": {
        "keywords": ["设备", "健康", "故障", "维修", "machine", "health"],
        "handler": "handle_equipment_query",
    },
    "production": {
        "keywords": ["产量", "产能", "排产", "工单", "production"],
        "handler": "handle_production_query",
    },
    "quality": {
        "keywords": ["质量", "缺陷", "良率", "SPC", "quality", "检验"],
        "handler": "handle_quality_query",
    },
    "supply": {
        "keywords": ["供应链", "库存", "供应商", "物流", "supply"],
        "handler": "handle_supply_query",
    },
}


def detect_intent(message: str) -> str:
    for intent, config in INTENT_RESPONSES.items():
        for kw in config["keywords"]:
            if kw in message:
                return intent
    return "general"


async def handle_oee_query(message: str) -> dict:
    async def _query(db):
        from app.models.relational import ProductionLine

        result = await db.execute(select(ProductionLine))
        lines = result.scalars().all()
        if not lines:
            return None
        line_data = [
            {"line": line.name, "oee_target": f"{float(line.oee_target or 0) * 100:.1f}%"}
            for line in lines
        ]
        return {
            "answer": "Current production-line OEE targets:\n" + "\n".join(f"- {d['line']}: {d['oee_target']}" for d in line_data),
            "data": line_data,
        }

    result = await _try_db(_query)
    if result is not None:
        return result
    raise seed_data_required("Production line seed data is required for OEE questions")

async def handle_equipment_query(message: str) -> dict:
    async def _query(db):
        from app.models.relational import Equipment

        result = await db.execute(select(Equipment).where(Equipment.health_score < 80).order_by(Equipment.health_score))
        low_health = result.scalars().all()
        if not low_health:
            return None
        eq_data = [{"name": item.name, "score": round(float(item.health_score or 0), 1)} for item in low_health[:5]]
        return {
            "answer": f"Equipment requiring attention: {len(low_health)}\n" + "\n".join(f"- {item['name']}: health {item['score']}" for item in eq_data),
            "data": eq_data,
        }

    result = await _try_db(_query)
    if result is not None:
        return result
    raise seed_data_required("Equipment seed data is required for equipment questions")

async def handle_production_query(message: str) -> dict:
    async def _query(db):
        from app.models.relational import WorkOrder

        wo_result = await db.execute(select(WorkOrder))
        work_orders = wo_result.scalars().all()
        if not work_orders:
            return None
        total = len(work_orders)
        in_progress = sum(1 for item in work_orders if item.status == "in_progress")
        return {
            "answer": f"Current work-order status: {total} total, {in_progress} in progress, {total - in_progress} completed or pending.",
            "data": {"total": total, "in_progress": in_progress},
        }

    result = await _try_db(_query)
    if result is not None:
        return result
    raise seed_data_required("Work order seed data is required for production questions")

async def handle_quality_query(message: str) -> dict:
    raise seed_data_required("Quality question handling requires migrated quality seed data")

async def handle_supply_query(message: str) -> dict:
    raise seed_data_required("Supply-chain question handling requires migrated supply seed data")

# DB session helper — unified via core.db.safe_db_call
from app.core.db import safe_db_call as _try_db  # noqa: E402


async def _run_agent_for_user(body: AgentRequest, current_user: dict, event_sink=None):
    await _load_effective_ai_settings()
    identity_step = {
        "id": "step-identity",
        "type": "identity",
        "status": "completed",
        "user": current_user.get("sub") or current_user.get("username") or "unknown",
        "roles": [role.get("name") if isinstance(role, dict) else role for role in current_user.get("roles", [])],
        "is_admin": bool(current_user.get("is_admin")),
    }
    await _emit_agent_step(event_sink, identity_step)
    base_decision = decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "qa", risk_level="low")
    _raise_for_ai_decision(base_decision)
    ai_permission_step = {
        "id": "step-ai-permission",
        "type": "policy",
        "status": "completed",
        "capability": base_decision.capability,
        "matched_role": base_decision.matched_role,
        "requires_confirmation": base_decision.requires_confirmation,
        "audit_required": base_decision.audit_required,
    }
    await _emit_agent_step(event_sink, ai_permission_step)
    body.provider_config = _settings_to_provider_config(AI_SYSTEM_SETTINGS)
    context = body.context or {}
    if not body.is_confirmation_follow_up:
        context.pop("confirmedExecution", None)
    context["_current_user"] = current_user
    context["_tenant_id"] = current_tenant_id(current_user)
    context["_user_key"] = _user_key(current_user)
    resume_draft_id = context.get("resumeDraftId") or context.get("resume_draft_id")
    if resume_draft_id and not context.get("resumeDraft"):
        draft_record = await _load_ai_draft_for_user(draft_id=str(resume_draft_id), current_user=current_user)
        if not draft_record:
            raise HTTPException(status_code=404, detail="待确认操作不存在")
        if draft_record.get("status") in {"executed", "cancelled"}:
            raise HTTPException(status_code=409, detail="待确认操作已不可编辑")
        decision = decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "draft", risk_level="medium")
        _raise_for_ai_decision(decision)
        resume_step = {
            "id": "step-draft-resume",
            "type": "context",
            "status": "completed",
            "draft_id": draft_record.get("draft_id"),
            "skill": draft_record.get("skill"),
            "draft_status": draft_record.get("status"),
        }
        await _emit_agent_step(event_sink, resume_step)
        await _update_ai_draft_status(
            draft_id=str(resume_draft_id),
            current_user=current_user,
            status="reviewing",
            metadata={"last_resumed_at": datetime.now().isoformat()},
        )
        draft_record["status"] = "reviewing"
        context["resumeDraft"] = draft_record
        if not context.get("pendingActionState"):
            payload = draft_record.get("payload") if isinstance(draft_record.get("payload"), dict) else {}
            payload = {**payload, "_source_draft_id": draft_record.get("draft_id")}
            context["pendingActionState"] = {
                "status": "ready_for_confirmation",
                "skill": draft_record.get("skill"),
                "source_message": payload.get("source_message") or body.message,
                "collected_slots": payload,
                "missing_slots": [],
                "notes": [f"resume pending action {draft_record.get('draft_id')}"],
            }
            context["pending_action_state"] = context["pendingActionState"]
    conversation_id = context.get("conversation_id") or context.get("conversationId")
    if conversation_id and not context.get("recentMessages"):
        tenant_id = current_tenant_id(current_user)
        user_key = _user_key(current_user)
        async with db_session() as session:
            conversation = await session.scalar(
                select(AIConversation).where(
                    AIConversation.tenant_id == tenant_id,
                    AIConversation.conversation_id == str(conversation_id),
                    AIConversation.user_id == user_key,
                    AIConversation.status == "active",
                )
            )
            if conversation:
                pending_action_state = (conversation.metadata_json or {}).get("pending_action_state")
                if pending_action_state and not context.get("pendingActionState"):
                    context["pendingActionState"] = pending_action_state
                    context["pending_action_state"] = pending_action_state
                rows = (
                    await session.execute(
                        select(AIMessage)
                        .where(AIMessage.tenant_id == tenant_id, AIMessage.conversation_id == str(conversation_id))
                        .order_by(desc(AIMessage.id))
                        .limit(8)
                    )
                ).scalars().all()
                context["recentMessages"] = [
                    {"role": row.role, "content": row.content}
                    for row in reversed(rows)
                    if row.role in {"user", "assistant"}
                ]
    body.context = context
    context_need = agent_context_router.classify(body.message, body.context)
    if event_sink and context.get("pageControlsSupported") and context.get("surface") != "knowledge" and not body.is_confirmation_follow_up:
        from app.services.ai.application_navigation import explicit_navigation_request
        if explicit_navigation_request(body.message):
            context_need = "ui_page"
    purpose = 'chat' if context_need in {'none', 'ui_page', 'knowledge_rag'} else 'reasoning'
    body.context = {**(body.context or {}), '_model_purpose': purpose}
    body.provider_config = _settings_to_provider_config(AI_SYSTEM_SETTINGS, purpose=purpose)
    semantic_context: dict[str, Any] = {"intent": context_need, "objects": [], "records": [], "relations": []}
    if context_need in {"business_query", "visible_dataset", "current_object", "semantic_graph"}:
        decision = decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "business_query")
        if not decision.allowed:
            await audit_query_policy_denial(current_user, AI_SYSTEM_SETTINGS, decision)
            _raise_for_ai_decision(decision)
    if context_need in {"business_query", "visible_dataset", "current_object", "semantic_graph", "draft_action"}:
        async with db_session() as session:
            semantic_context = await agent_context_router.build_semantic_context(
                session,
                message=body.message,
                context=body.context or {},
                tenant_id=current_tenant_id(current_user),
                user=current_user,
            )
        body.context = {
            **(body.context or {}),
            "contextNeed": context_need,
            "semanticContext": semantic_context,
        }
    context_intent_step = {
        "id": "step-context-intent",
        "type": "context",
        "status": "completed",
        "intent": context_need,
        "semantic_objects": len(semantic_context.get("objects") or []),
        "semantic_records": semantic_context.get("record_count", 0),
    }
    show_sources = (AI_SYSTEM_SETTINGS.get("contextPolicy") or {}).get("showContextSources", True)
    if show_sources:
        await _emit_agent_step(event_sink, context_intent_step)
    conversation_id = (body.context or {}).get("conversation_id") or (body.context or {}).get("conversationId")
    if conversation_id:
        async with db_session() as session:
            runtime_context = await context_builder.build(
                session,
                request=body,
                user=current_user,
                settings=AI_SYSTEM_SETTINGS,
                conversation_id=str(conversation_id),
                page=(body.context or {}).get("route") or body.page,
                document_id=(body.context or {}).get("document_id") or (body.context or {}).get("documentId"),
                tenant_id=current_tenant_id(current_user),
                user_key=_user_key(current_user),
                evidence=[],
            )
        context_builder_step = {
            "id": "step-context-builder",
            "type": "context",
            "status": "completed",
            "sources": runtime_context.get("context_sources") or {},
            "semantic_context": runtime_context.get("semantic_context") or {},
        }
        body.context = {**(body.context or {}), "recentMessages": runtime_context.get("recent_messages") or [], "memories": runtime_context.get("memories") or [], "runtimeContext": runtime_context}
        if show_sources:
            await _emit_agent_step(event_sink, context_builder_step)
    result = await run_agent(body, current_user, event_sink=event_sink)
    if show_sources:
        result.items.insert(0, from_legacy_step(context_intent_step, run_id=result.run_id))
    if conversation_id and show_sources:
        result.items.insert(0, from_legacy_step(context_builder_step, run_id=result.run_id))
    result.items = [
        from_legacy_step(identity_step, run_id=result.run_id),
        from_legacy_step(ai_permission_step, run_id=result.run_id),
        *result.items,
    ]
    if result.actions:
        registry = await load_agent_registry(tenant_id=current_tenant_id(current_user))
        with use_agent_registry(registry):
            await _apply_agent_action_policies(result, current_user, event_sink)
    for internal_key in ("_current_user", "_tenant_id", "_user_key"):
        body.context.pop(internal_key, None)
    run = create_agent_run(body, result, current_user)
    if result.actions:
        _audit_ai_event(
            current_user,
            "agent_actions_prepared",
            {"run_id": run["run_id"], "actions": [action.model_dump() for action in result.actions]},
        )
    else:
        _audit_ai_event(current_user, "agent_qa_completed", {"run_id": run["run_id"], "evidence_count": len(result.evidence)})
    return result


async def _apply_agent_action_policies(result, current_user, event_sink):
    for action in result.actions:
        from app.services.ai.policies import decide_tool_permission
        decision = decide_tool_permission(current_user, AI_SYSTEM_SETTINGS, str(action.payload.get("_harness_tool")), skill_name=action.skill) if action.payload.get("_harness_tool") else decide_skill_permission(current_user, AI_SYSTEM_SETTINGS, action)
        _raise_for_ai_decision(decision)
        action.requires_confirmation = action.requires_confirmation or decision.requires_confirmation
        skill_policy_step = {
            "id": f"step-skill-policy-{action.skill}",
            "type": "policy",
            "status": "completed",
            "skill": action.skill,
            "capability": decision.capability,
            "matched_role": decision.matched_role,
            "requires_confirmation": decision.requires_confirmation,
            "audit_required": decision.audit_required,
        }
        result.items.append(from_legacy_step(skill_policy_step, run_id=result.run_id))
        await _emit_agent_step(event_sink, skill_policy_step)


def _merge_native_form_draft_state(bindings, run_id, items):
    for item in items:
        if item.get("type") != "page_action" or item.get("status") != "completed":
            continue
        draft = (item.get("payload") or {}).get("native_form_draft")
        if not draft:
            continue
        draft_id, action = draft["draft_id"], draft["action"]
        if action in {"open_draft", "draft_new"}:
            bindings.setdefault(draft_id, {
                "origin_run_id": run_id,
                "form_code": draft["form_code"],
                "application_id": draft.get("application_id"),
            })
        if draft_id not in bindings:
            continue
        if action in {"draft_new", "review"} and draft["review_ready"]:
            bindings[draft_id] = {**bindings[draft_id], "review_run_id": run_id}
        elif action in {"add_field", "set_field_properties", "configure_layout"} and not draft["review_ready"]:
            bindings[draft_id] = {**bindings[draft_id], "review_run_id": None}


def _record_native_form_draft_state(conversation, run, items, body):
    metadata = dict(conversation.metadata_json or {})
    bindings = dict(metadata.get(_NATIVE_FORM_DRAFTS) or {})
    _merge_native_form_draft_state(bindings, run.run_id, items)
    if body.is_confirmation_follow_up and run.status != "failed":
        confirmed = (body.context or {}).get("confirmedExecution") or {}
        draft_id = confirmed.get("native_designer_draft")
        if draft_id in bindings and bindings[draft_id]["origin_run_id"] == confirmed.get("run_id"):
            bindings[draft_id] = {**bindings[draft_id], "continued_run_id": run.run_id}
    if bindings:
        conversation.metadata_json = {**metadata, _NATIVE_FORM_DRAFTS: bindings}


async def _persist_agent_turn(body: AgentRequest, result: AgentResponse, current_user: dict, *, assistant_only=False) -> dict[str, Any] | None:
    if not audit_enabled(AI_SYSTEM_SETTINGS):
        return None
    conversation_id = str((body.context or {}).get("conversation_id") or (body.context or {}).get("conversationId") or "")
    if not conversation_id:
        return None

    user_key = _user_key(current_user)
    tenant_id = current_tenant_id(current_user)
    async with db_session() as session:
        conversation = await session.scalar(
            select(AIConversation).where(
                AIConversation.tenant_id == tenant_id,
                AIConversation.conversation_id == conversation_id,
                AIConversation.user_id == user_key,
                AIConversation.status == "active",
            )
        )
        if not conversation:
            raise HTTPException(status_code=404, detail="Agent conversation not found")

        safe_message = str(maybe_mask_sensitive_payload(body.message, AI_SYSTEM_SETTINGS))
        safe_answer = str(maybe_mask_sensitive_payload(result.answer, AI_SYSTEM_SETTINGS))
        safe_evidence = maybe_mask_sensitive_payload(result.evidence, AI_SYSTEM_SETTINGS)
        safe_items = maybe_mask_sensitive_payload(result.items, AI_SYSTEM_SETTINGS)
        # The platform confirmation nonce is an owner-bound UI protocol value,
        # not a model/provider credential. It must survive transcript recovery.
        for original, stored in zip(result.items, safe_items):
            if original.get("type") == "confirmation" and isinstance(stored.get("payload"), dict):
                nonce = (original.get("payload") or {}).get("confirmation_token")
                if nonce:
                    stored["payload"]["confirmation_token"] = nonce
        user_message = None if assistant_only else AIMessage(
            tenant_id=tenant_id,
            message_id=f"msg-{uuid.uuid4().hex[:12]}",
            conversation_id=conversation_id,
            role="user",
            content=safe_message,
            evidence=[],
            status="completed",
        )
        assistant_message = AIMessage(
            tenant_id=tenant_id,
            message_id=f"msg-{uuid.uuid4().hex[:12]}",
            conversation_id=conversation_id,
            role="assistant",
            content=safe_answer,
            evidence=safe_evidence,
            model_name=next(
                (
                    str(item.get("model") or (item.get("payload") or {}).get("model"))
                    for item in reversed(result.items)
                    if item.get("type") == "answer" and (item.get("model") or (item.get("payload") or {}).get("model"))
                ),
                None,
            ),
            usage={"mode": result.mode},
            status=agent_response_status(result),
        )
        run = AIAgentRun(
            tenant_id=tenant_id,
            run_id=result.run_id or f"run-{uuid.uuid4().hex[:12]}",
            conversation_id=conversation_id,
            user_message_id=user_message.message_id if user_message else None,
            assistant_message_id=assistant_message.message_id,
            status=agent_response_status(result),
            mode=result.mode,
            input_message=safe_message,
            answer=safe_answer,
            items=safe_items,
            evidence=safe_evidence,
            risk_level=result.risk_level,
            requires_confirmation=result.requires_confirmation,
        )
        records: list[Any] = [assistant_message, run]
        if user_message:
            records.insert(0, user_message)
        relationship_calls = [item for item in safe_items if item.get("tool") == RELATIONSHIP_QUERY_TOOL]
        if record_tool_calls_enabled(AI_SYSTEM_SETTINGS) and relationship_calls:
            inputs = {item.get("tool_call_id"): item.get("payload") or {}
                      for item in relationship_calls if item.get("type") == "tool_call"}
            for item in relationship_calls:
                if item.get("type") == "tool_result":
                    records.append(AIToolCall(
                        tenant_id=tenant_id,
                        call_id=f"call-{uuid.uuid4().hex[:12]}",
                        run_id=run.run_id,
                        tool_name=RELATIONSHIP_QUERY_TOOL,
                        input=inputs.get(item.get("tool_call_id"), {}),
                        output=item.get("payload") or {},
                        status=item.get("status") or "completed",
                        duration_ms=item.get("duration_ms") or 0,
                    ))
        elif record_tool_calls_enabled(AI_SYSTEM_SETTINGS) and (result.evidence or (body.context or {}).get("surface") == "knowledge"):
            records.append(
                AIToolCall(
                    tenant_id=tenant_id,
                    call_id=f"call-{uuid.uuid4().hex[:12]}",
                    run_id=run.run_id,
                    tool_name="knowledge.search",
                    skill_name="knowledge.answer_question",
                    input={
                        "query": safe_message,
                        "document_id": (body.context or {}).get("document_id") or (body.context or {}).get("documentId"),
                    },
                    output={"result_count": len(result.evidence), "results": safe_evidence},
                    status="completed",
                    duration_ms=0,
                )
            )
        if user_message:
            conversation.last_message = safe_message
        conversation.metadata_json = {
            **(conversation.metadata_json or {}),
            "last_run_id": run.run_id,
            "last_surface": (body.context or {}).get("surface") or "global",
        }
        if result.action_state:
            conversation.metadata_json["pending_action_state"] = result.action_state
        elif (body.context or {}).get("pendingActionState") and result.requires_confirmation:
            conversation.metadata_json["pending_action_state"] = (body.context or {}).get("pendingActionState")
        _record_native_form_draft_state(conversation, run, result.items, body)
        if body.is_confirmation_follow_up and run.requires_confirmation and (confirmed := body.context.get("confirmedExecution")):
            lineage = dict(conversation.metadata_json.get(_CONFIRMATION_LINEAGE) or {})
            lineage[run.run_id] = maybe_mask_sensitive_payload(confirmed, AI_SYSTEM_SETTINGS)
            conversation.metadata_json = {**conversation.metadata_json, _CONFIRMATION_LINEAGE: lineage}
        session.add_all(records)
        await memory_service.maybe_compact_conversation(
            session,
            conversation=conversation,
            tenant_id=tenant_id,
            user_key=user_key,
            settings=AI_SYSTEM_SETTINGS,
        )
        await session.commit()
        await session.refresh(conversation)
        if user_message:
            await session.refresh(user_message)
        await session.refresh(assistant_message)
        await session.refresh(run)

        return {
            "conversation": _serialize_conversation(conversation),
            **({"user_message": _serialize_message(user_message)} if user_message else {}),
            "assistant_message": _serialize_message(assistant_message),
            "run": _serialize_run(run),
        }


@router.get("/skills")
async def get_ai_skills(user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    base_decision = decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "qa", risk_level="low")
    _raise_for_ai_decision(base_decision)
    registry = await load_agent_registry(tenant_id=current_tenant_id(current_user))
    with use_agent_registry(registry):
        return {"data": list_skills()}


@router.get("/tools")
async def get_ai_tools(user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    base_decision = decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "qa", risk_level="low")
    _raise_for_ai_decision(base_decision)
    registry = await load_agent_registry(tenant_id=current_tenant_id(current_user))
    with use_agent_registry(registry):
        return {"data": list_tools()}


@router.post("/agent/conversations")
async def create_agent_conversation(body: AgentConversationRequest, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    user_key = _user_key(current_user)
    tenant_id = current_tenant_id(current_user)
    context = body.context or {}
    page = body.page or str(context.get("route") or context.get("page") or "global")
    document_id = body.document_id or context.get("document_id") or context.get("documentId")
    document_title = body.document_title or context.get("document_title") or context.get("documentTitle")
    title = body.title or document_title or "当前窗口"
    metadata = {
        **{key: value for key, value in context.items() if key not in _PRIVATE_CONVERSATION_METADATA},
        "surface": context.get("surface") or ("knowledge" if document_id else "global"),
    }
    async with db_session() as session:
        record = AIConversation(
            tenant_id=tenant_id,
            conversation_id=f"conv-{uuid.uuid4().hex[:12]}",
            user_id=user_key,
            page=page,
            document_id=str(document_id) if document_id else None,
            title=title,
            status="active",
            metadata_json=metadata,
        )
        session.add(record)
        await session.commit()
        await session.refresh(record)
        return {"data": _serialize_conversation(record), "ok": True}


@router.get("/agent/conversations")
async def list_agent_conversations(
    page: str | None = None,
    document_id: str | None = None,
    surface: str | None = None,
    include_closed: bool = False,
    limit: int = Query(30, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    current_user = await _normalize_user(user)
    user_key = _user_key(current_user)
    tenant_id = current_tenant_id(current_user)
    async with db_session() as session:
        stmt = select(AIConversation).where(AIConversation.tenant_id == tenant_id, AIConversation.user_id == user_key)
        if not include_closed:
            stmt = stmt.where(AIConversation.status == "active")
        else:
            stmt = stmt.where(AIConversation.status != "deleted")
        if page:
            stmt = stmt.where(AIConversation.page == page)
        if document_id:
            stmt = stmt.where(AIConversation.document_id == document_id)
        stmt = stmt.order_by(desc(AIConversation.updated_at)).limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        if surface:
            rows = [row for row in rows if (row.metadata_json or {}).get("surface") == surface]
        return {"data": [_serialize_conversation(row) for row in rows], "ok": True}


@router.get("/agent/conversations/{conversation_id}/messages")
async def list_agent_conversation_messages(conversation_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    user_key = _user_key(current_user)
    tenant_id = current_tenant_id(current_user)
    async with db_session() as session:
        conversation = await session.scalar(
            select(AIConversation).where(
                AIConversation.tenant_id == tenant_id,
                AIConversation.conversation_id == conversation_id,
                AIConversation.user_id == user_key,
            )
        )
        if not conversation:
            raise HTTPException(status_code=404, detail="Agent conversation not found")
        active_confirmations = {
            run_id for tenant, owner, chat_id, run_id in _ACTIVE_CONFIRMATIONS
            if (tenant, owner, chat_id) == (tenant_id, user_key, conversation_id)
        }
        rows = (
            await session.execute(
                select(AIMessage)
                .where(AIMessage.tenant_id == tenant_id, AIMessage.conversation_id == conversation_id)
                .order_by(AIMessage.id)
            )
        ).scalars().all()
        assistant_message_ids = [row.message_id for row in rows if row.role == "assistant"]
        runs_by_message: dict[str, AIAgentRun] = {}
        if assistant_message_ids:
            runs = (
                await session.execute(
                    select(AIAgentRun).where(
                        AIAgentRun.tenant_id == tenant_id,
                        AIAgentRun.conversation_id == conversation_id,
                        AIAgentRun.assistant_message_id.in_(assistant_message_ids),
                    )
                )
            ).scalars().all()
            runs_by_message = {row.assistant_message_id: row for row in runs if row.assistant_message_id}
        messages = [_serialize_message(row, runs_by_message.get(row.message_id)) for row in rows]
        active_run_id = next((row.get("run_id") for row in reversed(messages)
                              if row.get("run_id") in active_confirmations), None)
        latest_run = runs_by_message.get(rows[-1].message_id) if rows else None
        continuable_run = (_saved_confirmation(latest_run, user_key)
                           if not active_run_id and conversation.status == "active" else None)
        return {"data": messages, "active_confirmation_run_id": active_run_id,
                "continuable_confirmation_run_id": continuable_run["run_id"] if continuable_run else None, "ok": True}


@router.patch("/agent/conversations/{conversation_id}")
async def update_agent_conversation(
    conversation_id: str,
    body: AgentConversationUpdateRequest,
    user: dict = Depends(get_current_user),
):
    current_user = await _normalize_user(user)
    user_key = _user_key(current_user)
    tenant_id = current_tenant_id(current_user)
    title = (body.title or "").strip()
    status = (body.status or "").strip()
    if body.title is not None and not title:
        raise HTTPException(status_code=400, detail="Conversation title is required")
    if len(title) > 80:
        raise HTTPException(status_code=400, detail="Conversation title is too long")
    if status and status not in {"active", "closed", "deleted"}:
        raise HTTPException(status_code=400, detail="Conversation status is invalid")
    if body.title is None and not status:
        raise HTTPException(status_code=400, detail="Conversation update is empty")
    async with db_session() as session:
        conversation = await session.scalar(
            select(AIConversation).where(
                AIConversation.tenant_id == tenant_id,
                AIConversation.conversation_id == conversation_id,
                AIConversation.user_id == user_key,
            )
        )
        if not conversation:
            raise HTTPException(status_code=404, detail="Agent conversation not found")
        if body.title is not None:
            conversation.title = title
        if status:
            conversation.status = status
        await session.commit()
        await session.refresh(conversation)
        return {"data": _serialize_conversation(conversation), "ok": True}


@router.delete("/agent/conversations/{conversation_id}")
async def close_agent_conversation(conversation_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    user_key = _user_key(current_user)
    tenant_id = current_tenant_id(current_user)
    async with db_session() as session:
        conversation = await session.scalar(
            select(AIConversation).where(
                AIConversation.tenant_id == tenant_id,
                AIConversation.conversation_id == conversation_id,
                AIConversation.user_id == user_key,
            )
        )
        if not conversation:
            raise HTTPException(status_code=404, detail="Agent conversation not found")
        conversation.status = "closed"
        await _load_effective_ai_settings()
        if (AI_SYSTEM_SETTINGS.get("compactionPolicy") or {}).get("compactOnClose", True):
            await memory_service.maybe_compact_conversation(
                session,
                conversation=conversation,
                tenant_id=tenant_id,
                user_key=user_key,
                settings=AI_SYSTEM_SETTINGS,
                force=True,
            )
        await session.commit()
        await session.refresh(conversation)
        return {"data": _serialize_conversation(conversation), "ok": True}


@router.get("/memories")
async def list_ai_memories(
    include_candidates: bool = True,
    limit: int = Query(50, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    current_user = await _normalize_user(user)
    user_key = _user_key(current_user)
    await _load_effective_ai_settings()
    async with db_session() as session:
        rows = await memory_service.list_user_memories(
            session,
            tenant_id=current_tenant_id(current_user),
            user_key=user_key,
            include_candidates=include_candidates,
            limit=limit,
            settings=AI_SYSTEM_SETTINGS,
        )
        return {"data": rows, "ok": True}


@router.delete("/memories/{memory_id}")
async def delete_ai_memory(memory_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    user_key = _user_key(current_user)
    async with db_session() as session:
        memory = await memory_service.delete_user_memory(
            session,
            memory_id=memory_id,
            tenant_id=current_tenant_id(current_user),
            user_key=user_key,
        )
        if not memory:
            raise HTTPException(status_code=404, detail="AI memory not found")
        await session.commit()
        return {"data": memory, "ok": True}


@router.post("/chat")
async def chat(body: ChatRequest, user: dict = Depends(get_current_user)):
    result = await _run_agent_for_user(AgentRequest(message=body.message), await _normalize_user(user))
    return {
        "session_id": body.session_id or result.run_id,
        "message": body.message, "intent": "agent", "response": result.answer,
        "data": {"evidence": result.evidence, "actions": [a.model_dump() for a in result.actions]},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/agent")
async def agent_chat(body: AgentRequest, user: dict = Depends(get_current_user)):
    """Enterprise AI Agent shell: RAG evidence + structured skill actions."""
    current_user = await _normalize_user(user)
    result = await _run_agent_for_user(body, current_user)
    payload = result.model_dump()
    persisted = await _persist_agent_turn(body, result, current_user)
    if persisted:
        payload.update(persisted)
    return payload


def _validate_agent_stream_request(payload: bytes | str) -> AgentRequest:
    try:
        return AgentRequest.model_validate_json(payload)
    except ValidationError as exc:
        raise RequestValidationError([
            {**error, "loc": ("body", *error["loc"])}
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        ]) from exc


@router.post("/agent/stream", openapi_extra={"requestBody": {"required": True, "content": {
    "application/json": {"schema": {"$ref": "#/components/schemas/AgentRequest"}},
    "multipart/form-data": {"schema": {"type": "object", "required": ["request"], "properties": {
        "request": {"type": "string", "description": "AgentRequest JSON"},
        "files": {"type": "array", "items": {"type": "string", "format": "binary"}},
    }}},
}}})
async def agent_chat_stream(request: Request, user: dict = Depends(get_current_user)):
    """Stream an Agent run, with optional original multipart attachments."""
    current_user = await _normalize_user(user)
    attachment_cleanup = ExitStack()
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "multipart/form-data":
        await _load_effective_ai_settings()
        _raise_for_ai_decision(decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "qa", risk_level="low"))
        with attachment_cleanup:
            async with request.form(max_files=float("inf")) as form:
                payload = form.get("request")
                uploads = form.getlist("files")
                if not isinstance(payload, str) or any(not isinstance(upload, UploadFile) for upload in uploads):
                    raise HTTPException(422, "请提供 request JSON 和 files 文件字段")
                body = _validate_agent_stream_request(payload)
                attachments = await anyio.to_thread.run_sync(stage_chat_attachments, uploads, attachment_cleanup)
                body.set_attachment_files(attachments)
            attachment_cleanup = attachment_cleanup.pop_all()
    else:
        body = _validate_agent_stream_request(await request.body())

    return StreamingResponse(
        _agent_stream_events(body, current_user),
        media_type="text/event-stream",
        background=BackgroundTask(attachment_cleanup.close) if body.attachment_files else None,
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def _agent_stream_events(body, current_user):
    async with aclosing(_agent_events(body, current_user)) as events:
        async for event, data in events:
            yield _sse(event, data) if event else ": keep-alive\n\n"


async def _agent_events(body, current_user, *, assistant_only=False):
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()

    async def emit(event: str, data: dict[str, Any]) -> None:
        await queue.put((event, data))

    run_id: str | None = None
    yield "run.accepted", {"status": "accepted", "message": "根据已确认的结果继续处理" if assistant_only else body.message}
    yield "assistant.note", {"message": "确认已完成，正在继续处理原请求。" if assistant_only else "我收到请求了，会先整理上下文，再按需要调用工具。"}
    task = asyncio.create_task(_run_agent_for_user(body, current_user, event_sink=emit))
    loop = asyncio.get_running_loop()
    last_sent = loop.time()
    try:
        while not task.done() or not queue.empty():
            try:
                event, data = await asyncio.wait_for(queue.get(), timeout=0.1)
            except asyncio.TimeoutError:
                # Keep the browser connected while the model is thinking without emitting events.
                if loop.time() - last_sent >= 15:
                    last_sent = loop.time()
                    yield None, {}
                continue
            last_sent = loop.time()
            yield event, data
        result = await task
        payload = result.model_dump()
        run_id = payload.get("run_id")
        persisted = await _persist_agent_turn(body, result, current_user, assistant_only=assistant_only)
        if persisted:
            payload.update(persisted)
            run_id = (persisted.get("run") or {}).get("run_id") or run_id
        status = agent_response_status(result)
        if status != "failed" and body.is_confirmation_follow_up:
            _record_native_form_draft_continuation_in_cache(body, current_user, run_id)
        yield "answer.completed", payload
        yield ("run.failed" if status == "failed" else "run.completed"), {"run_id": run_id, "status": status, "detail": result.answer if status == "failed" else None}
    except HTTPException as exc:
        yield "run.failed", {"status": "failed", "detail": exc.detail, "status_code": exc.status_code}
    except Exception as exc:  # noqa: BLE001 - stream should report failures as events
        yield "run.failed", {"status": "failed", "detail": str(exc)}
    finally:
        if not task.done():
            task.cancel()
            # ASGI disconnect cancellation is level-triggered: let child cleanup finish.
            with anyio.CancelScope(shield=True):
                await asyncio.gather(task, return_exceptions=True)


@router.post("/agent-runs")
async def create_ai_agent_run(body: AgentRequest, user: dict = Depends(get_current_user)):
    """Create an observable Agent run with steps, evidence, and pending confirmations."""
    current_user = await _normalize_user(user)
    result = await _run_agent_for_user(body, current_user)
    return result.model_dump()


@router.get("/agent-runs/{run_id}")
async def get_ai_agent_run(run_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    base_decision = decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "qa", risk_level="low")
    _raise_for_ai_decision(base_decision)
    from app.services.ai.run_recovery import read_run
    run = await read_run(run_id, current_user) or get_agent_run(run_id)
    if not run or run.get("created_by") != _user_key(current_user) or run.get("tenant_id") != current_tenant_id(current_user):
        raise HTTPException(status_code=404, detail="Agent run not found")
    return {"data": _public_agent_run(run)}


async def _confirm_agent_run_for_user(
    run_id: str,
    body: AgentRunConfirmRequest,
    current_user: dict[str, Any],
    *,
    event_sink=None,
    on_executed=None,
) -> dict[str, Any]:
    await _load_effective_ai_settings()
    _raise_for_ai_decision(decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "qa"))
    if not body.confirmed:
        try:
            from app.services.ai.run_recovery import cancel_pending_run
            run = await cancel_pending_run(run_id, current_user) or cancel_agent_run(run_id, current_user)
        except ValueError as exc:
            status_code = 404 if "not found" in str(exc).lower() else 400
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        await _sync_persisted_agent_run_final_state(run_id, current_user, status="cancelled")
        _audit_ai_event(current_user, "agent_run_cancelled", {"run_id": run_id, "source": "confirm_endpoint"})
        if event_sink:
            await event_sink("run.cancelled", {"run_id": run_id, "status": "cancelled", "run": run})
        return _public_agent_run(run)

    if not body.confirmation_token:
        raise HTTPException(status_code=400, detail="Confirmation token is required")
    registry = await load_agent_registry(tenant_id=current_tenant_id(current_user))
    with use_agent_registry(registry):
        return await _confirm_registered_agent_run(run_id, body, current_user, event_sink=event_sink, on_executed=on_executed)


async def _confirm_registered_agent_run(run_id, body, current_user, *, event_sink=None, on_executed=None):
    if event_sink:
        await event_sink("pre.confirmation", {"run_id": run_id, "confirmed": True})
    from app.services.ai.run_recovery import claim_confirmation
    claimed = await claim_confirmation(run_id, body.confirmation_token, current_user)
    if claimed is not None:
        run, replay = claimed
        if replay:
            return _public_agent_run(run)
    else:
        # Non-persisted API runs still use the owner-bound in-process nonce.
        cached = get_agent_run(run_id)
        if cached and cached.get('created_by') == _user_key(current_user) and cached.get('tenant_id') == current_tenant_id(current_user):
            expected = extract_confirmation_payload(cached.get('items') or []).get('confirmation_token')
            if expected == body.confirmation_token and cached.get('status') in {'completed', 'failed'}:
                return _public_agent_run(cached)
        try:
            run = confirm_agent_run(run_id, body.confirmation_token, current_user)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    if event_sink:
        await event_sink(
            "assistant.note",
            {
                "run_id": run_id,
                "message": "确认已接收，继续执行已审核动作。",
                "action_count": len(run.get("actions") or []),
            },
        )
    run = await _execute_confirmed_agent_run(run, current_user, event_sink=event_sink)
    if not run.pop("_batch_finalized", False):
        await _sync_persisted_agent_run_final_state(run_id, current_user, status=str(run.get("status") or "completed"), run_state=run)
    if event_sink:
        await event_sink("post.confirmation", {"run_id": run_id, "status": run.get("status") or "completed"})
    _audit_ai_event(current_user, "agent_run_confirmed", {"run_id": run_id})
    if on_executed:
        on_executed()
    return _public_agent_run(run)


async def _confirmation_follow_up_request(run_id, body, current_user, run) -> AgentRequest | None:
    conversation_id = body.continue_conversation_id
    results = run.get("tool_results") or []
    if not conversation_id or run.get("status") != "completed" or not results:
        return None
    if any(result.get("status") != "completed" for result in results):
        return None

    tenant_id, user_key = current_tenant_id(current_user), _user_key(current_user)
    async with db_session() as session:
        conversation = await session.scalar(select(AIConversation).where(
            AIConversation.tenant_id == tenant_id, AIConversation.conversation_id == conversation_id,
            AIConversation.user_id == user_key, AIConversation.status == "active",
        ))
        if conversation is None:
            return None
        parent = await session.scalar(select(AIAgentRun).where(
            AIAgentRun.run_id == run_id, AIAgentRun.tenant_id == tenant_id,
            AIAgentRun.conversation_id == conversation_id,
        ))

    cached = get_agent_run(run_id) or {}
    cached_context = cached.get("context") or {}
    if (cached.get("tenant_id") != tenant_id or cached.get("created_by") != user_key
            or (cached_context.get("conversation_id") or cached_context.get("conversationId")) != conversation_id):
        cached, cached_context = {}, {}
    original_message = parent.input_message if parent else cached.get("message")
    if not original_message:
        return None

    scope_keys = ("route", "pageTitle", "scope", "applicationName", "form_id", "formId", "formCode",
                  "application_id", "surface", "document_id", "documentId", "documentTitle", "knowledgeMode",
                  "chatAttachments")
    metadata = conversation.metadata_json or {}
    context = {key: metadata[key] for key in scope_keys if key in metadata}
    context.update({key: cached_context[key] for key in scope_keys if key in cached_context})
    if body.continue_route and body.continue_route == cached_context.get("route"):
        context.update({key: cached_context[key] for key in ("pageControlsSupported", "designerContext", "componentPageContext")
                        if key in cached_context})
    context["conversation_id"] = conversation_id
    if body.follow_design_tools:
        context.update(followDesignTools=True, pageControlsSupported=True)
    if conversation.document_id:
        context.setdefault("document_id", conversation.document_id)
    # Keep the receipt identifiers and summary, without replaying action payloads or confirmation tokens.
    from app.services.ai.context_builder import trim_text
    receipts = [{"tool": result.get("tool"), "status": "completed", "result": trim_text(
        json.dumps(maybe_mask_sensitive_payload(result.get("result"), AI_SYSTEM_SETTINGS), ensure_ascii=False, default=str), 1800,
    )} for result in results]
    prior = (metadata.get(_CONFIRMATION_LINEAGE) or {}).get(run_id) or cached_context.get("confirmedExecution") or {}
    confirmed = {"run_id": run_id, "origin_run_id": prior.get("origin_run_id") or prior.get("run_id") or run_id,
                 "receipts": receipts}
    if prior:
        previous_receipts = list(prior.get("prior_receipts") or [])
        previous_receipts.extend({**receipt, "run_id": prior["run_id"]} for receipt in prior.get("receipts") or [])
        # Carry the first verified receipt and the most recent ones within the context budget.
        if len(previous_receipts) > 8:
            previous_receipts = [previous_receipts[0], *previous_receipts[-7:]]
        confirmed["prior_receipts"] = previous_receipts
    context["confirmedExecution"] = confirmed
    request = AgentRequest(message=original_message, page=cached.get("page") or conversation.page, context=context)
    request.mark_confirmation_follow_up()
    return request


def _saved_confirmation(row, user_key):
    if row is None or row.status != "completed":
        return None
    from app.services.ai.run_recovery import restore_run
    run = restore_run(row)
    results = run["tool_results"]
    if run["created_by"] != user_key or not results or any(item.get("status") != "completed" for item in results):
        return None
    return run


async def _latest_saved_confirmation(conversation_id, run_id, user):
    tenant_id, user_key = current_tenant_id(user), _user_key(user)
    async with db_session() as session:
        last_message = (select(AIMessage.message_id)
                        .where(AIMessage.conversation_id == conversation_id, AIMessage.tenant_id == tenant_id)
                        .order_by(AIMessage.id.desc()).limit(1).scalar_subquery())
        row = await session.scalar(select(AIAgentRun).join(
            AIConversation, AIConversation.conversation_id == AIAgentRun.conversation_id,
        ).where(
            AIAgentRun.run_id == run_id, AIAgentRun.tenant_id == tenant_id,
            AIAgentRun.conversation_id == conversation_id, AIAgentRun.assistant_message_id == last_message,
            AIConversation.tenant_id == tenant_id, AIConversation.user_id == user_key,
            AIConversation.status == "active",
        ))
        return _saved_confirmation(row, user_key)


@router.post('/page-actions/{action_id}/result')
async def receive_page_action_result(action_id: str, body: PageControlResult, request: Request, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    from app.services.ai.harness_runtime import BRIDGES
    for bridge in tuple(BRIDGES.values()):
        if bridge.user.get('tenant_id') != current_user.get('tenant_id') or _user_key(bridge.user) != _user_key(current_user):
            continue
        future = bridge.page_actions.get(action_id)
        if future is not None and not future.done():
            receipt = body.model_dump()
            if not body.ok and body.error_code:
                from app.core.request_diagnostics import mark_partial_failure
                mark_partial_failure(request, body.error_code, 1)
                receipt['error'] = f'{body.error or "布局操作失败"}（{body.error_code}）'
            future.set_result(receipt)
            return {'ok': True}
    raise HTTPException(404, '页面操作不存在或已结束')


@router.post("/agent-runs/{run_id}/configuration-review")
async def edit_ai_configuration_review(run_id: str, body: ConfigurationReviewEdit, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    await _load_effective_ai_settings()
    registry = await load_agent_registry(tenant_id=current_tenant_id(current_user))
    with use_agent_registry(registry):
        result = await revise_configuration(run_id, body, current_user, AI_SYSTEM_SETTINGS)
    _audit_ai_event(current_user, "agent_configuration_revised", {"run_id": run_id, "action_index": body.action_index})
    return result


@router.post("/agent-runs/{run_id}/record-review")
async def get_ai_record_review(run_id: str, body: RecordReviewRequest, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    await _load_effective_ai_settings()
    registry = await load_agent_registry(tenant_id=current_tenant_id(current_user))
    with use_agent_registry(registry):
        return await review_record_fields(run_id, body, current_user, AI_SYSTEM_SETTINGS)


@router.post("/agent-runs/{run_id}/record-review/revise")
async def revise_ai_record_review(run_id: str, body: RecordReviewEditRequest, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    await _load_effective_ai_settings()
    registry = await load_agent_registry(tenant_id=current_tenant_id(current_user))
    with use_agent_registry(registry):
        result = await revise_record_review(run_id, body, current_user, AI_SYSTEM_SETTINGS)
    _audit_ai_event(current_user, "agent_record_revised", {"run_id": run_id, "action_indexes": [edit.action_index for edit in body.edits]})
    return result


@router.post("/agent-runs/{run_id}/confirm")
async def confirm_ai_agent_run(run_id: str, body: AgentRunConfirmRequest, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    run = await _confirm_agent_run_for_user(run_id, body, current_user)
    return {"data": run, "ok": True}


@router.post("/agent-runs/{run_id}/confirm/stream")
async def confirm_ai_agent_run_stream(run_id: str, body: AgentRunConfirmRequest, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    stream = ConfirmationStream(body.confirmation_token)
    key = None
    if body.confirmed and body.continue_conversation_id:
        key = _confirmation_stream_key(current_user, body.continue_conversation_id, run_id)
        if existing := _ACTIVE_CONFIRMATIONS.get(key):
            if existing.confirmation_token != body.confirmation_token:
                raise HTTPException(404, "Agent run not found")
            return _confirmation_response(existing)

    async def execute():
        executed = False

        def mark_executed():
            nonlocal executed
            executed = True

        await stream.publish("run.accepted", {"status": "accepted", "run_id": run_id, "confirmed": body.confirmed})
        try:
            run = await _confirm_agent_run_for_user(
                run_id, body, current_user, event_sink=stream.publish, on_executed=mark_executed,
            )
        except HTTPException as exc:
            await stream.publish("run.failed", {"status": "failed", "detail": exc.detail, "status_code": exc.status_code})
            return
        except Exception as exc:  # noqa: BLE001 - stream should report failures as events
            await stream.publish("run.failed", {"status": "failed", "detail": str(exc)})
            return
        await stream.publish("run.completed", {"status": run.get("status") or "completed", "run_id": run_id, "run": _public_agent_run(run)})

        if executed and body.continue_conversation_id:
            await _run_confirmation_follow_up(stream, body, current_user, run)

    return _start_confirmation_stream(stream, key, execute)


def _start_confirmation_stream(stream, key, execute):
    if key is not None:
        _ACTIVE_CONFIRMATIONS[key] = stream
    operation_ip = current_audit_ip_address()

    async def run():
        # A confirmed operation can finish after the initiating HTTP connection closes.
        with bind_audit_ip_address(operation_ip):
            await execute()

    task = asyncio.create_task(run())
    _CONFIRMATION_TASKS.add(task)

    def finished(completed):
        stream.close()
        _CONFIRMATION_TASKS.discard(completed)
        if key is not None and _ACTIVE_CONFIRMATIONS.get(key) is stream:
            _ACTIVE_CONFIRMATIONS.pop(key)
        if not completed.cancelled():
            completed.exception()

    task.add_done_callback(finished)
    return _confirmation_response(stream)


async def _run_confirmation_follow_up(stream, body, user, run, *, request=None):
    try:
        request = request or await _confirmation_follow_up_request(run["run_id"], body, user, run)
        if request:
            stream.follow_up = asyncio.create_task(_publish_confirmation_follow_up(stream, request, user))
            await stream.follow_up
    except asyncio.CancelledError:
        await stream.publish("continuation.run.stopped", {"status": "stopped"})
    except Exception:  # The confirmed write already has its own receipt.
        await stream.publish("continuation.run.failed", {"status": "failed", "detail": "未能继续处理原请求。"})


async def _publish_confirmation_follow_up(stream, request, user):
    async with aclosing(_agent_events(request, user, assistant_only=True)) as events:
        async for event, data in events:
            if event:
                await stream.publish("continuation." + event, data)


def _confirmation_stream_key(user, conversation_id, run_id):
    return current_tenant_id(user), _user_key(user), conversation_id, run_id


def _confirmation_response(stream):
    return StreamingResponse(stream.frames(_sse), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/agent/conversations/{conversation_id}/confirmations/{run_id}/stream")
async def resume_ai_confirmation_stream(conversation_id: str, run_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    stream = _ACTIVE_CONFIRMATIONS.get(_confirmation_stream_key(current_user, conversation_id, run_id))
    if stream is None:
        raise HTTPException(404, "确认执行已结束")
    return _confirmation_response(stream)


@router.post("/agent/conversations/{conversation_id}/confirmations/{run_id}/continue")
async def continue_saved_ai_confirmation(conversation_id: str, run_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    key = _confirmation_stream_key(current_user, conversation_id, run_id)
    if existing := _ACTIVE_CONFIRMATIONS.get(key):
        return _confirmation_response(existing)
    run = await _latest_saved_confirmation(conversation_id, run_id, current_user)
    if existing := _ACTIVE_CONFIRMATIONS.get(key):
        return _confirmation_response(existing)
    if run is None:
        raise HTTPException(404, "没有待续接的确认回执")
    stream = ConfirmationStream(None)

    async def execute():
        # The original confirmation may have completed while this request was reading history.
        current = await _latest_saved_confirmation(conversation_id, run_id, current_user)
        if current:
            body = AgentRunConfirmRequest(continue_conversation_id=conversation_id)
            await _run_confirmation_follow_up(stream, body, current_user, current)

    return _start_confirmation_stream(stream, key, execute)


def _owned_cached_conversation_run(record, user, conversation_id):
    context = record.get("context") or {}
    return (record.get("tenant_id") == current_tenant_id(user)
            and record.get("created_by") == _user_key(user)
            and (context.get("conversation_id") or context.get("conversationId")) == conversation_id)


def _record_native_form_draft_continuation_in_cache(body, user, run_id):
    context = body.context or {}
    confirmed = context.get("confirmedExecution") or {}
    draft_id = confirmed.get("native_designer_draft")
    if draft_id and run_id:
        original = get_agent_run(confirmed.get("run_id")) or {}
        if _owned_cached_conversation_run(original, user, context.get("conversation_id")):
            original.setdefault("native_form_draft_continuations", {})[draft_id] = run_id


async def _verified_native_form_continuation(conversation_id, draft_id, user):
    tenant_id, user_key = current_tenant_id(user), _user_key(user)
    async with db_session() as session:
        conversation = await session.scalar(select(AIConversation).where(
            AIConversation.tenant_id == tenant_id, AIConversation.conversation_id == conversation_id,
            AIConversation.user_id == user_key, AIConversation.status == "active",
        ))
        if conversation is None:
            raise HTTPException(404, "没有找到此会话中已复核的表单草稿")
        stored_bindings = (conversation.metadata_json or {}).get(_NATIVE_FORM_DRAFTS) or {}
        binding = stored_bindings.get(draft_id) or {}
        if not audit_enabled(AI_SYSTEM_SETTINGS):
            cached_bindings = dict(stored_bindings)
            for record in AGENT_RUNS.values():
                if _owned_cached_conversation_run(record, user, conversation_id):
                    _merge_native_form_draft_state(cached_bindings, record["run_id"], record.get("items") or [])
            # Cached edits may revoke a stored review when history is disabled.
            binding = cached_bindings.get(draft_id) or {}
        if not binding.get("review_run_id"):
            raise HTTPException(404, "没有找到此会话中已复核的表单草稿")

        origin_run_id = binding["origin_run_id"]
        origin = await session.scalar(select(AIAgentRun).where(
            AIAgentRun.run_id == origin_run_id, AIAgentRun.tenant_id == tenant_id,
            AIAgentRun.conversation_id == conversation_id,
        ))
        cached = get_agent_run(origin_run_id) or {}
        if not _owned_cached_conversation_run(cached, user, conversation_id):
            cached = {}
        original_message = origin.input_message if origin else cached.get("message")
        if not original_message:
            raise HTTPException(404, "没有找到表单草稿对应的原请求")

        owner_id = current_user_id(user)
        form = await session.scalar(select(Form).where(
            Form.tenant_id == tenant_id, Form.owner_id == owner_id, Form.code == binding["form_code"],
            Form.config["_designerDraftReceipt"]["id"].as_string() == draft_id,
        )) if owner_id is not None else None
        stored_receipt = (form.config or {}).get("_designerDraftReceipt") if form is not None else None
        application_id = binding.get("application_id")
        application_binding = None
        if form is not None and application_id:
            application_binding = await session.scalar(select(ApplicationForm.id).where(
                ApplicationForm.tenant_id == tenant_id, ApplicationForm.form_id == form.id,
                ApplicationForm.application_id == application_id,
            ))
        if (not stored_receipt or not re.fullmatch(r"[a-f0-9]{64}", str(stored_receipt.get("digest") or ""))
                or (application_id and application_binding is None)):
            raise coded_error(409, "AI_NATIVE_FORM_SAVE_RECEIPT_MISSING", "尚未找到表单草稿的已保存回执，请核对设计器保存结果。")

        receipt = {
            "form_id": form.id, "form_code": form.code, "form_name": form.name,
            "application_id": application_id, "draft_id": draft_id, "saved": True,
            "published": form.status == "published",
        }
        request = AgentRequest(message=original_message, page=conversation.page, context={
            "conversation_id": conversation_id, "followDesignTools": True, "pageControlsSupported": True,
            "form_id": form.id, "formCode": form.code, "application_id": application_id,
            "confirmedExecution": {
                "run_id": origin_run_id,
                "native_designer_draft": draft_id,
                "receipts": [{"tool": "forms.create_form_definition", "status": "completed", "result": receipt}],
            },
        })
        request.mark_confirmation_follow_up()
        continued_run_id = binding.get("continued_run_id") or (cached.get("native_form_draft_continuations") or {}).get(draft_id)
        return origin_run_id, continued_run_id, receipt, request


@router.post("/agent/conversations/{conversation_id}/designer-drafts/{draft_id}/continue")
async def continue_saved_native_form_draft(conversation_id: str, draft_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    await _load_effective_ai_settings()
    _raise_for_ai_decision(decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "qa"))
    if not re.fullmatch(r"[a-f0-9]{32}", draft_id):
        raise HTTPException(404, "没有找到此会话中已复核的表单草稿")
    run_id, continuation_run_id, receipt, request = await _verified_native_form_continuation(
        conversation_id, draft_id, current_user,
    )
    key = _confirmation_stream_key(current_user, conversation_id, run_id)
    stream_token = f"native-draft:{draft_id}"
    if existing := _ACTIVE_CONFIRMATIONS.get(key):
        if existing.confirmation_token != stream_token:
            raise HTTPException(409, "此请求正在处理其他确认，请稍后再继续。")
        return _confirmation_response(existing)
    stream = ConfirmationStream(stream_token)

    async def execute():
        previous_run_id = continuation_run_id
        if previous_run_id is None and audit_enabled(AI_SYSTEM_SETTINGS):
            # A previous stream can finish while this request verifies the form receipt.
            async with db_session() as session:
                metadata = await session.scalar(select(AIConversation.metadata_json).where(
                    AIConversation.tenant_id == current_tenant_id(current_user),
                    AIConversation.conversation_id == conversation_id,
                    AIConversation.user_id == _user_key(current_user),
                ))
            binding = ((metadata or {}).get(_NATIVE_FORM_DRAFTS) or {}).get(draft_id) or {}
            previous_run_id = binding.get("continued_run_id")
        await stream.publish("run.completed", {
            "run_id": run_id, "status": "completed", "result": receipt,
            "already_continued": previous_run_id is not None,
        })
        if previous_run_id is None:
            await _run_confirmation_follow_up(stream, None, current_user, {"run_id": run_id}, request=request)

    return _start_confirmation_stream(stream, key, execute)


@router.post("/agent/conversations/{conversation_id}/confirmations/{run_id}/stop")
async def stop_ai_confirmation_follow_up(conversation_id: str, run_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    stream = _ACTIVE_CONFIRMATIONS.get(_confirmation_stream_key(current_user, conversation_id, run_id))
    if stream and stream.follow_up and not stream.follow_up.done():
        stream.follow_up.cancel()
    return {"ok": True}


@router.post("/agent-runs/{run_id}/cancel")
async def cancel_ai_agent_run(run_id: str, user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    try:
        from app.services.ai.run_recovery import cancel_pending_run
        run = await cancel_pending_run(run_id, current_user) or cancel_agent_run(run_id, current_user)
    except ValueError as exc:
        status_code = 404 if "not found" in str(exc).lower() else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    await _sync_persisted_agent_run_final_state(run_id, current_user, status="cancelled")
    for action in run.get("actions") or []:
        payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}
        await _update_ai_draft_status(
            draft_id=str(payload.get("_source_draft_id") or payload.get("_resume_draft_id") or ""),
            current_user=current_user,
            status="cancelled",
            metadata={"cancelled_run_id": run_id},
        )
    _audit_ai_event(current_user, "agent_run_cancelled", {"run_id": run_id})
    return {"data": _public_agent_run(run), "ok": True}


@router.post("/drafts/save")
async def save_ai_draft(body: DraftSaveRequest, user: dict = Depends(get_current_user)):
    """Save a confirmed AI-generated draft without submitting workflow."""
    current_user = await _normalize_user(user)
    action_stub = {
        "type": "skill_result",
        "skill": body.skill,
        "title": body.skill,
        "mode": "draft",
        "risk_level": "medium",
        "requires_confirmation": True,
        "payload": body.payload,
        "evidence": body.evidence,
    }
    from app.services.ai.schemas import SkillAction

    registry = await load_agent_registry(tenant_id=current_tenant_id(current_user))
    with use_agent_registry(registry):
        decision = decide_skill_permission(current_user, AI_SYSTEM_SETTINGS, SkillAction(**action_stub), capability="save_draft")
    _raise_for_ai_decision(decision)
    confirmation_token = body.confirmation.get("confirmation_token")
    if confirmation_token:
        try:
            consume_confirmation_token(str(confirmation_token), user=current_user)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif not body.confirmation.get("confirmed"):
        raise HTTPException(status_code=400, detail="User confirmation is required before saving AI draft")
    record = await _persist_ai_draft(
        current_user,
        skill=body.skill,
        payload=body.payload,
        evidence=body.evidence,
        source="manual_save",
    )
    _audit_ai_event(current_user, "draft_saved", {"draft_id": record["draft_id"], "skill": body.skill, "persisted": record.get("persisted")})
    return {"ok": True, "data": record}


@router.get("/drafts")
async def list_ai_drafts(limit: int = Query(30, ge=1, le=100), user: dict = Depends(get_current_user)):
    current_user = await _normalize_user(user)
    decision = decide_ai_permission(current_user, AI_SYSTEM_SETTINGS, "save_draft", risk_level="low")
    _raise_for_ai_decision(decision)
    tenant_id = current_tenant_id(current_user)
    user_key = _user_key(current_user)
    try:
        async with db_session() as session:
            rows = (
                await session.execute(
                    select(AIDraft)
                    .where(AIDraft.tenant_id == tenant_id, AIDraft.created_by == user_key)
                    .order_by(desc(AIDraft.id))
                    .limit(limit)
                )
            ).scalars().all()
            return {
                "ok": True,
                "data": [
                    {
                        "id": row.id,
                        "draft_id": row.draft_id,
                        "status": row.status,
                        "skill": row.skill,
                        "payload": row.payload or {},
                        "evidence": row.evidence or [],
                        "source": row.source,
                        "run_id": row.run_id,
                        "created_by": row.created_by,
                        "created_at": _now_iso(row.created_at),
                        "persisted": True,
                    }
                    for row in rows
                ],
            }
    except SQLAlchemyError as exc:
        raise database_unavailable("AI draft storage is unavailable") from exc


async def _test_provider_config(provider_config: AIProviderConfig) -> dict[str, Any]:
    provider = get_provider(provider_config)
    try:
        result = await provider.chat(
            [ChatMessage(role="user", content="ping")],
            ChatOptions(model=provider_config.chat_model, max_tokens=32),
        )
        return {"ok": True, "provider": result.provider, "model": result.model, "message": "Provider configuration accepted"}
    except ProviderConfigurationError as exc:
        return {"ok": False, "provider": provider_config.provider, "message": str(exc)}


@router.post("/provider/test")
async def test_provider(body: ProviderTestRequest, user: dict = Depends(require_platform_admin)):
    """Validate provider configuration without persisting secrets."""
    return await _test_provider_config(body.provider_config)


@router.get("/settings/harness-update")
async def check_harness_updates(user: dict = Depends(require_admin)):
    from app.services.ai.harness_updates import check_harness_update
    try:
        return await check_harness_update()
    except Exception as exc:
        raise coded_error(502, "AI_HARNESS_UPDATE_FAILED", "DSH 更新检查失败，请稍后重试或检查服务器到 PyPI 的网络连接") from exc


@router.get("/settings")
async def get_ai_settings(user: dict = Depends(require_admin)):
    """Return backend-owned AI system settings with secret values masked."""
    current_tenant_id(user)
    await _load_effective_ai_settings()
    return {"data": _mask_settings(AI_SYSTEM_SETTINGS), "runtime": runtime_status(AI_SYSTEM_SETTINGS)}


@router.post("/settings/effective")
async def preview_effective_ai_settings(body: AISettingsRequest, user: dict = Depends(require_admin)):
    """Preview the same projection as DSH execution, without returning any secrets."""
    current_tenant_id(user)
    await _load_effective_ai_settings()
    try:
        candidate = merge_ai_settings(body.settings)
        from app.services.ai.harness_parameters import effective_harness_parameters
        return {"routes": [effective_harness_parameters(candidate, purpose) for purpose in ('chat', 'reasoning', 'document')],
                "runtime": {key: value for key, value in runtime_status(candidate).items() if key in {'sdkVersion', 'runtimeVersion', 'engine'}}}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/settings")
async def update_ai_settings(body: AISettingsRequest, user: dict = Depends(require_platform_admin)):
    """Update the shared AI system settings for the platform."""
    from app.services.ai.credential_store import CredentialStoreError

    try:
        await save_persisted_ai_settings(body.settings, updated_by=str(current_user_id(user) or user.get("sub") or "admin"))
    except CredentialStoreError as exc:
        raise coded_error(503, "AI_CREDENTIAL_STORE_UNAVAILABLE", str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise database_unavailable("AI 设置未保存，数据库暂不可用") from exc
    return {"data": _mask_settings(AI_SYSTEM_SETTINGS), "runtime": runtime_status(AI_SYSTEM_SETTINGS), "ok": True}



async def _test_catalog_settings(candidate: dict, target: dict, user: dict):
    from copy import deepcopy
    from app.services.ai.harness_runtime import run_sdk
    from app.services.ai.model_catalog import resolve_model_settings
    purposes = [target['purpose']] if target.get('purpose') else ['chat', 'reasoning']
    if target.get('serviceId'):
        service = next((item for item in candidate['modelServices'] if item['id'] == target['serviceId']), None)
        if not service:
            raise ValueError('模型服务不存在')
        mid = target.get('modelId') or service['models'][0]['id']
        if not any(item['id'] == mid for item in service['models']):
            raise ValueError('模型不存在')
        candidate = deepcopy(candidate)
        candidate['modelAssignments']['chat'] = {'serviceId': service['id'], 'modelId': mid}
        purposes = ['chat']
    if any(p not in {'chat', 'reasoning', 'document'} for p in purposes):
        raise ValueError('不支持的测试用途')
    checked = []
    try:
        for purpose in purposes:
            effective = resolve_model_settings(candidate, purpose)
            config = _settings_to_provider_config(effective)
            if purpose == 'document' and config.vision_model == 'disabled':
                return {'ok': False, 'message': '文档视觉增强尚未启用'}
            if not config.api_key:
                return {'ok': False, 'message': f'{purpose} 用途的服务未配置 API Key'}
            if purpose == 'document':
                import base64
                from app.services.ai.ocr_service import vision_extract_markdown
                pixel = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGP8//8/AymAiSTVoxpGNQwpDQBVbQMdPVIhQwAAAABJRU5ErkJggg==')
                result = await asyncio.to_thread(vision_extract_markdown, 'connection-test.png', pixel, settings_data=effective)
                if not result or not result.get('markdown'):
                    raise ValueError('视觉模型未返回有效响应')
            else:
                result = await run_sdk(candidate, user, '连接测试：只回复 OK，不调用工具。', 'test-' + uuid.uuid4().hex, purpose=purpose)
                if result.finish_reason not in {'completed', 'stop', None} or not result.final_response.strip():
                    raise ValueError('模型未正常完成回答')
            checked.append({'purpose': purpose, 'model': config.chat_model, 'baseUrl': config.base_url})
        return {'ok': True, 'message': '当前草稿测试通过：' + '；'.join(f"{item['purpose']} → {item['baseUrl']} / {item['model']}" for item in checked), 'routes': checked, 'engine': 'deepseek-harness'}
    except Exception as exc:
        detail = str(exc)
        for service in candidate.get('modelServices', []):
            if service.get('apiKey'):
                detail = detail.replace(service['apiKey'], '[REDACTED_SECRET]')
        from app.services.ai.settings import mask_sensitive_text
        return {'ok': False, 'message': mask_sensitive_text(detail)[:600], 'routes': checked}


@router.post("/settings/test")
async def test_saved_ai_settings(body: AISettingsRequest | None = None, user: dict = Depends(require_platform_admin)):
    """Test saved or draft settings with the platform model services."""
    await _load_effective_ai_settings()
    try:
        supplied = dict(body.settings) if body else {}
        target = supplied.pop('_testTarget', None) or {}
        if not isinstance(target, dict):
            raise ValueError('测试目标必须是对象')
        candidate = merge_ai_settings(supplied) if body else AI_SYSTEM_SETTINGS
        if 'modelServices' in candidate:
            return await _test_catalog_settings(candidate, target, user)
        provider_config = _settings_to_provider_config(candidate)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    from app.services.ai.harness_runtime import run_sdk
    if not provider_config.api_key:
        return {"ok": False, "message": "未配置 API Key", "engine": "deepseek-harness", "provider": provider_config.provider}
    checked_models = []
    try:
        for model in dict.fromkeys([provider_config.chat_model, provider_config.reasoning_model or provider_config.chat_model]):
            result = await run_sdk(candidate, user, "连接测试：只回复 OK，不调用工具。", "test-" + uuid.uuid4().hex, model=model)
            if result.finish_reason not in {"completed", "stop", None} or not result.final_response.strip():
                return {"ok": False, "message": f"模型 {model} 未正常完成回答", "engine": "deepseek-harness", "provider": provider_config.provider, "models": checked_models}
            checked_models.append(model)
        return {"ok": True, "message": "官方 Harness 与对话 / 推理模型连接测试通过", "engine": "deepseek-harness", "provider": provider_config.provider, "model": provider_config.chat_model, "models": checked_models}
    except Exception as exc:
        from app.services.ai.settings import mask_sensitive_text
        detail = str(exc).replace(provider_config.api_key, "[REDACTED_SECRET]")
        return {"ok": False, "message": mask_sensitive_text(detail)[:600], "engine": "deepseek-harness", "provider": provider_config.provider, "models": checked_models}



@router.post("/settings/models")
async def query_provider_model_catalog(body: AIModelCatalogRequest, user: dict = Depends(require_platform_admin)):
    """Preview the selected service's models without saving settings."""
    service = body.service
    if service.apiKey and service.apiKey.get_secret_value().strip() == MASKED_API_KEY:
        await _load_effective_ai_settings()
    try:
        models = await fetch_provider_models(service, AI_SYSTEM_SETTINGS)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"data": {"models": models}}


@router.get("/agent-registry")
async def get_agent_registry(user: dict = Depends(require_admin)):
    """Return the active database-backed Agent skill/tool registry."""
    tenant_id = current_tenant_id(user)
    try:
        registry = await load_agent_registry(include_disabled=True, tenant_id=tenant_id)
    except AgentRegistryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "data": registry}


@router.get("/agent-registry/skill-instructions/{name}")
async def get_registry_skill_instructions(name: str, user: dict = Depends(require_admin)):
    current_tenant_id(user)
    source = bundled_skill_source(name)
    if source is None:
        return {"data": {"instructions": None, "source_markdown": None, "package_name": None, "version": None}}
    metadata, instructions = split_skill_markdown(source)
    return {"data": {
        "instructions": instructions, "source_markdown": source,
        "package_name": metadata["name"], "version": metadata.get("metadata", {}).get("version"),
    }}


@router.post("/agent-registry/parse-skill")
async def parse_registry_skill(body: SkillMarkdownRequest, user: dict = Depends(require_admin)):
    current_tenant_id(user)
    try:
        return {"data": parse_skill_markdown(body.markdown)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/agent-registry/seed")
async def seed_agent_registry(user: dict = Depends(require_admin)):
    """Explicitly import the bundled Agent registry seed into the database."""
    tenant_id = current_tenant_id(user)
    try:
        registry = await seed_agent_registry_from_files(
            updated_by=str(current_user_id(user) or user["sub"]), tenant_id=tenant_id,
        )
    except AgentRegistryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "data": registry}


@router.put("/agent-registry")
async def update_agent_registry(body: AIAgentRegistryRequest, user: dict = Depends(require_admin)):
    """Validate and immediately activate Agent skill/tool registry changes."""
    tenant_id = current_tenant_id(user)
    try:
        registry = await save_agent_registry_payload(
            body.model_dump(),
            updated_by=str(current_user_id(user) or user["sub"]),
            tenant_id=tenant_id,
        )
    except AgentRegistryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "data": registry}


@router.get("/audit")
async def list_ai_audit_logs(limit: int = Query(100, ge=1, le=100), user: dict = Depends(require_admin)):
    return {"data": await list_query_audits(current_tenant_id(user), limit)}


@router.get("/sessions")
async def list_sessions(
    limit: int = Query(20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    """Conversation history backed by persisted agent conversations."""
    current_user = await _normalize_user(user)
    tenant_id = current_tenant_id(current_user)
    user_key = _user_key(current_user)
    try:
        async with db_session() as session:
            rows = (
                await session.execute(
                    select(AIConversation)
                    .where(AIConversation.tenant_id == tenant_id, AIConversation.user_id == user_key)
                    .order_by(desc(AIConversation.updated_at))
                    .limit(limit)
                )
            ).scalars().all()
    except SQLAlchemyError as exc:
        raise database_unavailable("AI conversation storage is unavailable") from exc
    return {
        "data": [
            {
                "id": row.conversation_id,
                "last_message": row.last_message,
                "timestamp": _now_iso(row.updated_at),
                "message_count": row.message_count,
            }
            for row in rows
        ]
    }


@router.post("/analyze")
async def smart_analyze(body: AnalyzeRequest, user: dict = Depends(get_current_user)):
    """Legacy analysis endpoint: no static demo insight fallback."""
    result = await _run_agent_for_user(AgentRequest(message=body.query, context={"entity_type": body.entity_type, "entity_id": body.entity_id}), await _normalize_user(user))
    return {"query": body.query, "analysis_type": "agent", "response": result.answer, "evidence": result.evidence, "timestamp": datetime.now(timezone.utc).isoformat()}
