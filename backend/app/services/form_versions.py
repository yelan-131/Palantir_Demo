"""Shared form versions contracts for HTTP and tool callers."""
from __future__ import annotations
import copy
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config_documents import document_read_mode, history_columns, verified_document
from app.core.identifiers import assert_safe_identifier
from app.core.principal import current_tenant_id, current_user_id, ensure_admin
from app.services.design_audit import snapshot_changes
from app.services.form_runtime import _latest_form_version, analytics_publication
from app.services.form_definition import (
    _build_publish_preview,
    _ensure_form_permission,
    _form_payload,
    _form_version_payload,
    _permission_payload,
    _promote_snapshot_config,
    _published_analytics_config,
    _replace_analytics_config,
    _uid,
)


async def preview_form_publish(form_id: int, db: AsyncSession, user: dict, *, source_form_only: bool = False):
    ensure_admin(user)
    from app.models.relational import Form
    tenant_id = current_tenant_id(user)
    form = await db.get(Form, form_id)
    if not form or form.tenant_id != tenant_id:
        raise HTTPException(404, 'Form not found')
    report, _snapshot = await _build_publish_preview(db, tenant_id, form, source_form_only=source_form_only)
    return {'data': {'form_id': form_id, **report}}


async def _publish_workflow_draft(
    db, form, workflow_id: int, user: dict, published_at: str, *, expected_version: int | None = None,
) -> dict:
    from app.models.relational import WorkflowBinding, WorkflowDef, WorkflowDefVersion
    from app.services.workflow_audit import changed_workflow_sections, workflow_structure
    from app.services.workflow_definitions import snapshot_definition
    from app.services.workflow_routing import validate_graph
    from app.services.workflow_views import _definition_config

    config = form.config or {}
    meta = config.get('workflowDesigner') or {}
    if meta.get('draftWorkflowId') != workflow_id:
        raise HTTPException(409, '流程草稿已更新，请刷新后重新发布')
    definition = await db.scalar(select(WorkflowDef).where(
        WorkflowDef.id == workflow_id, WorkflowDef.tenant_id == form.tenant_id,
    ).with_for_update())
    flow = _definition_config(definition)
    source_id = flow.get('formId')
    matches_form = source_id == form.id if source_id is not None else flow.get('formCode') == form.code
    if not definition or definition.status != 'draft' or not matches_form:
        raise HTTPException(409, '找不到此表单可发布的流程草稿')
    if expected_version is not None and definition.version != expected_version:
        raise HTTPException(409, '流程草稿已更新，请重新复核后发布')
    validate_graph(flow, require_cc_recipients=True)

    triggers = flow.get('triggerBindings', [])
    if not isinstance(triggers, list) or any(
        not isinstance(trigger, dict) or not isinstance(trigger.get('action'), str) for trigger in triggers
    ):
        raise HTTPException(422, '流程触发配置无效')
    actions = [trigger['action'] for trigger in triggers]
    if len(set(actions)) != len(actions):
        raise HTTPException(422, '流程触发动作必须唯一')
    for action in actions:
        assert_safe_identifier(action)

    previous_id = meta.get('publishedWorkflowId')
    previous_version = meta.get('publishedVersion')
    previous_id = previous_id if type(previous_id) is int else None
    previous_version = previous_version if type(previous_version) is int else None
    previous = None
    if previous_id is not None and previous_version is not None:
        previous = await db.scalar(select(WorkflowDefVersion).where(
            WorkflowDefVersion.tenant_id == form.tenant_id,
            WorkflowDefVersion.workflow_id == previous_id,
            WorkflowDefVersion.version == previous_version,
        ))
    draft_version = int(definition.version or 1)
    definition.status = 'published'
    definition.version = draft_version + 1
    snapshot_definition(db, definition, published_by=current_user_id(user))
    bindings = (await db.scalars(select(WorkflowBinding).where(
        WorkflowBinding.form_id == form.id, WorkflowBinding.tenant_id == form.tenant_id,
    ).order_by(WorkflowBinding.id).with_for_update())).all()
    for trigger in triggers:
        action = trigger['action']
        binding = next((row for row in bindings if row.trigger_action == action and row.workflow_id == workflow_id), None)
        if binding is None:
            binding = next((row for row in bindings if row.trigger_action == action), None)
        if binding is None:
            binding = WorkflowBinding(tenant_id=form.tenant_id, form_id=form.id, trigger_action=action)
            db.add(binding)
        binding.workflow_id = workflow_id
        binding.enabled = bool(trigger.get('enabled'))
        binding.config = {
            'label': trigger.get('label'),
            'workflowVersion': definition.version,
            'publishedAt': published_at,
            'stateMapping': flow.get('stateMapping'),
        }
    form.config = {**config, 'workflowDesigner': {
        **meta, 'publishedWorkflowId': workflow_id, 'publishedVersion': definition.version, 'publishedAt': published_at,
    }}
    previous_flow = _definition_config(previous)
    return {
        'workflow_id': workflow_id,
        'name': definition.name,
        'previous_workflow_id': previous_id,
        'previous_version': previous_version,
        'draft_version': draft_version,
        'version': definition.version,
        'changes': {
            'before': workflow_structure(previous_flow) if previous is not None else None,
            'after': workflow_structure(flow),
            'sections': changed_workflow_sections(previous_flow, flow),
        },
    }


async def publish_form(form_id: int, db: AsyncSession, user: dict, *,
                       defer_commit: bool = False, workflow_draft_id: int | None = None,
                       workflow_draft_version: int | None = None, source_form_only: bool = False):
    ensure_admin(user)
    from app.models.relational import Form, FormVersion
    tenant_id = current_tenant_id(user)
    form = await db.get(Form, form_id)
    if not form or form.tenant_id != tenant_id:
        raise HTTPException(404, 'Form not found')
    from app.services.field_uniqueness import lock
    await lock(db, tenant_id)
    await db.refresh(form)
    now = datetime.now()
    published_at = now.isoformat()
    workflow = None
    async with db.begin_nested():
        if workflow_draft_id is not None:
            workflow = await _publish_workflow_draft(db, form, workflow_draft_id, user, published_at,
                                                     expected_version=workflow_draft_version)
        report, snapshot = await _build_publish_preview(db, tenant_id, form, source_form_only=source_form_only)
        if report['blocking_count'] > 0:
            raise HTTPException(409, {'message': 'Publish blocked by incompatible form changes', 'report': report})
    latest = await _latest_form_version(db, tenant_id, form_id)
    published_analytics = _published_analytics_config(form, latest) if source_form_only else None
    if published_analytics is not None:
        analytics_version, analytics_at = (analytics_publication(latest, published_analytics if latest else form.config or {})
                                           if isinstance(published_analytics.get('analyticsDesign'), dict) else (None, None))
        report.update(scope='source_form', analytics_published_version=analytics_version, analytics_published_at=analytics_at)
    snapshot = _promote_snapshot_config(snapshot, published_at, report['next_version'], published_analytics=published_analytics)
    from app.services.designer_permissions import sync_published
    await sync_published(db, form, snapshot['form']['config'])
    from app.models.relational import FormPermission
    snapshot['permissions'] = [_permission_payload(row) for row in (await db.scalars(select(FormPermission).where(FormPermission.tenant_id == tenant_id, FormPermission.form_id == form_id))).all()]
    version = FormVersion(tenant_id=tenant_id, form_id=form.id, version=report['next_version'], status='published', snapshot=snapshot, impact_report=report, published_by=_uid(user), published_at=now)
    form.status = 'published'
    config = snapshot['form']['config']
    if source_form_only:
        config = dict(config)
        _replace_analytics_config(config, form.config or {})
    form.config = config
    db.add(version)
    from app.services.records import change_audit

    audit_values = {
        'form_name': form.name, 'version': version.version, 'previous_version': report['latest_version'],
        'impact_report': report,
        'changes': snapshot_changes((latest.snapshot or {}) if latest else {}, snapshot),
    }
    if workflow:
        audit_values['workflow'] = workflow
    await change_audit(
        db, tenant_id=tenant_id, user_id=current_user_id(user),
        action='publish', resource_type='form', resource_id=form_id, new_values=audit_values,
    )
    if not defer_commit:
        await db.commit()
    await db.refresh(version)
    return {'data': _form_version_payload(version)}


def _form_version_summary(version, mode) -> dict:
    if mode == "jsonb" and version.summary is not None:
        counts = version.summary
    else:
        snapshot = version.original if isinstance(version.original, dict) else {}
        counts = {key: len(snapshot[name]) if isinstance(snapshot.get(name), list) else 0
                  for key, name in (("field_count", "fields"), ("layout_count", "layouts"))}
        verified_document(counts, version.summary, mode, table="form_versions",
                          tenant_id=version.tenant_id, row_id=version.id)
    return {
        'id': version.id,
        'tenant_id': getattr(version, 'tenant_id', None),
        'form_id': version.form_id,
        'version': version.version,
        'status': version.status,
        **counts,
        'published_by': version.published_by,
        'published_at': version.published_at.isoformat() if version.published_at else None,
        'created_at': version.created_at.isoformat() if version.created_at else None,
        'updated_at': version.updated_at.isoformat() if version.updated_at else None,
    }


_FIELD_RESTORE = ('label', 'field_type', 'required', 'visible_in_list', 'visible_in_form', 'searchable', 'sortable', 'archived', 'default_value', 'enum_values', 'validation', 'ui_config', 'sort_order')


def _published_config_as_draft(snapshot: dict) -> dict:
    config = copy.deepcopy(((snapshot or {}).get('form') or {}).get('config') or {})
    config['viewConfigDraft'] = copy.deepcopy(config.get('viewConfig') or {})
    config['permissionDesignDraft'] = copy.deepcopy(config.get('permissionDesign') or {'roles': {}})
    if 'analyticsDesign' in config:
        config['analyticsDesignDraft'] = copy.deepcopy(config['analyticsDesign'])
    meta = dict(config.get('workflowDesigner') or {})
    meta.pop('draftWorkflowId', None)
    config['workflowDesigner'] = meta
    return config


async def _restore_fields(db, form, snapshot: dict):
    from app.models.relational import FormField
    from sqlalchemy import select
    current = (await db.scalars(select(FormField).where(FormField.form_id == form.id, FormField.tenant_id == form.tenant_id))).all()
    by_id = {field.id: field for field in current}
    by_name = {field.field_name: field for field in current}
    for payload in snapshot.get('fields') or []:
        if not isinstance(payload, dict) or not payload.get('field_name'):
            continue
        field = by_id.get(payload.get('id')) or by_name.get(payload['field_name'])
        if field is None:
            field = FormField(tenant_id=form.tenant_id, form_id=form.id, field_name=str(payload['field_name']), label=str(payload.get('label') or payload['field_name']))
            db.add(field)
            by_name[field.field_name] = field
        for key in _FIELD_RESTORE:
            if key in payload:
                setattr(field, key, payload[key])


async def _restore_layouts(db, form, snapshot: dict):
    from app.models.relational import FormLayout
    from sqlalchemy import select
    current = (await db.scalars(select(FormLayout).where(FormLayout.form_id == form.id, FormLayout.tenant_id == form.tenant_id))).all()
    by_type = {layout.layout_type: layout for layout in current}
    for payload in snapshot.get('layouts') or []:
        if not isinstance(payload, dict) or not payload.get('layout_type'):
            continue
        layout = by_type.get(payload['layout_type'])
        if layout is None:
            layout = FormLayout(tenant_id=form.tenant_id, form_id=form.id, layout_type=str(payload['layout_type']), config=payload.get('config') or {})
            db.add(layout)
            by_type[layout.layout_type] = layout
        else:
            layout.config = payload.get('config') or {}


async def restore_form_draft(form_id: int, db: AsyncSession, user: dict, version_number: int | None = None):
    ensure_admin(user)
    from app.models.relational import Form, FormVersion
    form = await db.get(Form, form_id)
    if not form or form.tenant_id != current_tenant_id(user):
        raise HTTPException(404, 'Form not found')
    if version_number is None:
        version = await _latest_form_version(db, form.tenant_id, form_id)
    else:
        version = await db.scalar(select(FormVersion).where(FormVersion.form_id == form_id, FormVersion.tenant_id == form.tenant_id, FormVersion.version == version_number, FormVersion.status.in_(['published', 'active'])))
    if not version:
        raise HTTPException(409 if version_number is None else 404, '当前没有可恢复的已发布版本' if version_number is None else 'Form version not found')
    snapshot = version.snapshot or {}
    await _restore_fields(db, form, snapshot)
    await _restore_layouts(db, form, snapshot)
    form.config = _published_config_as_draft(snapshot)
    await db.commit()
    await db.refresh(form)
    return {'data': _form_payload(form)}


async def list_form_versions(form_id: int, db: AsyncSession, user: dict):
    from app.models.relational import Form, FormVersion
    tenant_id = current_tenant_id(user)
    form = await db.get(Form, form_id)
    if not form or form.tenant_id != tenant_id:
        raise HTTPException(404, 'Form not found')
    await _ensure_form_permission(db, user, form_id, 'view')
    mode = document_read_mode("form")
    version = FormVersion
    query = select(
        version.id, version.tenant_id, version.form_id, version.version, version.status,
        version.published_by, version.published_at, version.created_at, version.updated_at,
        *history_columns(version.snapshot, mode),
    ).where(version.form_id == form_id, version.tenant_id == tenant_id).order_by(version.version.desc())
    return {"data": [_form_version_summary(row, mode) for row in await db.execute(query)]}


async def get_form_version(form_id: int, version_number: int, db: AsyncSession, user: dict):
    from app.models.relational import Form, FormVersion
    tenant_id = current_tenant_id(user)
    form = await db.get(Form, form_id)
    if not form or form.tenant_id != tenant_id:
        raise HTTPException(404, 'Form not found')
    await _ensure_form_permission(db, user, form_id, 'view')
    version = await db.scalar(select(FormVersion).where(FormVersion.form_id == form_id, FormVersion.tenant_id == tenant_id, FormVersion.version == version_number))
    if not version:
        raise HTTPException(404, 'Form version not found')
    return {'data': _form_version_payload(version)}

