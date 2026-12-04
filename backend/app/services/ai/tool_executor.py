"""Confirmed Agent tool execution dispatcher."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from functools import partial
from typing import Any, Awaitable, Callable

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import bind_audit_session
from app.core.db import db_session
from app.core.error_catalog import ERROR_CODE
from app.core.logging import get_logger
from app.core.production_errors import coded_error

from .agent_items import tool_result_item
from .dynamic_record_drafts import create_dynamic_record_draft_from_agent
from .form_analysis import analyze_form_records
from .form_record_tools import get_form_record
from .low_code_tools import execute_add_form_field, execute_create_form_definition
from .menu_admin_tools import MENU_REQUESTS, execute_menu_tool
from .skills import get_skill
from .settings import settings_snapshot
from .tool_envelope import tool_execution_envelope


PersistDraft = Callable[..., Awaitable[dict[str, Any]]]
UpdateDraftStatus = Callable[..., Awaitable[None]]
AuditEvent = Callable[[dict[str, Any], str, dict[str, Any]], Any]
AgentEventSink = Callable[[str, dict[str, Any]], Awaitable[None]]
FinalizeBatch = Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]
logger = get_logger(__name__)


class _RollbackConfirmationBatch(Exception):
    pass


class AgentToolExecutor:
    async def execute_confirmed_run(
        self,
        run: dict[str, Any],
        *,
        current_user: dict[str, Any],
        persist_ai_draft: PersistDraft,
        update_ai_draft_status: UpdateDraftStatus,
        audit_ai_event: AuditEvent | None,
        event_sink: AgentEventSink | None = None,
        settings: dict[str, Any] | None = None,
        finalize_batch: FinalizeBatch | None = None,
    ) -> dict[str, Any]:
        if run.get("status") != "confirmed":
            return run

        async def execute(events, audit, *, session=None, menu_validations=None):
            return await self._execute_actions(
                run, current_user=current_user, settings=settings,
                persist_ai_draft=persist_ai_draft, update_ai_draft_status=update_ai_draft_status,
                event_sink=events, audit_ai_event=audit, session=session, menu_validations=menu_validations,
            )

        if len(run.get("actions") or []) > 1:
            return await self._execute_batch(run, current_user, execute, event_sink, audit_ai_event, finalize_batch, settings)
        return await execute(event_sink, audit_ai_event)

    async def _execute_actions(
        self, run, *, current_user, settings, persist_ai_draft, update_ai_draft_status,
        event_sink, audit_ai_event, session=None, menu_validations=None,
    ):
        results: list[dict[str, Any]] = []
        safety_policy = (settings or {}).get("safetyPolicy") or {}
        timeout_seconds = max(1, min(int(safety_policy.get("toolTimeoutSeconds") or 30), 600))
        for index, action in enumerate(run.get("actions") or []):
            skill = action.get("skill")
            payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}
            source_draft_id = str(payload.get("_source_draft_id") or payload.get("_resume_draft_id") or "")
            try:
                result_item = await tool_execution_envelope.execute_callable(
                    tool_name=self._tool_for_skill(str(skill or ""), payload),
                    skill_name=str(skill or ""),
                    payload=payload,
                    current_user=current_user,
                    settings=settings,
                    event_sink=event_sink,
                    audit_ai_event=audit_ai_event,
                    run_id=str(run.get("run_id") or ""),
                    callback=lambda payload_override=None, skill=str(skill or ""), payload=payload, evidence=action.get("evidence") or [], source_draft_id=source_draft_id, action_index=index: self._execute_action(
                        skill=str(skill or ""),
                        payload=payload_override if isinstance(payload_override, dict) else payload,
                        evidence=evidence,
                        run=run,
                        current_user=current_user,
                        persist_ai_draft=persist_ai_draft,
                        update_ai_draft_status=update_ai_draft_status,
                        audit_ai_event=audit_ai_event,
                        source_draft_id=source_draft_id,
                        execution_key=str(action_index),
                        session=session,
                        menu_validation=(menu_validations or {}).get(action_index),
                    ),
                )
            except asyncio.TimeoutError:
                result_item = {
                    "skill": skill,
                    "tool": self._tool_for_skill(str(skill or ""), payload),
                    "status": "failed",
                    "error": f"Tool execution exceeded {timeout_seconds} seconds",
                }
                if audit_ai_event:
                    audit_ai_event(
                        current_user,
                        "agent_tool_timeout",
                        {"skill": skill, "tool": result_item["tool"], "timeout_seconds": timeout_seconds},
                    )
            results.append(result_item)
            run.setdefault("items", []).extend(
                item for item in (result_item.get("items") or [result_item.get("item")]) if isinstance(item, dict) and item
            )
            if result_item.get("status") == "failed":
                break

        run["tool_results"] = results
        if any(item.get("status") == "failed" for item in results):
            run["status"] = "failed"
        elif any(item.get("status") == "completed" for item in results):
            run["status"] = "completed"
        return run

    async def _execute_batch(self, run, current_user, execute, event_sink, audit_ai_event, finalize_batch, settings):
        from .tool_handlers import transactional_handler_key

        pending = [
            (str(action.get("skill") or ""), action["payload"] if isinstance(action.get("payload"), dict) else {})
            for action in run["actions"]
        ]
        original_items = len(run.get("items") or [])
        buffered_events = []
        buffered_audit = []
        menu_validations = {}
        handler_keys = [
            transactional_handler_key(tool) if (tool := payload.get("_harness_tool")) else None
            for _, payload in pending
        ]
        timeout_seconds = max(1, min(int(((settings or {}).get('safetyPolicy') or {}).get('toolTimeoutSeconds') or 30), 600))
        failed_index = 0
        committed = False

        async def buffer_event(event, item):
            buffered_events.append((event, item))

        def buffer_audit(*args):
            buffered_audit.append(args)

        try:
            for failed_index, (_, payload) in enumerate(pending):
                if payload.get("_harness_tool") and handler_keys[failed_index] is None:
                    raise coded_error(
                        409, "AI_CONFIRMATION_BATCH_UNSUPPORTED",
                        "这张确认卡包含无法一起提交的操作，请分别生成确认卡",
                    )

            async with db_session() as owner:
                try:
                    async with owner.begin():
                        connection = await owner.connection()
                        if connection.dialect.name == "sqlite":
                            # sqlite3 legacy transaction mode does not begin on SELECT.
                            await connection.exec_driver_sql("BEGIN IMMEDIATE")
                        async with AsyncSession(bind=connection, join_transaction_mode="rollback_only", expire_on_commit=False) as session:
                            for failed_index, (_, payload) in enumerate(pending):
                                operation = handler_keys[failed_index]
                                if operation in MENU_REQUESTS:
                                    async with asyncio.timeout(timeout_seconds):
                                        validated = await execute_menu_tool(
                                            operation, session, user=current_user,
                                            payload=self._harness_arguments(operation, payload), validate_only=True,
                                        )
                                    menu_validations[failed_index] = (operation, validated)
                            with bind_audit_session(session):
                                await execute(
                                    buffer_event if event_sink else None, buffer_audit if audit_ai_event else None,
                                    session=session, menu_validations=menu_validations,
                                )
                            if run["status"] != "completed" or not connection.in_transaction():
                                raise _RollbackConfirmationBatch
                            await session.flush()
                        if finalize_batch:
                            await finalize_batch(owner, run)
                except _RollbackConfirmationBatch:
                    pass
                else:
                    committed = True
        except Exception as exc:
            if committed:
                raise
            # All fallback receipts are produced after the transaction is closed.
            existing = run.get("tool_results") or []
            if len(existing) == len(pending):
                failed_index = len(existing) - 1
            status_code = exc.status_code if isinstance(exc, HTTPException) else None
            code = (exc.headers or {}).get(ERROR_CODE) if isinstance(exc, HTTPException) else None
            if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
                code = code or exc.detail.get("code")
            if status_code == 409:
                code = code or "HTTP_409"
            if isinstance(exc, SQLAlchemyError):
                error = "数据库未能提交这批操作"
                code = "DATABASE_UNAVAILABLE"
            elif isinstance(exc, TimeoutError):
                error = "确认操作校验超时"
            elif isinstance(exc, ValueError):
                error = "确认操作的输入无效"
            elif isinstance(exc, HTTPException):
                error = str(exc)
            else:
                logger.exception("Confirmation batch failed before commit: %s", run.get("run_id"))
                error = "批量确认执行失败"
                code = "HTTP_500"
            tool = pending[failed_index][1].get("_harness_tool") or self._tool_for_skill(*pending[failed_index])
            run["tool_results"] = [*existing[:failed_index], {
                "tool": tool, "status": "failed", "error": error, "error_code": code,
                "action_index": failed_index,
            }]

        if committed:
            if finalize_batch:
                run["_batch_finalized"] = True
            if audit_ai_event:
                for entry in buffered_audit:
                    audit_ai_event(*entry)
            if event_sink:
                for event, item in buffered_events:
                    await event_sink(event, item)
            return run

        # Discard provisional success events and results, including generated IDs.
        # Every saved and streamed receipt below now reflects the rollback.
        run["items"] = (run.get("items") or [])[:original_items]
        attempted = run.get("tool_results") or []
        by_index = {result.get("action_index", index): result for index, result in enumerate(attempted)}
        if not any(result.get("status") == "failed" for result in attempted):
            by_index[failed_index] = {"status": "failed", "error": "数据库未能提交这批操作"}
        results = []
        for index, (skill, payload) in enumerate(pending):
            result = by_index.get(index)
            tool = payload.get("_harness_tool") or self._tool_for_skill(skill, payload)
            if result and result.get("status") == "failed":
                status = "failed"
                detail = f"整批操作未提交。{result.get('error') or '该操作执行失败'}"
            elif result and result.get("status") == "completed":
                status, detail = "rolled_back", "该操作已回滚"
            else:
                status, detail = "skipped", "该操作未执行"
            item = tool_result_item(
                tool=tool, skill=skill, run_id=run.get("run_id"), status=status, output={},
                error=detail if status == "failed" else None,
            )
            item["summary"] = detail
            receipt = {"skill": skill, "tool": tool, "status": status, "item": item}
            if status == "failed":
                receipt["error"] = detail
                if (code := result.get("error_code")):
                    receipt["error_code"] = code
                    item["metadata"]["error_code"] = code
            results.append(receipt)
            run["items"].append(item)
            if event_sink:
                await event_sink("item.updated", item)
        run["tool_results"] = results
        run["status"] = "failed"
        if audit_ai_event:
            audit_ai_event(current_user, "agent_confirmation_batch_rolled_back", {"run_id": run.get("run_id"), "results": results})
        return run

    @staticmethod
    def _tool_for_skill(skill: str, payload: dict[str, Any]) -> str:
        contract = payload.get("_contract") if isinstance(payload.get("_contract"), dict) else {}
        if contract.get("tool"):
            return str(contract["tool"])
        skill_def = get_skill(skill)
        if skill_def and skill_def.default_tool:
            return skill_def.default_tool
        return "ai.drafts.save"

    @staticmethod
    def _summarize_result(result: Any) -> str:
        if not isinstance(result, dict):
            return ""
        route_path = result.get("route_path")
        if route_path:
            return f"route_path={route_path}"
        record_id = result.get("record_id")
        form_code = result.get("form_code")
        if record_id is not None and form_code:
            return f"{form_code} record_id={record_id}"
        draft_id = result.get("draft_id")
        if draft_id:
            return f"draft_id={draft_id}"
        return ""

    @staticmethod
    def _harness_arguments(harness_tool: str, payload: dict[str, Any]) -> dict[str, Any]:
        arguments = {k: v for k, v in payload.items() if not k.startswith('_')}
        from .application_menu_registry import SNAPSHOT_FIELDS
        from .component_page_tools import PAGE_WRITE_REQUESTS
        from .workflow_design_tools import SNAPSHOT_FIELD as WORKFLOW_SNAPSHOT, WRITE_TOOLS as WORKFLOW_WRITES
        snapshot_field = SNAPSHOT_FIELDS.get(harness_tool)
        if harness_tool in PAGE_WRITE_REQUESTS:
            snapshot_field = "_page_snapshot"
        if harness_tool in WORKFLOW_WRITES:
            snapshot_field = WORKFLOW_SNAPSHOT
        if snapshot_field:
            snapshot = payload.get(snapshot_field)
            if not isinstance(snapshot, str) or not snapshot:
                raise HTTPException(409, "缺少操作的确认快照，请重新发起操作")
            arguments[snapshot_field] = snapshot
        return arguments

    async def _execute_action(
        self,
        *,
        skill: str,
        payload: dict[str, Any],
        evidence: list[dict[str, Any]],
        run: dict[str, Any],
        current_user: dict[str, Any],
        persist_ai_draft: PersistDraft,
        update_ai_draft_status: UpdateDraftStatus,
        audit_ai_event: AuditEvent | None,
        source_draft_id: str,
        execution_key: str = '0',
        session: AsyncSession | None = None,
        menu_validation=None,
    ) -> dict[str, Any]:
        if session is not None:
            persist_ai_draft = partial(persist_ai_draft, session=session)
            update_ai_draft_status = partial(update_ai_draft_status, session=session)
        harness_tool = payload.get("_harness_tool")
        if harness_tool:
            from .tool_handlers import dispatch_tool_handler
            arguments = self._harness_arguments(menu_validation[0] if menu_validation else harness_tool, payload)
            if harness_tool in {'forms.create_form_definition', 'forms.update_record', 'forms.create_dynamic_record_draft'}:
                arguments['_execution_run_id'] = run.get('run_id')
                arguments['_execution_action_key'] = execution_key
            if menu_validation is not None:
                operation, validated = menu_validation
                result = await execute_menu_tool(
                    operation, session, user=current_user, payload=arguments,
                    snapshot_validated=validated, defer_commit=True,
                )
            else:
                options = {"session": session} if session is not None else {}
                result = await dispatch_tool_handler(
                    str(harness_tool), arguments, current_user=current_user, settings=settings_snapshot(), **options,
                )
            failed = result.get("status") in {"not_implemented", "failed", "error", "blocked", "validation_failed", "timeout"}
            return {"tool": harness_tool, "status": "failed" if failed else "completed", "result": result}

        if skill == "low_code.create_form_definition":
            async with (nullcontext(session) if session is not None else db_session()) as action_session:
                result = await execute_create_form_definition(action_session, user=current_user, payload={
                    **payload, "_execution_run_id": run.get("run_id"), "_execution_action_key": execution_key,
                })
            await self._mark_executed(update_ai_draft_status, source_draft_id, current_user, run, result)
            if audit_ai_event:
                audit_ai_event(current_user, "agent_tool_executed", {"skill": skill, "tool": "forms.create_form_definition", "result": result})
            return {"skill": skill, "tool": "forms.create_form_definition", "status": "completed", "result": result}

        if skill == "low_code.add_form_field":
            async with (nullcontext(session) if session is not None else db_session()) as action_session:
                result = await execute_add_form_field(action_session, user=current_user, payload=payload)
            await self._mark_executed(update_ai_draft_status, source_draft_id, current_user, run, result)
            if audit_ai_event:
                audit_ai_event(current_user, "agent_tool_executed", {"skill": skill, "tool": "forms.add_form_field", "result": result})
            return {"skill": skill, "tool": "forms.add_form_field", "status": "completed", "result": result}

        if skill == "analysis.analyze_form_records":
            async with (nullcontext(session) if session is not None else db_session()) as action_session:
                result = await analyze_form_records(
                    action_session,
                    user=current_user,
                    payload=payload,
                    question=str(payload.get("question") or payload.get("source_message") or ""),
                    provider_config=None,
                )
            summary = result.get("summary") or {}
            if audit_ai_event:
                audit_ai_event(current_user, "agent_tool_executed", {"skill": skill, "tool": "forms.query_records", "result": {"record_count": summary.get("record_count")}})
            return {"skill": skill, "tool": "forms.query_records", "status": "completed", "result": result}

        if skill == "forms.get_record":
            async with (nullcontext(session) if session is not None else db_session()) as action_session:
                result = await get_form_record(action_session, user=current_user, payload=payload)
            if audit_ai_event:
                audit_ai_event(current_user, "agent_tool_executed", {"skill": skill, "tool": "forms.get_record", "result": {"record_id": result.get("record", {}).get("id")}})
            return {"skill": skill, "tool": "forms.get_record", "status": "completed", "result": result}

        dynamic_result = None
        record_payload = {**payload, '_execution_run_id': run.get('run_id'), '_execution_action_key': execution_key}
        try:
            async with (nullcontext(session) if session is not None else db_session()) as action_session:
                dynamic_result = await create_dynamic_record_draft_from_agent(
                    action_session,
                    user=current_user,
                    skill=skill,
                    payload=record_payload,
                    evidence=evidence,
                )
        except (HTTPException, SQLAlchemyError):
            if payload.get('form_code') or payload.get('target_form_code'):
                raise
            dynamic_result = None
        if dynamic_result:
            await self._mark_executed(update_ai_draft_status, source_draft_id, current_user, run, dynamic_result)
            if audit_ai_event:
                audit_ai_event(current_user, "agent_dynamic_record_draft_created", {"skill": skill, "result": dynamic_result})
            return {"skill": skill, "tool": "forms.create_dynamic_record_draft", "status": "completed", "result": dynamic_result}

        draft_record = await persist_ai_draft(
            current_user,
            skill=skill,
            payload=payload,
            evidence=evidence,
            source="agent_run_confirmation",
            run_id=str(run.get("run_id") or ""),
        )
        if audit_ai_event:
            audit_ai_event(current_user, "agent_draft_saved", {"skill": skill, "draft_id": draft_record["draft_id"], "persisted": draft_record.get("persisted")})
        await update_ai_draft_status(
            draft_id=source_draft_id,
            current_user=current_user,
            status="confirmed",
            metadata={"confirmed_result": draft_record, "run_id": run.get("run_id")},
        )
        tool = (payload.get("_contract") or {}).get("tool") or "ai.drafts.save"
        return {"skill": skill, "tool": tool, "status": "completed", "result": draft_record}

    @staticmethod
    async def _mark_executed(
        update_ai_draft_status: UpdateDraftStatus,
        source_draft_id: str,
        current_user: dict[str, Any],
        run: dict[str, Any],
        result: dict[str, Any],
    ) -> None:
        await update_ai_draft_status(
            draft_id=source_draft_id,
            current_user=current_user,
            status="executed",
            metadata={"executed_result": result, "run_id": run.get("run_id")},
        )


agent_tool_executor = AgentToolExecutor()
