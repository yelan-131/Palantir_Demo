"""Real official SDK/Node kernel + MCP transport, against a local scripted LLM.

No external model or credentials are used. Business execution still traverses
our real envelope; only the business handler is replaced with a recorder.
"""
import asyncio
import json
import socket
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse


def test_native_skill_trace_waits_for_a_successful_staged_tool_result():
    from app.services.ai.harness_skills import completed_native_skill

    staged = {'review': ('registry.review', 'Review')}
    pending = {}

    def notify(kind, data, session='root'):
        return completed_native_skill(SimpleNamespace(method='session.event', payload={
            'sessionId': session, 'event': {'type': kind, 'data': data},
        }), 'root', staged, pending)

    call = {'name': 'skill', 'callId': 'read', 'arguments': '{"name":"review"}'}
    success = {'message': {'toolCallId': 'read', 'isError': False, 'content': [{'text': 'PRIVATE_SKILL_BODY'}]}}
    failed = {'message': {'toolCallId': 'read', 'isError': True}}
    assert notify('tool/call', call, session='child') is None
    assert notify('tool/result', success) is None
    assert notify('tool/call', call) is None
    assert notify('tool/result', failed) is None
    assert notify('tool/result', success) is None
    assert notify('tool/call', call) is None
    assert notify('tool/result', success) == ('registry.review', 'Review')


@pytest.mark.asyncio
@pytest.mark.parametrize('read_skill', [False, True, 'native', 'registry'])
@pytest.mark.parametrize('confirmation', [False, True, 'write'])
async def test_official_harness_calls_platform_tools_and_waits_for_confirmation(monkeypatch, tmp_path, confirmation, read_skill):
    from app.api.ai_harness import router
    from app.services.ai import harness_runtime as mod
    from app.services.ai import agent_registry
    from app.services.ai.tool_envelope import tool_execution_envelope
    from app.services.ai.settings import settings_snapshot
    from app.services.ai.policies import decide_tool_permission
    from app.services.ai.skill_loader import SKILL_TOOL, FORM_SKILL, bundled_skill_package

    monkeypatch.setenv('AI_HARNESS_HOME', str(tmp_path))
    monkeypatch.setenv('AI_HARNESS_NATIVE_SKILLS', 'true' if read_skill == 'registry' else 'false')
    if read_skill == 'registry':
        from app.services.ai import harness_skills, skill_loader
        from app.services.ai.skill_import import parse_skill_markdown
        from app.services.ai.skills import SkillDefinition, skill_registry

        imported = parse_skill_markdown(
            '---\nname: external-review\ndescription: Review external reports\n---\n\nEXTERNAL_REVIEW_BODY\n'
        )
        external = SkillDefinition(**imported, title='External review', capability_level='qa')
        hidden = external.model_copy(update={'name': 'hidden-review', 'model_invocable': False, 'user_invocable': False})
        manual = external.model_copy(update={'name': 'manual-review', 'model_invocable': False})
        blocked = external.model_copy(update={'name': 'blocked-review'})
        registry = {**skill_registry(), external.name: external, hidden.name: hidden, manual.name: manual, blocked.name: blocked}
        monkeypatch.setattr(harness_skills, 'skill_registry', lambda: registry)
        monkeypatch.setattr(skill_loader, 'skill_registry', lambda: registry)
    if read_skill == 'native':
        root = tmp_path / 'external-skills'
        root.mkdir()
        package = root / 'external-review'
        package.mkdir()
        (package / 'SKILL.md').write_text(
            '---\nname: external-review\ndescription: Review external reports\n---\n\nEXTERNAL_REVIEW_BODY\n',
            encoding='utf-8',
        )
        patch = tmp_path / 'native-skills.patch.yml'
        patch.write_text(
            "- insert:\n"
            "  - name: '@deepseek-ai/dsh-skill'\n"
            "  - name: '@deepseek-ai/dsh-skill-filesystem'\n"
            "    config:\n"
            "      includeDefaultRoots: false\n"
            f"      customSkillDirs: [{json.dumps(root.as_posix())}]\n"
            "      watch: false\n"
            "  - name: '@deepseek-ai/dsh-tool-skill'\n",
            encoding='utf-8',
        )
        original_options = mod.harness_options

        def options_with_native_skills(*args, **kwargs):
            options = original_options(*args, **kwargs)
            options['patches'] += (str(patch),)
            return options

        monkeypatch.setattr(mod, 'harness_options', options_with_native_skills)
    user = {'tenant_id': 1, 'sub': 'harness-integration', 'is_admin': True, 'roles': ['admin']}
    settings = settings_snapshot()
    settings.update({'aiEnabled': True, 'qaEnabled': True, 'assistEnabled': True, 'agentMode': 'confirm', 'apiKey': 'local-test-key', 'chatModel': 'test-model', 'reasoningModel': 'test-model', 'timeoutSeconds': 5, 'retryCount': 0, 'maxTokens': 512})
    settings.pop('domains', None)
    settings['rolePolicies'] = []
    if read_skill == 'registry':
        settings['forbiddenActions'] = ['blocked-review']
    settings['compactionPolicy'] = {'enabled': confirmation == 'write'}
    settings['harnessPolicy'] = {
        'reasoning_effort': 'low', 'contextWindow': 16000,
        'initialize_timeout_seconds': 12, 'request_timeout_seconds': 20,
        'streamIdleTimeoutMs': 4000,
        'compaction': {'enabled': confirmation == 'write', 'thresholdRatio': .72, 'retainRatio': .12},
    }
    settings['safetyPolicy']['permissionRules'] = [{'action': 'ask', 'tool': 'forms.query_records'}] if confirmation is True else []
    calls = []
    handler = AsyncMock(return_value={'records': [{'id': 7}], 'record_count': 1, 'form': {'name': '测试'}})
    monkeypatch.setattr(tool_execution_envelope, '_dispatch', handler)
    from app.services.ai import tool_handlers
    monkeypatch.setattr(tool_handlers, 'dispatch_tool_handler', handler)
    monkeypatch.setattr(mod, 'load_persisted_ai_settings', AsyncMock())
    monkeypatch.setattr(mod, 'settings_snapshot', lambda: settings)
    monkeypatch.setattr(agent_registry, 'load_agent_registry', AsyncMock(return_value=dict(zip(('skills', 'tools'), agent_registry.load_seed_registry()))))
    event_sink = AsyncMock()
    bridge = mod.PlatformBridge(user=user, settings=settings, context={}, event_sink=event_sink)
    token = uuid.uuid4().hex
    mod.BRIDGES[token] = bridge
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/ai')
    @app.post('/v1/chat/completions')
    async def model(request: Request):
        body = await request.json()
        calls.append(body)
        logical_tool = 'forms.create_form_definition' if confirmation == 'write' else 'forms.query_records'
        tool_names = [t['function']['name'] for t in body.get('tools', [])]
        describe_tool = next(name for name in tool_names if 'platform_tools_describe_' in name)
        invoke_tool = next(name for name in tool_names if 'platform_tools_invoke_' in name)
        native_read = read_skill in {'native', 'registry'}
        skill_marker = 'EXTERNAL_REVIEW_BODY' if native_read else 'instructions'
        tool_outputs = [str(m.get('content')) for m in body['messages'] if m['role'] == 'tool']
        skill_read = any(skill_marker in content for content in tool_outputs)
        described = any('inputSchema' in content for content in tool_outputs)
        business_result = any(skill_marker not in content and 'inputSchema' not in content for content in tool_outputs)
        if read_skill and not skill_read and '平台恢复' not in str(body['messages']):
            skill_tool = 'skill' if native_read else next(t['function']['name'] for t in body['tools'] if 'platform_skills_read_' in t['function']['name'])
            delta = {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'skill-read', 'type': 'function', 'function': {'name': skill_tool, 'arguments': json.dumps({'name': 'external-review' if native_read else FORM_SKILL})}}]}
            reason = 'tool_calls'
        elif not described and '平台恢复' not in str(body['messages']):
            delta = {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'describe-call', 'type': 'function', 'function': {'name': describe_tool, 'arguments': json.dumps({'name': logical_tool})}}]}
            reason = 'tool_calls'
        elif not business_result and '平台恢复' not in str(body['messages']):
            tool_arguments = {'form': {'name': '测试表单', 'code': 'test'}, 'fields': [{'field_name': 'name', 'label': '名称', 'field_type': 'string'}]} if confirmation == 'write' else {'form_code': 'test'}
            delta = {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'test-call', 'type': 'function', 'function': {'name': invoke_tool, 'arguments': json.dumps({'name': logical_tool, 'arguments': tool_arguments})}}]}
            reason = 'tool_calls'
        else:
            delta = {'role': 'assistant', 'content': '等待确认' if confirmation else '已读取 1 条记录'}
            reason = 'stop'
        async def stream():
            for item in ({'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]}, {'choices': [{'index': 0, 'delta': {}, 'finish_reason': reason}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 10, 'total_tokens': 20}}):
                yield 'data: ' + json.dumps({'id': 'test', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'test-model', **item}, ensure_ascii=False) + '\n\n'
            yield 'data: [DONE]\n\n'
        return StreamingResponse(stream(), media_type='text/event-stream')
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level='error', lifespan='off'))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(.02)
        settings['baseUrl'] = f'http://127.0.0.1:{port}/v1'
        session_id = uuid.uuid4().hex
        result = await mod.run_sdk(settings, user, '查询测试表单', session_id, token=token, bridge_url=f'http://127.0.0.1:{port}/api/v1/ai/harness/mcp', event_sink=event_sink)
        assert result.finish_reason == 'completed'
        assert result.final_response
        assert len(calls) == 3 + bool(read_skill)
        if read_skill in {'native', 'registry'}:
            assert 'external-review' in str(calls[0]['messages'])
            assert 'EXTERNAL_REVIEW_BODY' in str(calls[1]['messages'])
        if read_skill == 'registry':
            assert 'low-code-create-form-definition' in str(calls[0]['messages'])
            assert 'analysis-analyze-form-records' in str(calls[0]['messages'])
            assert 'hidden-review' not in str(calls[0]['messages'])
            assert 'manual-review' not in str(calls[0]['messages'])
            assert 'blocked-review' not in str(calls[0]['messages'])
            assert not any('platform_skills_read_' in t['function']['name'] for t in calls[0]['tools'])
        elif read_skill is True:
            assert bridge.loaded_skills[FORM_SKILL]['version'] == bundled_skill_package(FORM_SKILL)[0]['metadata']['version']
            assert 'draft_new' in str(calls[1]['messages'])
        skill_items = [item for item in bridge.items if item['type'] == 'skill_use']
        expected_skills = ['external-review'] if read_skill == 'registry' else [FORM_SKILL] if read_skill is True else []
        assert [item['skill'] for item in skill_items] == expected_skills
        assert [call.args[1] for call in event_sink.await_args_list
                if call.args[0] == 'item.updated' and call.args[1].get('type') == 'skill_use'] == skill_items
        for item in skill_items:
            assert item['status'] == 'completed' and item['title'] and item['payload'] == {}
        assert calls[0]['model'] == 'test-model'
        assert calls[0]['max_tokens'] == 512
        assert calls[0]['reasoning_effort'] == 'low'
        assert all(t['function']['name'].removeprefix('mcp__platform__') in {'skill', mod.tool_alias(SKILL_TOOL), mod.tool_alias(mod.DESCRIBE_TOOL), mod.tool_alias(mod.INVOKE_TOOL), *[mod.tool_alias(name) for name in mod.DIRECT_TOOLS]} for t in calls[0]['tools'])
        settings['maxTokens'] = 384
        resumed = await mod.run_sdk(settings, user, '平台恢复的历史：助手已读取 1 条记录。继续上次的对话', session_id, token=token, bridge_url=f'http://127.0.0.1:{port}/api/v1/ai/harness/mcp')
        assert resumed.finish_reason == 'completed'
        assert len(calls) == 4 + bool(read_skill)
        assert calls[-1]['max_tokens'] == 384
        assert '平台恢复的历史' in str(calls[-1]['messages'])
        assert resumed.session_id != result.session_id
        if confirmation:
            handler.assert_not_awaited()
            assert len(bridge.pending) == 1
            assert bridge.pending[0].payload['_harness_tool'] == ('forms.create_form_definition' if confirmation == 'write' else 'forms.query_records')
            if confirmation is True:
                assert decide_tool_permission(user, settings, 'forms.query_records').requires_confirmation
            if confirmation == 'write':
                from app.services.ai.agent_runs import create_agent_run, confirm_agent_run, AGENT_RUNS
                from app.services.ai.schemas import AgentRequest, AgentResponse
                from app.services.ai.agent_items import extract_confirmation_payload
                from app.services.ai.tool_executor import AgentToolExecutor
                response = AgentResponse(answer=result.final_response, actions=bridge.pending, requires_confirmation=True, risk_level='high')
                run = create_agent_run(AgentRequest(message='创建表单'), response, user)
                token_value = extract_confirmation_payload(run['items'])['confirmation_token']
                confirmed = confirm_agent_run(run['run_id'], token_value, user)
                executor = AgentToolExecutor()
                completed = await executor.execute_confirmed_run(confirmed, current_user=user, settings=settings, persist_ai_draft=AsyncMock(), update_ai_draft_status=AsyncMock(), audit_ai_event=None)
                assert completed['status'] == 'completed'
                handler.assert_awaited_once()
                with pytest.raises(ValueError):
                    confirm_agent_run(run['run_id'], token_value, user)
                assert handler.await_count == 1
                AGENT_RUNS.pop(run['run_id'], None)
        else:
            handler.assert_awaited_once()
            assert not bridge.pending
    finally:
        mod.BRIDGES.pop(token, None)
        server.should_exit = True
        await task


@pytest.mark.asyncio
async def test_harness_reads_large_fourth_attachment_through_run_owned_tool(monkeypatch, tmp_path):
    from app.api.ai_harness import router
    from app.services.ai import agent_registry
    from app.services.ai import harness_runtime as mod
    from app.services.ai.chat_attachments import ChatAttachment
    from app.services.ai.schemas import AgentRequest

    user = {'tenant_id': 1, 'sub': 'attachment-test', 'is_admin': True, 'roles': ['admin']}
    settings = mod.settings_snapshot()
    settings.update({
        'aiEnabled': True, 'qaEnabled': True, 'apiKey': 'local-test-key',
        'chatModel': 'test-model', 'reasoningModel': 'test-model', 'retryCount': 0,
    })
    settings['rolePolicies'] = []
    monkeypatch.setenv('AI_HARNESS_HOME', str(tmp_path))
    monkeypatch.setenv('AI_HARNESS_NATIVE_SKILLS', 'false')
    monkeypatch.setattr(mod, 'settings_snapshot', lambda: settings)
    monkeypatch.setattr(mod, 'load_persisted_ai_settings', AsyncMock())
    monkeypatch.setattr(agent_registry, 'load_agent_registry', AsyncMock(return_value=dict(
        zip(('skills', 'tools'), agent_registry.load_seed_registry())
    )))

    prefix = b'x' * (768 * 1024 + 4096)
    marker = 'TEST-ONLY-END-OF-ATTACHMENT'
    attachments = []
    for i in range(4):
        path = tmp_path / f"attachment-{i + 1}.txt"
        path.write_bytes(prefix + marker.encode() if i == 3 else b'placeholder')
        attachments.append(ChatAttachment(name=path.name, path=path, content_type='text/plain'))
    body = AgentRequest(message='Read the verification code near the end of the fourth attachment.')
    body.set_attachment_files(tuple(attachments))
    # JSON payloads cannot inject local file pointers or register the tool.
    assert 'attachment_files' not in body.model_dump()
    assert not AgentRequest(message=body.message, attachment_files=[str(path)]).attachment_files

    app = FastAPI()
    app.include_router(router, prefix='/api/v1/ai')
    calls = []

    @app.post('/v1/chat/completions')
    async def model(request: Request):
        payload = await request.json()
        calls.append(payload)
        if len(calls) == 1:
            name = next(
                tool['function']['name'] for tool in payload['tools']
                if mod.tool_alias(mod.READ_ATTACHMENT_TOOL) in tool['function']['name']
            )
            arguments = json.dumps({'file': 4, 'offset': len(prefix)})
            delta = {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'read-file',
                     'type': 'function', 'function': {'name': name, 'arguments': arguments}}]}
            finish = 'tool_calls'
        else:
            content = ' '.join(str(message.get('content')) for message in payload['messages'] if message['role'] == 'tool')
            delta = {'role': 'assistant', 'content': marker if marker in content else 'missing attachment content'}
            finish = 'stop'

        async def stream():
            for choice in ({'delta': delta, 'finish_reason': None}, {'delta': {}, 'finish_reason': finish}):
                payload = {'id': 'attachment-test', 'object': 'chat.completion.chunk', 'created': 0,
                           'model': 'test-model', 'choices': [{'index': 0, **choice}]}
                yield f'data: {json.dumps(payload)}\n\n'
            yield 'data: [DONE]\n\n'
        return StreamingResponse(stream(), media_type='text/event-stream')

    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    monkeypatch.setenv('AI_HARNESS_BRIDGE_URL', f'http://127.0.0.1:{port}/api/v1/ai/harness/mcp')
    settings['baseUrl'] = f'http://127.0.0.1:{port}/v1'
    server = uvicorn.Server(uvicorn.Config(app, log_level='error', lifespan='off'))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(.02)
        result = await mod.harness_runtime.run(body, user=user)
        assert result.answer == marker
        assert len(calls) == 2
        assert 'attachment-4.txt' in str(calls[0]['messages'])
        assert str(tmp_path) not in str(calls[0]['messages'])
        assert marker not in str(calls[0]['messages'])
    finally:
        server.should_exit = True
        await task
