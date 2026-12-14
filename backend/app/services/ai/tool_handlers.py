"""Whitelisted AI tool handlers.

Database registry rows may only reference keys registered in this module.  The
registry can change metadata and route a tool to a known handler, but it cannot
introduce arbitrary code, scripts, or external endpoints.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException

from app.core.audit import bind_audit_session
from app.core.db import db_session
from app.models.relational import Application, ApplicationForm, ApplicationMenuNode, Form, Role, User, UserRole

from .form_record_tools import get_form_record, query_form_records, update_form_record
from .low_code_tools import execute_add_form_field, execute_create_form_definition
from .semantic_planner import plan_agent_turn_semantic
from .tenant_context import require_tenant_id
from .tool_registry import get_tool


@dataclass(frozen=True)
class ToolHandlerContext:
    tool_name: str
    current_user: dict[str, Any] | None
    settings: dict[str, Any] | None
    session: AsyncSession | None = None


ToolHandler = Callable[[dict[str, Any], ToolHandlerContext], Awaitable[dict[str, Any]]]


@asynccontextmanager
async def _handler_session(context: ToolHandlerContext):
    if context.session is not None:
        yield context.session
    else:
        async with db_session() as session:
            yield session


async def _not_implemented(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    return {"status": "not_implemented", "message": f"{context.tool_name} is not implemented by a registered handler"}


async def _knowledge_search(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    from app.services.knowledge_retrieval import _search_knowledge_payload_async
    query = str(payload.get("query") or "")
    rag = (context.settings or {}).get("ragPolicy") or {}
    limit = max(1, min(int(payload.get("limit") or rag.get("topK", 5)), 20))
    tenant_id = require_tenant_id(context.current_user)
    results = await _search_knowledge_payload_async(
        query, limit=limit, document_id=payload.get("document_id"), tenant_id=tenant_id, user=context.current_user,
    )
    if not results and payload.get("document_id"):
        from app.services.knowledge_retrieval import _document_context_payload_async
        results = (await _document_context_payload_async(
            str(payload["document_id"]), tenant_id, user=context.current_user,
        ))[:limit]
    threshold = float(rag.get("similarityThreshold", 0.15))
    max_chars = int(rag.get("maxEvidenceChars", 1200))
    results = [{**row, "content": str(row.get("content") or row.get("chunk_text") or row.get("text") or "")[:max_chars]} for row in results if float(row.get("score", 1)) >= threshold]
    return {"results": results, "result_count": len(results)}


async def _forms_query_records(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    async with _handler_session(context) as session:
        return await query_form_records(session, user=context.current_user or {}, payload=payload)


async def _forms_get_record(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    async with _handler_session(context) as session:
        return await get_form_record(session, user=context.current_user or {}, payload=payload)


async def _graph_query_object_relationships(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    from .relationship_tools import query_object_relationships

    async with db_session() as session:
        return await query_object_relationships(session, context.current_user or {}, payload)


async def _forms_update_record(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    async with _handler_session(context) as session:
        return await update_form_record(session, user=context.current_user or {}, payload=payload)


async def _forms_create_form_definition(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    async with _handler_session(context) as session:
        return await execute_create_form_definition(session, user=context.current_user or {}, payload=payload)


async def _forms_add_form_field(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    async with _handler_session(context) as session:
        return await execute_add_form_field(session, user=context.current_user or {}, payload=payload)


async def _semantic_low_code_plan(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    plan = await plan_agent_turn_semantic(
        str(payload.get("message") or ""),
        {
            "recentMessages": payload.get("recent_messages") or [],
            "pendingActionState": payload.get("pending_slots") or {},
        },
    )
    return plan.__dict__


async def _component_page_form_ids(session, tenant_id: int, application_id: int) -> set[int]:
    from app.models.relational import ComponentPage, ComponentPageVersion

    page_routes = select(ApplicationMenuNode.route_path).where(
        ApplicationMenuNode.tenant_id == tenant_id,
        ApplicationMenuNode.application_id == application_id,
        ApplicationMenuNode.node_type == "page",
    )
    versions = await session.scalars(
        select(ComponentPageVersion.definition)
        .join(ComponentPage, ComponentPage.id == ComponentPageVersion.page_id)
        .where(
            ComponentPage.tenant_id == tenant_id,
            ComponentPageVersion.tenant_id == tenant_id,
            ComponentPageVersion.version == ComponentPage.published_version,
            ComponentPage.published_version > 0,
            (literal("/pages/") + ComponentPage.code).in_(page_routes),
        )
    )
    form_ids = set()
    for definition in versions:
        sources = [definition.get("sourceFormId")]
        sources.extend((widget.get("dataBinding") or {}).get("formId") for widget in definition.get("widgets", []))
        form_ids.update(source for source in sources if type(source) is int and source > 0)
    return form_ids


async def _platform_query(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    tenant_id = require_tenant_id(context.current_user)
    limit = max(1, min(int(payload.get("limit") or 20), 100))
    async with _handler_session(context) as session:
        if context.tool_name == "platform.application_settings.query":
            from app.core.principal import ensure_admin
            from .form_menu_tools import application_menus
            ensure_admin(context.current_user or {})
            subject = payload.get('subject') or 'applications'
            if subject == 'pages':
                from app.services.component_page_definitions import list_pages

                pages = (await list_pages(db=session, user=context.current_user or {}))["items"]
                items = [page for page in pages if page["publishedVersion"] > 0]
                return {"subject": "pages", "items": items[:limit], "count": min(len(items), limit),
                        "has_more": len(items) > limit}
            if subject == 'menus':
                if not payload.get('application_id'):
                    raise HTTPException(422, '查询菜单需要 application_id')
                return await application_menus(session, tenant_id, payload['application_id'], limit)
            filters = [Application.tenant_id == tenant_id]
            if payload.get('application_id'):
                filters.append(Application.id == payload['application_id'])
            if payload.get('application_name'):
                filters.append(Application.name == payload['application_name'])
            rows = (
                await session.execute(
                    select(Application).where(*filters).order_by(Application.sort_order, Application.id).limit(limit)
                )
            ).scalars().all()
            items = [{"id": row.id, "name": row.name, "code": row.code, "status": row.status} for row in rows]
            return {"items": items, "count": len(items), "subject": "applications"}

        if context.tool_name == "platform.form_settings.query":
            subject = payload.get("subject") or "forms"
            form_id = payload.get("form_id")
            form_code = payload.get("form_code")
            if subject == "layouts" and not (form_id or form_code):
                raise HTTPException(422, "查询布局需要 form_id 或 form_code")

            application_id = payload.get("application_id")
            statement = select(Form).where(Form.tenant_id == tenant_id)
            if application_id is not None:
                application = await session.get(Application, application_id)
                if not application or application.tenant_id != tenant_id:
                    raise HTTPException(404, "目标应用不存在或不可访问")
                bindings = select(ApplicationForm.form_id).where(
                    ApplicationForm.tenant_id == tenant_id,
                    ApplicationForm.application_id == application_id,
                )
                menus = select(ApplicationMenuNode.form_id).where(
                    ApplicationMenuNode.tenant_id == tenant_id,
                    ApplicationMenuNode.application_id == application_id,
                    ApplicationMenuNode.form_id.is_not(None),
                )
                sources = await _component_page_form_ids(session, tenant_id, application_id)
                statement = statement.where(or_(Form.id.in_(bindings.union(menus)), Form.id.in_(sources)))
            if form_name := str(payload.get('form_name') or '').strip():
                statement = statement.where(Form.name.contains(form_name, autoescape=True))
            if form_id:
                statement = statement.where(Form.id == int(form_id))
            elif form_code:
                statement = statement.where(Form.code == str(form_code))
            rows = (
                await session.execute(statement.order_by(Form.id).limit(limit + 1))
            ).scalars().all()
            has_more = len(rows) > limit
            rows = rows[:limit]
            items = [{"id": row.id, "name": row.name, "code": row.code, "status": row.status} for row in rows]
            if subject == "layouts":
                from app.services.form_layouts import list_form_layouts

                for row, item in zip(rows, items):
                    item["layouts"] = (await list_form_layouts(row.id, session, context.current_user or {}))["data"]
            elif form_id or form_code or subject == "fields":
                from app.services.records import runtime_fields
                from app.core.permissions import allowed_form_fields
                for row, item in zip(rows, items):
                    fields = await runtime_fields(session, row)
                    allowed = await allowed_form_fields(context.current_user or {}, row.id, "view", fields, session)
                    item["fields"] = [{"field_name": f.field_name, "label": f.label, "field_type": f.field_type,
                        "required": f.required, "enum_values": f.enum_values, "ui_config": f.ui_config}
                        for f in fields if not f.archived and f.field_name in allowed]
            result = {"items": items, "count": len(items), "has_more": has_more, "subject": subject}
            if application_id is not None:
                result.update(application_id=application.id, application_name=application.name)
            return result

        if context.tool_name == "platform.identity_settings.query":
            if payload.get("subject") == "roles":
                from app.core.principal import ensure_admin

                ensure_admin(context.current_user or {})
                statement = select(Role.id, Role.name, Role.label).where(Role.tenant_id == tenant_id)
                role_name = (payload.get("role_name") or "").strip()
                if role_name:
                    statement = statement.where(or_(Role.name == role_name, Role.label == role_name))
                rows = (await session.execute(statement.order_by(Role.id).limit(limit))).all()
                items = [{"id": role_id, "name": name, "label": label} for role_id, name, label in rows]
                return {"items": items, "count": len(items), "subject": "roles"}

            rows = (
                await session.execute(select(User).where(User.tenant_id == tenant_id).order_by(User.id).limit(limit))
            ).scalars().all()
            user_ids = [row.id for row in rows]
            role_rows = []
            if user_ids:
                role_rows = (
                    await session.execute(
                        select(UserRole.user_id, Role.name, Role.label)
                        .join(Role, Role.id == UserRole.role_id)
                        .where(UserRole.tenant_id == tenant_id, UserRole.user_id.in_(user_ids))
                    )
                ).all()
            roles_by_user: dict[int, list[dict[str, str]]] = {}
            for user_id, name, label in role_rows:
                roles_by_user.setdefault(int(user_id), []).append({"name": name, "label": label})
            items = [
                {
                    "id": row.id,
                    "username": row.username,
                    "display_name": row.display_name,
                    "email": row.email,
                    "is_active": row.is_active,
                    "roles": roles_by_user.get(row.id, []),
                }
                for row in rows
            ]
            return {"items": items, "count": len(items), "subject": "users"}
    return await _not_implemented(payload, context)


async def _publish_form_to_menu(payload, context):
    from .form_menu_tools import publish_form_to_menu
    async with _handler_session(context) as session:
        return await publish_form_to_menu(session, context.current_user or {}, payload)


async def _create_record_draft(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
    from .dynamic_record_drafts import create_dynamic_record_draft_from_agent
    async with _handler_session(context) as session:
        result = await create_dynamic_record_draft_from_agent(session, user=context.current_user or {}, skill="forms.create_record_draft", payload=payload)
        if not result:
            raise HTTPException(status_code=404, detail="请选择可创建草稿的业务表单")
        return result


def _shared_form_handler(operation: str) -> ToolHandler:
    async def handler(payload: dict[str, Any], context: ToolHandlerContext) -> dict[str, Any]:
        from .form_configuration_tools import execute_form_configuration_tool, execute_form_design_tool, FORM_DESIGN_TOOLS
        async with _handler_session(context) as session:
            executor = execute_form_design_tool if operation in FORM_DESIGN_TOOLS else execute_form_configuration_tool
            return await executor(operation, session,
                user=context.current_user or {}, payload=payload)
    return handler


TOOL_HANDLERS: dict[str, ToolHandler] = {
    "not_implemented": _not_implemented,
    "knowledge.search": _knowledge_search,
    "forms.query_records": _forms_query_records,
    "forms.get_record": _forms_get_record,
    "graph.query_object_relationships": _graph_query_object_relationships,
    "forms.update_record": _forms_update_record,
    "forms.create_dynamic_record_draft": _create_record_draft,
    "forms.create_form_definition": _forms_create_form_definition,
    "forms.add_form_field": _forms_add_form_field,
    "ai.semantic_plan_low_code_form": _semantic_low_code_plan,
    "platform.query": _platform_query,
    "forms.publish_to_menu": _publish_form_to_menu,
    "forms.preview_publish": _shared_form_handler("forms.preview_publish"),
    "forms.list_versions": _shared_form_handler("forms.list_versions"),
    "forms.get_version": _shared_form_handler("forms.get_version"),
    "forms.get_layouts": _shared_form_handler("forms.get_layouts"),
    "forms.evaluate_rules": _shared_form_handler("forms.evaluate_rules"),

}


from .form_configuration_tools import FORM_DESIGN_TOOLS
TOOL_HANDLERS.update({name: _shared_form_handler(name) for name in FORM_DESIGN_TOOLS})


def _dashboard_handler(operation):
    async def handler(payload, context):
        from .dashboard_tools import execute_dashboard_tool
        async with _handler_session(context) as session:
            return await execute_dashboard_tool(operation, session, user=context.current_user or {}, payload=payload)
    return handler


from .dashboard_tools import REQUESTS as DASHBOARD_REQUESTS
TOOL_HANDLERS.update({name: _dashboard_handler(name) for name in DASHBOARD_REQUESTS})

from .component_page_controls import TOOL_DETAILS as CANVAS_TOOLS, browser_required

TOOL_HANDLERS.update(dict.fromkeys(CANVAS_TOOLS, browser_required))


def _application_menu_handler(operation):
    async def handler(payload, context):
        from .application_menu_registry import execute_application_menu_tool
        async with _handler_session(context) as session:
            return await execute_application_menu_tool(operation, session, user=context.current_user or {}, payload=payload)
    return handler


from .application_menu_registry import REQUESTS as APPLICATION_MENU_REQUESTS

TOOL_HANDLERS.update({name: _application_menu_handler(name) for name in APPLICATION_MENU_REQUESTS})


from .component_page_tools import PAGE_REQUESTS, execute_page_tool


def _component_page_handler(operation):
    async def handler(payload, context):
        async with _handler_session(context) as session:
            return await execute_page_tool(operation, session, user=context.current_user or {}, payload=payload)
    return handler


TOOL_HANDLERS.update({name: _component_page_handler(name) for name in PAGE_REQUESTS})


from .workflow_design_tools import REQUESTS as WORKFLOW_DESIGN_REQUESTS, execute_workflow_design_tool


def _workflow_design_handler(operation):
    async def handler(payload, context):
        async with _handler_session(context) as session:
            return await execute_workflow_design_tool(operation, session, user=context.current_user or {}, payload=payload)
    return handler


TOOL_HANDLERS.update({name: _workflow_design_handler(name) for name in WORKFLOW_DESIGN_REQUESTS})


# These handlers keep business writes in the supplied session, including their
# audit entries. Browser actions and remote or unmapped handlers stay outside.
_TRANSACTIONAL_HANDLERS = {
    "forms.query_records", "forms.get_record", "forms.update_record",
    "forms.create_dynamic_record_draft", "forms.create_form_definition", "forms.add_form_field",
    "forms.publish_to_menu", "forms.preview_publish", "forms.list_versions", "forms.get_version",
    "forms.get_layouts", "forms.evaluate_rules", "platform.query",
    *FORM_DESIGN_TOOLS, *DASHBOARD_REQUESTS, *APPLICATION_MENU_REQUESTS,
    *(PAGE_REQUESTS.keys() - {"pages.query"}), *WORKFLOW_DESIGN_REQUESTS,
}


def _handler_key(tool_name: str) -> str:
    definition = get_tool(tool_name)
    return definition.handler_key if definition and definition.handler_key else tool_name


def transactional_handler_key(tool_name: str) -> str | None:
    key = _handler_key(tool_name)
    return key if key in _TRANSACTIONAL_HANDLERS else None


def list_tool_handler_keys() -> list[str]:
    return sorted(TOOL_HANDLERS)


async def dispatch_tool_handler(
    tool_name: str,
    payload: dict[str, Any],
    *,
    current_user: dict[str, Any] | None,
    settings: dict[str, Any] | None,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    key = _handler_key(tool_name)
    handler = TOOL_HANDLERS.get(key, TOOL_HANDLERS["not_implemented"])
    context = ToolHandlerContext(tool_name=tool_name, current_user=current_user, settings=settings, session=session)
    if session is None:
        return await handler(payload, context)
    if key not in _TRANSACTIONAL_HANDLERS:
        raise HTTPException(409, "此操作无法随批次回滚，请单独确认")
    with bind_audit_session(session):
        return await handler(payload, context)
