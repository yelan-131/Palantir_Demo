import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.application_menu_registry_schema import (
    WORKSPACE_SKILL, install_application_menu_tools, install_application_workspace_tools,
)
from app.models.relational import (
    AIAgentSkillDefinition, AIAgentToolDefinition, Application, ApplicationMenuNode, Base,
    ComponentPage, ComponentPageVersion, Form, Role, RolePermission, Tenant,
)
from app.services.ai.application_menu_registry import LEGACY_REQUESTS, REQUESTS


def test_existing_registries_receive_tools_without_reinstalling_removed_tools():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    table = AIAgentToolDefinition.__table__
    with engine.begin() as db:
        db.execute(AIAgentSkillDefinition.__table__.insert().values(tenant_id=2, name="existing-skill"))
        install_application_menu_tools(db, include_workspace=False)
        assert set(db.scalars(select(table.c.name).where(table.c.tenant_id == 2))) == set(LEGACY_REQUESTS)
        db.execute(table.delete().where(table.c.name == "menus.reorder"))
        install_application_menu_tools(db)
        assert set(db.scalars(select(table.c.name).where(table.c.tenant_id == 2))) == set(REQUESTS) - {"menus.reorder"}
        skills = AIAgentSkillDefinition.__table__
        skill = db.scalar(select(skills.c.definition).where(skills.c.tenant_id == 2, skills.c.name == WORKSPACE_SKILL))
        assert skill["domain"] == "low-code"
        assert "menus.copy" in skill["allowed_tools"]
        assert "menus.reorder" not in skill["allowed_tools"]
        db.execute(table.delete().where(table.c.name == "menus.copy"))
        install_application_workspace_tools(db)
        assert not db.scalar(select(table.c.id).where(table.c.name == "menus.copy"))
        assert not db.scalar(select(table.c.id).where(table.c.tenant_id == 1))


@pytest.mark.asyncio
async def test_harness_discovery_and_confirmed_application_menu_writes(monkeypatch):
    from app.core.db import db_session
    from app.database import init_db
    from app.services.ai import harness_runtime as runtime
    from app.services.ai.agent_definition import use_agent_registry
    from app.services.ai.agent_registry import load_agent_registry
    from app.services.ai.settings import merge_ai_settings
    from app.services.ai.skill_loader import read_business_skill
    from app.services.ai.tool_executor import agent_tool_executor

    await init_db()
    user = {"tenant_id": 1, "sub": "tool-integration", "is_admin": True}
    settings = merge_ai_settings({"aiEnabled": True, "agentMode": "confirm"})
    settings["rolePolicies"] = []
    settings["domains"] = ["low-code"]
    monkeypatch.setattr(runtime, "load_persisted_ai_settings", AsyncMock())
    monkeypatch.setattr(runtime, "settings_snapshot", lambda: settings)
    bridge = runtime.PlatformBridge(user, settings, {})
    describe = runtime.tool_alias(runtime.DESCRIBE_TOOL)
    invoke = runtime.tool_alias(runtime.INVOKE_TOOL)
    code = "tool-test-" + uuid.uuid4().hex[:10]

    catalog = await bridge.call_tool(describe, {})
    deletions = {"applications.delete", "menus.delete_entry"}
    names = {tool["name"] for tool in catalog["tools"]}
    assert set(REQUESTS) - deletions <= names
    assert not deletions & names
    settings["forbiddenActions"].remove("delete_data")
    registry = await load_agent_registry(tenant_id=1)
    with use_agent_registry(registry):
        assert deletions <= bridge.tool_definitions().keys()
        skill = read_business_skill(WORKSPACE_SKILL, user=user, settings=settings, context={})
        assert skill["status"] == "completed"
        assert "menus.copy" in skill["skill"]["instructions"]
    regular = runtime.PlatformBridge({**user, "is_admin": False}, settings, {})
    result = await regular.call_tool(describe, {"name": "applications.create"})
    assert result["status"] == "blocked"

    async def prepare(name, arguments):
        definition = await bridge.call_tool(describe, {"name": name})
        assert definition["status"] == "completed"
        output = await bridge.call_tool(invoke, {"name": name, "arguments": arguments})
        assert output["status"] == "waiting_confirmation", output
        assert output["payload"]["_preview"]["target"]
        assert all(not key.endswith("_snapshot") for key in output["payload"])

    async def read(name, arguments):
        definition = await bridge.call_tool(describe, {"name": name})
        assert definition["status"] == "completed"
        output = await bridge.call_tool(invoke, {"name": name, "arguments": arguments})
        assert output["status"] == "completed", output
        return output["result"]

    async def confirm():
        action = bridge.pending.pop()
        registry = await load_agent_registry(tenant_id=1)
        with use_agent_registry(registry):
            result = await agent_tool_executor.execute_confirmed_run(
                {"status": "confirmed", "actions": [action.model_dump()]}, current_user=user, settings=settings,
                persist_ai_draft=AsyncMock(), update_ai_draft_status=AsyncMock(), audit_ai_event=None,
            )
        assert result["status"] == "completed", result["tool_results"]

    await prepare("applications.create", {"name": "Tool integration", "code": code})
    async with db_session() as db:
        assert not await db.scalar(select(Application.id).where(Application.code == code))
    await confirm()
    async with db_session() as db:
        app_id = await db.scalar(select(Application.id).where(Application.code == code))
        assert app_id

    await prepare("applications.update", {"application_id": app_id, "access_groups": [
        {"id": "app-group", "name": "App reviewers", "roleIds": []},
    ]})
    await confirm()
    await prepare("menus.create_group", {"application_id": app_id, "title": "First"})
    async with db_session() as db:
        assert not await db.scalar(select(ApplicationMenuNode.id).where(ApplicationMenuNode.application_id == app_id))
    await confirm()
    await prepare("menus.create_group", {"application_id": app_id, "title": "Second"})
    await confirm()
    async with db_session() as db:
        node_id = await db.scalar(select(ApplicationMenuNode.id).where(
            ApplicationMenuNode.application_id == app_id, ApplicationMenuNode.title == "Second",
        ))
    await prepare("menus.reorder", {"application_id": app_id, "node_id": node_id, "parent_id": None, "position": 1})
    await confirm()
    async with db_session() as db:
        titles = (await db.scalars(select(ApplicationMenuNode.title).where(
            ApplicationMenuNode.application_id == app_id,
        ).order_by(ApplicationMenuNode.sort_order))).all()
        assert titles == ["Second", "First"]

    await prepare("menus.update_properties", {
        "application_id": app_id, "node_id": node_id, "description": "Copied group",
        "permission_mode": "custom", "access_groups": [{"id": "group-1", "name": "Reviewers", "roleIds": []}],
    })
    await confirm()
    role_name = "test_reviewer_" + uuid.uuid4().hex[:10]
    await prepare("menus.update_properties", {
        "application_id": app_id, "node_id": node_id,
        "add_access_group": {"id": "group-2", "name": "Second reviewers", "roleIds": []},
        "new_role": {"name": role_name, "label": "Second reviewer"},
    })
    async with db_session() as db:
        assert not await db.scalar(select(Role.id).where(Role.name == role_name))
    await confirm()
    async with db_session() as db:
        role_id = await db.scalar(select(Role.id).where(Role.name == role_name, Role.tenant_id == 1))
        assert role_id
        grant = await db.scalar(select(RolePermission).where(
            RolePermission.resource_key == f"menu_node:{node_id}", RolePermission.role_id == role_id,
        ))
        assert grant.enabled and grant.effect == "allow"
    await prepare("applications.update", {"application_id": app_id, "add_access_group":
        {"id": "app-group-2", "name": "Second app reviewers", "roleIds": [role_id]},
    })
    await confirm()
    await prepare("menus.create_page_draft", {"application_id": app_id, "parent_id": node_id, "title": "Child"})
    await confirm()
    inspected = await read("applications.inspect", {"application_id": app_id})
    app_groups = inspected["application"]["access_groups"]
    assert [group["name"] for group in app_groups] == ["App reviewers", "Second app reviewers"]
    assert app_groups[1]["roleIds"] == [role_id]
    group = next(node for node in inspected["menu_nodes"] if node["id"] == node_id)
    menu_groups = group["config"]["access_groups"]
    assert [group["name"] for group in menu_groups] == ["Reviewers", "Second reviewers"]
    assert menu_groups[1]["roleIds"] == [role_id]
    child = next(node for node in inspected["menu_nodes"] if node["parent_id"] == node_id)
    assert child["title"] == "Child"

    target_code = code + "-target"
    await prepare("applications.create", {"name": "Copy destination", "code": target_code})
    await confirm()
    async with db_session() as db:
        target_id = await db.scalar(select(Application.id).where(Application.code == target_code))
    await prepare("menus.copy", {"application_id": target_id, "source_application_id": app_id, "node_ids": [node_id]})
    await confirm()
    copied = (await read("applications.inspect", {"application_id": target_id}))["menu_nodes"]
    copied_group = next(node for node in copied if node["title"] == "Second")
    copied_child = next(node for node in copied if node["parent_id"] == copied_group["id"])
    assert copied_child["title"] == "Child"

    await prepare("applications.save_template", {"application_id": app_id})
    await confirm()
    templates = await read("applications.list_templates", {})
    template = next(item for item in templates["items"] if item["name"] == "Tool integration")
    await prepare("applications.instantiate_template", {"template_id": template["id"]})
    await confirm()

    await prepare("applications.reorder", {"application_id": target_id, "position": 1})
    await confirm()
    async with db_session() as db:
        assert await db.scalar(select(Application.id).where(Application.tenant_id == 1)
                               .order_by(Application.sort_order, Application.id).limit(1)) == target_id

    await prepare("applications.copy_draft", {"application_id": app_id})
    await confirm()
    async with db_session() as db:
        app_copy = await db.scalar(select(Application).where(Application.name == "Tool integration 副本"))
        assert app_copy.status == "draft"
        assert not await db.scalar(select(ApplicationMenuNode.id).where(ApplicationMenuNode.application_id == app_copy.id))


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["success", "stale_target", "rollback", "receipt_failure"])
async def test_same_application_menu_writes_confirm_as_one_batch(monkeypatch, scenario):
    from app.core import db as db_module
    from app.services import application_menu_nodes
    from app.services.ai import harness_runtime as runtime
    from app.services.ai.agent_definition import use_agent_registry
    from app.services.ai.agent_registry import load_agent_registry
    from app.services.ai.settings import merge_ai_settings
    from app.services.ai.tool_executor import agent_tool_executor

    engine = create_async_engine("sqlite+aiosqlite://")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_module, "AsyncSessionLocal", factory)
    user = {"tenant_id": 1, "sub": "menu-batch-test", "is_admin": True}
    settings = merge_ai_settings({"aiEnabled": True, "agentMode": "confirm"})
    settings.update(rolePolicies=[], domains=["low-code"])
    monkeypatch.setattr(runtime, "load_persisted_ai_settings", AsyncMock())
    monkeypatch.setattr(runtime, "settings_snapshot", lambda: settings)
    bridge = runtime.PlatformBridge(user, settings, {})
    describe = runtime.tool_alias(runtime.DESCRIBE_TOOL)
    invoke = runtime.tool_alias(runtime.INVOKE_TOOL)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            db.add(Tenant(id=1, name="Menu batch test", slug="menu-batch-test"))
            await db.flush()
            app = Application(tenant_id=1, name="Menu batch test", code="menu-batch-test")
            form = Form(tenant_id=1, name="旧表单", code="old-form", status="published")
            page = ComponentPage(tenant_id=1, code="new-page", published_version=1)
            db.add_all([app, form, page])
            await db.flush()
            legacy_entry = ApplicationMenuNode(
                tenant_id=1, application_id=app.id, title="原入口", node_type="form",
                form_id=form.id, route_path="/dynamic/old-form", visible=True,
            )
            db.add_all([legacy_entry, ComponentPageVersion(
                tenant_id=1, page_id=page.id, version=1, definition={"title": "新页面"},
            )])
            await db.commit()
            application_id, old_id, page_id = app.id, legacy_entry.id, page.id

        for name, arguments in (
            ("menus.update_entry", {"application_id": application_id, "node_id": old_id, "visible": False}),
            ("menus.create_entry", {"application_id": application_id, "page_code": "new-page", "title": "新入口"}),
        ):
            assert (await bridge.call_tool(describe, {"name": name}))["status"] == "completed"
            proposal = await bridge.call_tool(invoke, {"name": name, "arguments": arguments})
            assert proposal["status"] == "waiting_confirmation", proposal
        actions = [action.model_dump() for action in bridge.pending]
        assert len(actions) == 2

        update_entry = AsyncMock(wraps=application_menu_nodes._update_application_menu_node)
        monkeypatch.setattr(application_menu_nodes, "_update_application_menu_node", update_entry)
        create_entry = None
        first_entry_visibility_at_second_write = []
        finalize_batch = None
        receipt_entries = []
        if scenario == "stale_target":
            async with factory() as db:
                published_page = await db.get(ComponentPage, page_id)
                published_page.published_version = 2
                db.add(ComponentPageVersion(tenant_id=1, page_id=page_id, version=2, definition={"title": "更新页面"}))
                await db.commit()
        elif scenario == "rollback":
            async def fail_creation(app_id, body, db, actor, **kwargs):
                first_entry_visibility_at_second_write.append((await db.get(ApplicationMenuNode, old_id)).visible)
                raise HTTPException(422, "模拟入口写入失败")

            create_entry = AsyncMock(side_effect=fail_creation)
            monkeypatch.setattr(application_menu_nodes, "_create_application_menu_node", create_entry)
        elif scenario == "receipt_failure":
            async def fail_receipt(db, run):
                rows = await db.scalars(select(ApplicationMenuNode).order_by(ApplicationMenuNode.id))
                receipt_entries.extend((row.title, row.visible) for row in rows)
                raise HTTPException(500, "模拟回执保存失败")

            finalize_batch = AsyncMock(side_effect=fail_receipt)

        events = AsyncMock()
        registry = await load_agent_registry(tenant_id=1)
        with use_agent_registry(registry):
            result = await agent_tool_executor.execute_confirmed_run(
                {"status": "confirmed", "actions": actions}, current_user=user, settings=settings,
                persist_ai_draft=AsyncMock(), update_ai_draft_status=AsyncMock(), audit_ai_event=None,
                event_sink=events, finalize_batch=finalize_batch,
            )
        statuses = [tool_result["status"] for tool_result in result["tool_results"]]
        event_statuses = [item["status"] for (event, item), _ in events.await_args_list
                          if event == "item.updated" and item.get("type") == "tool_result"]
        assert event_statuses == statuses
        async with factory() as db:
            live_entries = (await db.scalars(select(ApplicationMenuNode).where(
                ApplicationMenuNode.application_id == application_id,
            ).order_by(ApplicationMenuNode.id))).all()
            entries = [(entry.title, entry.visible, entry.route_path) for entry in live_entries]

        if scenario == "success":
            assert result["status"] == "completed", result["tool_results"]
            assert statuses == ["completed", "completed"]
            assert entries == [("原入口", False, "/dynamic/old-form"), ("新入口", True, "/pages/new-page")]
        else:
            assert result["status"] == "failed", result["tool_results"]
            assert entries == [("原入口", True, "/dynamic/old-form")]
            if scenario == "stale_target":
                assert statuses == ["skipped", "failed"]
                assert "重新生成确认卡片" in result["tool_results"][1]["error"]
                update_entry.assert_not_awaited()
            elif scenario == "rollback":
                assert statuses == ["rolled_back", "failed"]
                assert "模拟入口写入失败" in result["tool_results"][1]["error"]
                update_entry.assert_awaited_once()
                create_entry.assert_awaited_once()
                assert first_entry_visibility_at_second_write == [False]
            else:
                assert "failed" in statuses and "completed" not in statuses
                finalize_batch.assert_awaited_once()
                assert receipt_entries == [("原入口", False), ("新入口", True)]
    finally:
        await engine.dispose()
