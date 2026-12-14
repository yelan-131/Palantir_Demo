"""Published object instances and scoped links over business records."""

import hashlib
import hmac
import json
import math
from dataclasses import dataclass, replace
from typing import Any

from fastapi import HTTPException
from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.orm import selectinload

from app.config import settings
from app.core.permissions import allowed_form_fields
from app.core.principal import current_tenant_id, current_user_id
from app.models.relational import (
    DataSource, Form, MappedFormSyncBinding, OntologyMapping, OntologyObject, OntologyObjectSource,
    OntologyRecordLink, OntologyRecordMetadata, OntologyRelation, OntologyRelationRule, OntologySourceProperty,
)
from app.services import field_uniqueness, form_files, form_rules, records
from app.services.asset_storage import Asset
from app.services.designer_permissions import field_settings, require_action
from app.services.form_application_lifecycle import guard_edit
from app.services.form_rules import config as field_config
from app.services.form_runtime import _field_proxy_from_payload, _latest_form_version
from app.services.form_schemas import DynamicRecordUpdate
from app.services.form_workflow_start import _protect_pending_form_record
from app.services.ontology_record_filters import OntologyRecordFilter, compile_record_filters
from app.services.ontology_interfaces import MAX_CATALOG_ID, business_date
from app.services.ontology_link_policy import (
    check_cardinality, check_relations_for, effective, link_proofs, new_proof, public_proof, single_target,
)
from app.services.ontology_service import log_ontology_action, record_bindings, record_link
from app.services.static_options import parse_options
from app.services.workflow_field_policy import current_policy


_KEY_TYPES = {"string": "text", "text": "text", "integer": "integer", "int": "integer"}
_EDIT_TEXT_TYPES = {"string", "text", "code", "date", "datetime"}
_EDIT_INTEGER_TYPES = {"integer", "int"}
_EDIT_DECIMAL_TYPES = {"number", "decimal", "float"}
_EDIT_VALUE_TYPES = {
    **dict.fromkeys(_EDIT_TEXT_TYPES, (str,)),
    **dict.fromkeys(_EDIT_INTEGER_TYPES, (int,)),
    **dict.fromkeys(_EDIT_DECIMAL_TYPES, (int, float)),
    "enum": (str, int, float),
    "boolean": (bool,),
}
_EDIT_SETTINGS = {"min", "max", "precision", "maxLength", "unit", "checkedText", "uncheckedText", "dateMode"}
_LINK_PREVIEW_LIMIT = 20
MAX_KEY_LENGTH = 200


@dataclass(frozen=True)
class RecordView:
    object_type: OntologyObject
    form: Form
    form_version: int
    fields: list
    key_field: str
    properties: dict[str, str]
    mode: str = "union"
    supplements: tuple["RecordView", ...] = ()

    @property
    def key_properties(self) -> set[str]:
        return {code for code, field in self.properties.items() if field == self.key_field}

    @property
    def form_info(self) -> dict:
        return {"id": self.form.id, "code": self.form.code, "name": self.form.name}


async def _published_type(db, tenant_id, *, object_id=None, code=None) -> OntologyObject:
    if object_id is not None and not 0 < object_id <= MAX_CATALOG_ID:
        raise HTTPException(404, "未找到已发布的对象类型")
    obj = await db.scalar(select(OntologyObject).options(selectinload(OntologyObject.fields)).where(
        OntologyObject.tenant_id == tenant_id,
        OntologyObject.status == "published",
        OntologyObject.id == object_id if object_id is not None else OntologyObject.code == code,
    ))
    if not obj:
        raise HTTPException(404, "未找到已发布的对象类型")
    return obj


async def _view_for_binding(db, user, obj, binding, *, require_view=True) -> RecordView:
    form = await records.resolve_form(db, user, form_id=binding["form_id"])
    if require_view:
        await records.require_form_permission(db, user, form.id, "view")
    version = await _latest_form_version(db, form.tenant_id, form.id)
    if form.status != "published" or version is None:
        raise HTTPException(409, "对象记录来源需要已发布的业务表单")
    fields = [_field_proxy_from_payload(field) for field in (version.snapshot or {}).get("fields", []) if isinstance(field, dict)]
    available = {field.field_name: field for field in fields if not field.archived}
    key_field = available.get(binding["key_field"])
    if not key_field or str(key_field.field_type).lower() not in _KEY_TYPES:
        raise HTTPException(422, "对象主键必须是已发布的文本或整数字段")
    unique = (field_config(key_field).get("rules") or {}).get("unique") or {}
    conditions = unique.get("conditions") or {}
    if (not unique.get("enabled") or unique.get("conditionGroups")
            or set(conditions) - {"strategy"} or conditions.get("strategy", "form") not in {"form", "global"}):
        raise HTTPException(422, "请为对象主键启用无条件的单字段唯一规则并发布表单")

    codes = {field.code for field in obj.fields if field.status == "published"}
    properties = binding.get("property_fields")
    if properties is None:
        properties = {code: code for code in sorted(codes) if code in available}
    if not set(properties).issubset(codes) or not set(properties.values()).issubset(available):
        raise HTTPException(422, "对象属性映射包含未发布或不存在的字段")
    if key_field.field_name not in properties.values():
        raise HTTPException(422, "请把表单主键映射到对象属性")
    return RecordView(obj, form, version.version, fields, key_field.field_name, properties, binding.get("mode") or "union")


async def _active_views(db, user, obj, *, require_view=True) -> list[RecordView]:
    """Views over every record source; sources the user cannot view are skipped unless none remain."""
    bindings = record_bindings(obj)
    if not bindings:
        raise HTTPException(409, "此对象类型尚未绑定记录来源")
    views, denied = [], None
    for binding in bindings:
        try:
            views.append(await _view_for_binding(db, user, obj, binding, require_view=require_view))
        except HTTPException as exc:
            if exc.status_code != 403 or len(bindings) == 1:
                raise
            denied = exc
    primary = [view for view in views if view.mode == "union"]
    if not primary:
        raise denied or HTTPException(409, "请绑定可提供对象实例的记录来源")
    additional = tuple(view for view in views if view.mode == "supplement")
    return [replace(view, supplements=additional) for view in primary] if additional else primary


async def _saved_sync_forms(db, tenant_id, obj) -> set[int]:
    return set((await db.scalars(select(MappedFormSyncBinding.form_id).where(
        MappedFormSyncBinding.tenant_id == tenant_id,
        MappedFormSyncBinding.object_code == obj.code,
    ))).all())


def _key_kind(view: RecordView) -> str | None:
    return next((_KEY_TYPES.get(str(field.field_type).lower()) for field in view.fields if field.field_name == view.key_field), None)


async def _require_distinct_keys(db, view: RecordView, others: list[RecordView]):
    if not others:
        return
    keys = set()
    async for raw in records.iter_raw(db, view.form, fields=view.fields):
        if raw.get("status") not in {"draft", "archived"} and (key := _key(raw["data"].get(view.key_field))) is not None:
            keys.add(key)
    for other in others:
        async for raw in records.iter_raw(db, other.form, fields=other.fields):
            key = _key(raw["data"].get(other.key_field))
            if raw.get("status") not in {"draft", "archived"} and key in keys:
                raise HTTPException(409, f"记录来源之间存在重复主键「{key}」，同一对象的主键必须唯一")


async def _require_links_kept(db, user, obj, view: RecordView, others: list[RecordView]):
    """Every target source of an outgoing match rule must stay reachable from the saved source."""
    relations = (await db.scalars(select(OntologyRelation).where(
        OntologyRelation.tenant_id == obj.tenant_id, OntologyRelation.status == "published",
        OntologyRelation.source_object_code == obj.code,
    ))).all()
    for rel in relations:
        if not (link := record_link(rel)):
            continue
        if rel.target_object_code == obj.code:
            targets = [*others, view]
        else:
            try:
                target_type = await _published_type(db, obj.tenant_id, code=rel.target_object_code)
                targets = [await _view_for_binding(db, user, target_type, binding, require_view=False)
                           for binding in record_bindings(target_type) if binding.get("mode") != "supplement"]
            except HTTPException:
                continue
        if not all(_valid_link(view, target, link) for target in targets):
            name = next((field.name for field in obj.fields if field.code == link["source_field"]), link["source_field"])
            raise HTTPException(422, f"关系「{rel.name}」按对象属性「{name}」匹配，请在此来源中映射该属性，且字段类型与目标主键一致")


async def _save_source(db, user, obj, view: RecordView, source: OntologyObjectSource | None) -> OntologyObjectSource:
    tenant_id = obj.tenant_id
    other_sources = [item for item in obj.sources if item is not source]
    if any(item.form_id == view.form.id for item in other_sources):
        raise HTTPException(409, "该表单已是此对象的记录来源")
    saved_forms = await _saved_sync_forms(db, tenant_id, obj)
    if saved_forms - {view.form.id} - {item.form_id for item in other_sources}:
        raise HTTPException(409, "对象的已保存同步配置使用了其他来源表单")
    current = next((item for item in record_bindings(obj) if source and item["id"] == source.id), None)
    if current and current.get("mode", "union") != view.mode:
        raise HTTPException(409, "已有来源不能直接切换用途，请先核对依赖并移除来源")
    if current and current["form_id"] in saved_forms and (current["key_field"] != view.key_field or any(
        view.properties.get(code) != field for code, field in current["property_fields"].items()
    )):
        raise HTTPException(409, "请先处理依赖现有主键和属性映射的已保存同步配置")

    others = [await _view_for_binding(db, user, obj, binding, require_view=False)
              for binding in record_bindings(obj) if source is None or binding["id"] != source.id]
    if any(other.key_properties != view.key_properties or _key_kind(other) != _key_kind(view) for other in others):
        raise HTTPException(422, "同一对象的记录来源须把主键映射到相同的对象属性，且主键类型一致")
    primary = [other for other in others if other.mode == "union"]
    if view.mode == "supplement":
        if not primary:
            raise HTTPException(422, "请先添加提供对象记录的来源")
        if not (view.properties.keys() - view.key_properties):
            raise HTTPException(422, "补充来源至少需要一个主键以外的属性")
    else:
        await _require_links_kept(db, user, obj, view, primary)
        await _require_distinct_keys(db, view, primary)
    for other in others:
        if "supplement" in {view.mode, other.mode}:
            conflicts = (view.properties.keys() & other.properties.keys()) - view.key_properties
            if conflicts:
                raise HTTPException(409, f"属性「{'、'.join(sorted(conflicts))}」已有来源，不能重复提供")

    fields = {field.code: field for field in obj.fields}
    if source is None:
        source = OntologyObjectSource(
            tenant_id=tenant_id, form_id=view.form.id, key_field=view.key_field, created_by=current_user_id(user),
            position=max((item.position for item in obj.sources), default=-1) + 1, properties=[],
        )
        obj.sources.append(source)
    source.form_id, source.key_field, source.updated_by = view.form.id, view.key_field, current_user_id(user)
    existing = {prop.field.code: prop for prop in source.properties}
    for code, prop in existing.items():
        if code not in view.properties:
            source.properties.remove(prop)
    for code, form_field in view.properties.items():
        if code in existing:
            existing[code].form_field = form_field
        else:
            source.properties.append(OntologySourceProperty(field=fields[code], form_field=form_field))
    await db.flush()
    _set_source_mode(obj, source, view.mode)
    await check_relations_for(db, user, {obj.code})
    return source


def _set_source_mode(obj, source, mode):
    metadata = obj.metadata_json or {}
    mapping = dict(metadata.get("supplement_sources") or {})
    if mode == "supplement":
        mapping[str(source.id)] = source.form_id
    else:
        mapping.pop(str(source.id), None)
    if mapping != (metadata.get("supplement_sources") or {}):
        obj.metadata_json = {**metadata, "supplement_sources": mapping}


async def _log_sources(db, user, obj, action):
    await log_ontology_action(
        db, tenant_id=obj.tenant_id, action=action, resource_type="ontology_object",
        resource_id=obj.id, actor_id=current_user_id(user), detail={"record_sources": record_bindings(obj)},
    )


async def set_record_binding(db, user, object_id, body) -> OntologyObject:
    """Configure the only record source; objects with several sources use the source endpoints."""
    tenant_id = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant_id)
    obj = await _published_type(db, tenant_id, object_id=object_id)
    view = await _view_for_binding(db, user, obj, body)
    if len(obj.sources) > 1:
        raise HTTPException(409, "对象已绑定多个记录来源，请在来源列表中修改")
    await _save_source(db, user, obj, view, obj.sources[0] if obj.sources else None)
    await _log_sources(db, user, obj, "set_record_binding")
    return obj


def _object_source(obj, source_id) -> OntologyObjectSource:
    source = next((item for item in obj.sources if item.id == source_id), None)
    if source is None:
        raise HTTPException(404, "记录来源不存在")
    return source


async def add_record_source(db, user, object_id, body) -> OntologyObject:
    tenant_id = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant_id)
    obj = await _published_type(db, tenant_id, object_id=object_id)
    await _save_source(db, user, obj, await _view_for_binding(db, user, obj, body), None)
    await _log_sources(db, user, obj, "add_record_source")
    return obj


async def update_record_source(db, user, object_id, source_id, body) -> OntologyObject:
    tenant_id = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant_id)
    obj = await _published_type(db, tenant_id, object_id=object_id)
    source = _object_source(obj, source_id)
    if not body.get("mode"):
        body = {**body, "mode": next(item.get("mode") for item in record_bindings(obj) if item["id"] == source_id)}
    await _save_source(db, user, obj, await _view_for_binding(db, user, obj, body), source)
    await _log_sources(db, user, obj, "update_record_source")
    return obj


async def delete_record_source(db, user, object_id, source_id) -> OntologyObject:
    tenant_id = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant_id)
    obj = await _published_type(db, tenant_id, object_id=object_id)
    source = _object_source(obj, source_id)
    if source.form_id in await _saved_sync_forms(db, tenant_id, obj):
        raise HTTPException(409, "该来源表单仍被已保存的同步配置使用，请先处理该配置")
    remaining = [item for item in record_bindings(obj) if item["id"] != source.id]
    if remaining and all(item.get("mode") == "supplement" for item in remaining):
        raise HTTPException(409, "请先移除补充属性来源，保留至少一个提供实例的来源")
    if not remaining:
        constrained = await db.scalar(select(OntologyRelation.id).where(
            OntologyRelation.tenant_id == tenant_id, OntologyRelation.status == "published",
            or_(OntologyRelation.source_object_code == obj.code, OntologyRelation.target_object_code == obj.code),
            OntologyRelation.metadata_json["cardinality"].as_string().in_(("one_to_one", "one_to_many", "many_to_one")),
        ).limit(1))
        if constrained:
            raise HTTPException(409, "最后一个来源仍用于关系基数校验，请先移除限制或添加其他来源")
    _set_source_mode(obj, source, "union")
    obj.sources.remove(source)
    await db.flush()
    await _log_sources(db, user, obj, "delete_record_source")
    return obj


def _field_kind(view: RecordView, property_code: str) -> str | None:
    field_name = view.properties.get(property_code)
    return next((_KEY_TYPES.get(str(field.field_type).lower()) for field in view.fields if field.field_name == field_name), None)


def _valid_link(source: RecordView, target: RecordView, link: dict) -> bool:
    source_kind = _field_kind(source, link["source_field"])
    return (source_kind is not None and link["target_field"] in target.key_properties
            and source_kind == _field_kind(target, link["target_field"]))


async def set_record_link(db, user, relation_id, link) -> OntologyRelation:
    tenant_id = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant_id)
    rel = await db.scalar(select(OntologyRelation).where(
        OntologyRelation.id == relation_id, OntologyRelation.tenant_id == tenant_id,
        OntologyRelation.status == "published",
    ))
    if not rel:
        raise HTTPException(404, "未找到已发布的关系类型")
    source_type = await _published_type(db, tenant_id, code=rel.source_object_code)
    target_type = await _published_type(db, tenant_id, code=rel.target_object_code)
    sources = await _active_views(db, user, source_type)
    targets = await _active_views(db, user, target_type)
    if not all(_valid_link(source, target, link) for source in sources for target in targets):
        raise HTTPException(422, "来源属性与目标主键必须是同类型的已映射文本或整数属性")
    source_field = next(field for field in source_type.fields if field.code == link["source_field"])
    target_field = next(field for field in target_type.fields if field.code == link["target_field"])
    rule = next((rule for rule in rel.rules if rule.rule_type == "property_match"), None)
    if rule is None:
        rule = OntologyRelationRule(tenant_id=tenant_id, rule_type="property_match", created_by=current_user_id(user))
        rel.rules.append(rule)
    rule.source_field, rule.target_field = source_field, target_field
    await db.flush()
    await check_cardinality(db, user, rel)
    await log_ontology_action(
        db, tenant_id=tenant_id, action="set_record_link", resource_type="ontology_relation",
        resource_id=rel.id, actor_id=current_user_id(user), detail=link,
    )
    return rel


def _key(value: Any) -> str | None:
    if isinstance(value, str):
        return value if value.strip() and len(value) <= MAX_KEY_LENGTH else None
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else None


async def _iter_instances(db, user, view, *, filter_field=None, filter_value=None, on_incomplete=None):
    cache = {}
    if view.supplements and filter_field is None:
        # A page or a set search may scan many rows. Index each secondary source once.
        for other in view.supplements:
            index = {}
            async for record, hidden, _ in _iter_instances(db, user, other, on_incomplete=on_incomplete):
                key = record["key"]
                index[key] = (record, hidden) if key not in index else None
            cache[("supplements", other.form.id)] = index
    equals = (filter_field, filter_value) if filter_field else None
    async for raw in records.iter_raw(db, view.form, fields=view.fields, equals=equals):
        projected = await _project_instance(db, user, view, raw, cache, filter_field=filter_field, filter_value=filter_value)
        if projected is not None:
            item, masked = projected
            yield item, masked, raw
        elif on_incomplete and raw.get("status") not in {"draft", "archived"}:
            on_incomplete("部分来源记录无法核对，结果仅覆盖当前可读范围。")


async def _project_instance(db, user, view, raw, cache, *, filter_field=None, filter_value=None):
    if raw.get("status") in {"draft", "archived"}:
        return None
    key = _key(raw["data"].get(view.key_field))
    if key is None or (filter_field and _key(raw["data"].get(filter_field)) != filter_value):
        return None
    if not await records.record_allowed(db, user, view.form, "view", raw, cache=cache):
        return None
    projected = await records.project_record(db, user, view.form, raw, view.fields, cache=cache)
    states = projected.get("field_states", {})
    masked = {field for field, state in states.items() if state.get("masked")}
    hidden_fields = {name for name in view.properties.values() if not states.get(name, {}).get("visible", False)}
    data = {name: value for name, value in projected["data"].items() if name not in hidden_fields}
    if (_key(data.get(view.key_field)) != key or view.key_field in masked
            or (filter_field and (filter_field in masked or _key(data.get(filter_field)) != filter_value))):
        return None
    values = {code: data[field] for code, field in view.properties.items() if field in data}
    masked_codes = {code for code, field in view.properties.items() if field in masked}
    item = {"instance_id": stable_identity(view, raw), "key": key, "values": values, "updated_at": projected.get("updated_at")}
    for other in view.supplements:
        index = cache.get(("supplements", other.form.id))
        if index is None:
            matches = [(record, hidden) async for record, hidden, _ in _iter_instances(
                db, user, other, filter_field=other.key_field, filter_value=key,
            )]
            match = matches[0] if len(matches) == 1 else None
            ambiguous = len(matches) > 1
        else:
            match = index.get(key)
            ambiguous = key in index and match is None
        if ambiguous:
            raise HTTPException(409, "同一补充来源存在重复主键，请核对后再读取对象")
        if match is None:
            continue
        record, hidden = match
        masked_codes.update(hidden - other.key_properties)
        for code in other.properties.keys() - other.key_properties:
            if code in hidden and code not in record["values"]:
                continue
            if code in values:
                raise HTTPException(409, "对象属性存在多个权威来源，请核对属性映射")
            values[code] = record["values"].get(code)
            if code not in hidden:
                item.setdefault("supplemental_sources", {})[code] = other.form_info
    if masked_codes & values.keys():
        item["masked_fields"] = sorted(masked_codes & values.keys())
    # Internally distinguish a hidden field from a readable, empty optional reference.
    # Hidden property names must not be added to the public list of masked fields.
    masked_codes.update(code for code, field in view.properties.items() if field in hidden_fields)
    return item, masked_codes


async def _iter_object_instances(db, user, views, *, key=None, on_incomplete=None):
    for view in views:
        filters = {"filter_field": view.key_field, "filter_value": key} if key is not None else {}
        async for item, masked, raw in _iter_instances(db, user, view, on_incomplete=on_incomplete, **filters):
            yield view, item, masked, raw


async def list_instances(
    db, user, object_id, *, q, page, page_size, exact_name_fields: tuple[str, ...] | None = None,
    filters: list[OntologyRecordFilter] | None = None,
) -> dict:
    obj = await _published_type(db, current_tenant_id(user), object_id=object_id)
    views = await _active_views(db, user, obj)
    predicates = compile_record_filters(obj.fields, filters) if filters else ()
    query = q.strip().casefold() if q else ""
    offset = (page - 1) * page_size
    total, items = 0, []
    async for view, item, masked, _ in _iter_object_instances(db, user, views):
        if not all(predicate(item, masked) for predicate in predicates):
            continue
        if len(views) > 1:
            item["binding_form"] = view.form_info
        if query and exact_name_fields is not None:
            visible_names = (item["values"].get(code) for code in exact_name_fields if code not in masked)
            if query != item["key"].strip().casefold() and not any(
                isinstance(value, str) and query == value.strip().casefold() for value in visible_names
            ):
                continue
        elif query and query not in item["key"].casefold() and not any(
            code not in masked and isinstance(value, (str, int, float)) and query in str(value).casefold()
            for code, value in item["values"].items()
        ):
            continue
        if offset <= total < offset + page_size:
            items.append(item)
        total += 1
    result = {"items": items, "total": total, "page": page, "page_size": page_size, "binding_form": views[0].form_info}
    if len(views) > 1:
        result["binding_forms"] = [view.form_info for view in views]
    return result


async def _related_records(db, user, view, item, masked, rel, explicit_links, *, outgoing: bool) -> dict | None:
    link = record_link(rel)
    if not link and not explicit_links:
        return None
    tenant_id = view.object_type.tenant_id
    related_code = rel.target_object_code if outgoing else rel.source_object_code
    related = await _published_type(db, tenant_id, code=related_code)
    section = {
        "id": rel.id, "code": rel.code, "name": rel.name, "direction": "outgoing" if outgoing else "incoming",
        "related_object_id": related.id, "related_object_name": related.name,
        "state": "unbound", "total": 0, "records": [],
    }
    try:
        others = await _active_views(db, user, related)
    except HTTPException as exc:
        if exc.status_code not in {403, 404, 409, 422}:
            raise
        section["state"] = "restricted" if exc.status_code == 403 else "unbound"
        return section if link else None

    explicit_records = {}
    views_by_form = {other.form.id: other for other in others}
    cache = {}
    for explicit_link, proof in explicit_links:
        endpoint = _link_endpoint(explicit_link, source=not outgoing)
        record = await _read_link_endpoint(db, user, views_by_form, endpoint, cache)
        if record is not None:
            explicit_records[endpoint[:2]] = {
                **record, "link_id": explicit_link.id, "origin": "manual", **public_proof(proof, user.get("is_admin")),
            }

    if link:
        await _match_related_records(db, user, view, item, masked, others, link, explicit_records, section, outgoing=outgoing)
    if single_target(rel, outgoing) and section["total"] + len(explicit_records) > 1:
        section.pop("evidence", None)
        section.update(state="ambiguous", records=[], total=section["total"] + len(explicit_records))
        return section
    if not explicit_records:
        return section if link else None

    # A rule match and an explicit link between the same endpoints share one edge.
    rule_records = section["records"]
    rule_total = section["total"] if section["state"] == "matched" else 0
    evidence = section.get("evidence")
    if evidence and any("evidence" not in record for record in explicit_records.values()):
        section.pop("evidence")
        for record in rule_records:
            record["evidence"] = evidence
    section.update(
        state="matched",
        total=len(explicit_records) + rule_total,
        records=[*explicit_records.values(), *rule_records][:_LINK_PREVIEW_LIMIT],
    )
    return section


async def _match_related_records(db, user, view, item, masked, others, link, explicit_records, section, *, outgoing):
    others = [other for other in others if _valid_link(*((view, other) if outgoing else (other, view)), link)]
    if not others:
        return
    own_property = link["source_field" if outgoing else "target_field"]
    other_property = link["target_field" if outgoing else "source_field"]
    if own_property in masked or own_property not in item["values"]:
        section["state"] = "restricted"
        return
    value = _key(item["values"][own_property])
    section["state"] = "missing"
    if value is None:
        return
    matched_explicit = []
    for other in others:
        async for record, _masked, raw in _iter_instances(
            db, user, other, filter_field=other.properties[other_property], filter_value=value,
        ):
            section["total"] += 1
            explicit = explicit_records.get((other.form.id, raw["id"]))
            if explicit is not None:
                matched_explicit.append(explicit)
            elif len(section["records"]) < _LINK_PREVIEW_LIMIT:
                section["records"].append(record)
    if outgoing and section["total"] > 1:
        section.update(state="ambiguous", records=[])
    elif section["total"]:
        section["state"] = "matched"
        # Both projected endpoint values were checked against this lookup key.
        evidence = {
            "source_field": link["source_field"], "source_value": value,
            "target_field": link["target_field"], "target_value": value,
        }
        section["evidence"] = evidence
        section["total"] -= len(matched_explicit)
        for explicit in matched_explicit:
            explicit["evidence"] = evidence


async def _mapped_sources(db, view, visible_codes) -> dict:
    rows = (await db.execute(select(OntologyMapping, DataSource).join(
        MappedFormSyncBinding, and_(
            MappedFormSyncBinding.tenant_id == OntologyMapping.tenant_id,
            MappedFormSyncBinding.object_code == OntologyMapping.target_object_code,
            MappedFormSyncBinding.entity_name == OntologyMapping.source_entity,
        ),
    ).join(DataSource, and_(DataSource.id == MappedFormSyncBinding.source_id, DataSource.tenant_id == OntologyMapping.tenant_id)).where(
        OntologyMapping.tenant_id == view.object_type.tenant_id,
        OntologyMapping.target_object_code == view.object_type.code,
        OntologyMapping.target_field_code.in_(visible_codes),
        OntologyMapping.status.in_(("approved", "published")),
        MappedFormSyncBinding.form_id == view.form.id,
    ))).all()
    grouped = {}
    for mapping, source in rows:
        if mapping.source_system == str(source.id):
            grouped.setdefault(mapping.target_field_code, []).append({
                "source_id": source.id, "source_name": source.name, "source_entity": mapping.source_entity,
                "source_field": mapping.source_field,
            })
    return {code: origins[0] for code, origins in grouped.items() if len(origins) == 1}


async def _find_instance(db, user, views, key):
    match = None
    async for row in _iter_object_instances(db, user, views, key=key):
        if match is not None:
            raise HTTPException(409, "存在多条同主键的对象记录")
        match = row
    if match is None:
        raise HTTPException(404, "未找到对象实例")
    return match


def _link_endpoint(link, *, source):
    if source:
        return link.source_form_id, link.source_record_id, link.source_created_at
    return link.target_form_id, link.target_record_id, link.target_created_at


async def _read_link_endpoint(db, user, views_by_form, endpoint, cache):
    form_id, record_id, created_at = endpoint
    view = views_by_form.get(form_id)
    if view is None:
        return None
    try:
        raw = await records.read_raw(db, view.form, record_id, fields=view.fields)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return None
    if _record_creation_identity(raw) != created_at:
        return None
    projected = await _project_instance(db, user, view, raw, cache)
    return projected[0] if projected else None


async def _link_relation(db, tenant_id, relation_id):
    relation = await db.scalar(select(OntologyRelation).where(
        OntologyRelation.tenant_id == tenant_id,
        OntologyRelation.id == relation_id,
        OntologyRelation.status == "published",
    ).with_for_update())
    if relation is None:
        raise HTTPException(404, "未找到已发布的关系类型")
    return relation


def link_identity(side, view, raw):
    return {f"{side}_form_id": view.form.id, f"{side}_record_id": raw["id"],
            f"{side}_created_at": _record_creation_identity(raw)}


async def add_explicit_link(db, user, relation_id, source_key, target_key, *, proof=None, proposal=None,
                            source_ref=None, target_ref=None):
    tenant_id = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant_id)
    relation = await _link_relation(db, tenant_id, relation_id)
    source = await _published_type(db, tenant_id, code=relation.source_object_code)
    target = await _published_type(db, tenant_id, code=relation.target_object_code)
    source_view, _, _, source_raw = await _find_instance(db, user, await _active_views(db, user, source), source_key)
    target_view, _, _, target_raw = await _find_instance(db, user, await _active_views(db, user, target), target_key)
    if ((source_ref and stable_identity(source_view, source_raw) != source_ref)
            or (target_ref and stable_identity(target_view, target_raw) != target_ref)):
        raise HTTPException(409, "关联端点已变化，请刷新对象后重试")
    actor_id = current_user_id(user)
    identity = {
        "tenant_id": tenant_id, "relation_id": relation_id,
        **link_identity("source", source_view, source_raw), **link_identity("target", target_view, target_raw),
    }
    link = await db.scalar(select(OntologyRecordLink).filter_by(**identity))
    if link is not None:
        previous = (await link_proofs(db, tenant_id, [link])).get(link.id, {})
        if proposal is not None or proof or not effective(previous, business_date()):
            raise HTTPException(409, "此关联已经存在，请核对原关联和有效期")
        return link
    link = OntologyRecordLink(**identity, created_by=actor_id)
    db.add(link)
    await db.flush()
    if proposal is not None:
        proposal.merge_target_id, proposal.status = link.id, "approved"
    elif proof:
        db.add(new_proof(tenant_id, actor_id, {**proof, "relation_id": relation_id}, link_id=link.id))
    await db.flush()
    await check_cardinality(db, user, relation)
    await log_ontology_action(
        db, tenant_id=tenant_id, action="create", resource_type="ontology_link", resource_id=link.id,
        actor_id=actor_id, detail=identity,
    )
    return link


async def delete_explicit_link(db, user, link_id):
    tenant_id = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant_id)
    link = await db.scalar(select(OntologyRecordLink).where(
        OntologyRecordLink.tenant_id == tenant_id, OntologyRecordLink.id == link_id,
    ))
    if link is None:
        raise HTTPException(404, "未找到手工关系")
    relation = await _link_relation(db, tenant_id, link.relation_id)
    for source, code in ((True, relation.source_object_code), (False, relation.target_object_code)):
        obj = await _published_type(db, tenant_id, code=code)
        views = {view.form.id: view for view in await _active_views(db, user, obj)}
        if await _read_link_endpoint(db, user, views, _link_endpoint(link, source=source), {}) is None:
            raise HTTPException(404, "未找到手工关系的关联记录")
    await db.delete(link)
    await log_ontology_action(
        db, tenant_id=tenant_id, action="delete", resource_type="ontology_link", resource_id=link.id,
        actor_id=current_user_id(user), detail={
            "relation_id": link.relation_id,
            "source": _link_endpoint(link, source=True),
            "target": _link_endpoint(link, source=False),
        },
    )


async def _explicit_links_for_instance(db, view, raw):
    tenant_id = view.object_type.tenant_id
    endpoint = view.form.id, raw["id"], _record_creation_identity(raw)
    form_id, record_id, created_at = endpoint
    links = (await db.scalars(select(OntologyRecordLink).where(
        OntologyRecordLink.tenant_id == tenant_id,
        or_(
            and_(OntologyRecordLink.source_form_id == form_id, OntologyRecordLink.source_record_id == record_id,
                 OntologyRecordLink.source_created_at == created_at),
            and_(OntologyRecordLink.target_form_id == form_id, OntologyRecordLink.target_record_id == record_id,
                 OntologyRecordLink.target_created_at == created_at),
        ),
    ).order_by(OntologyRecordLink.id))).all()
    proofs = await link_proofs(db, tenant_id, links)
    today = business_date()
    by_relation = {}
    for link in links:
        proof = proofs.get(link.id, {})
        if not effective(proof, today):
            continue
        for outgoing in (True, False):
            if _link_endpoint(link, source=outgoing) == endpoint:
                by_relation.setdefault((link.relation_id, outgoing), []).append((link, proof))
    return by_relation


def _metadata_identity(view, raw):
    return view.object_type.tenant_id, view.object_type.id, view.form.id, raw["id"]


def _record_creation_identity(raw):
    return str(raw.get("created_at") or "")


def stable_identity(view, raw) -> str:
    """An address, not an authorization token. Always re-project the located row."""
    tenant, object_id, form_id, record_id = _metadata_identity(view, raw)
    revision = hashlib.sha256(f"{tenant}:{_record_creation_identity(raw)}".encode()).hexdigest()[:24]
    return f"{object_id}:{form_id}:{record_id}:{revision}"


async def resolve_identity(db, user, views, reference):
    missing = HTTPException(404, "未找到对象实例")
    parts = reference.split(":")
    if len(parts) != 4 or any(not part.isascii() or not part.isdecimal() or len(part) > 19 for part in parts[:3]):
        raise missing
    object_id, form_id, record_id = map(int, parts[:3])
    # Published records use signed SQLite rowids or PostgreSQL INTEGER/SERIAL.
    limit = 2**63 - 1 if db.get_bind().dialect.name == "sqlite" else 2**31 - 1
    if record_id > limit:
        raise missing
    view = next((item for item in views if item.form.id == form_id and item.object_type.id == object_id), None)
    if not view:
        raise missing
    raw = await records.read_raw(db, view.form, record_id, fields=view.fields)
    if stable_identity(view, raw) != reference:
        raise missing
    projected = await _project_instance(db, user, view, raw, {})
    if not projected:
        raise missing
    return view, *projected, raw


async def _load_record_metadata(db, view, raw):
    row = await db.get(OntologyRecordMetadata, _metadata_identity(view, raw))
    if row is not None and row.record_created_at == _record_creation_identity(raw):
        return row, row.metadata_json
    return row, {"tags": None, "properties": []}


def _visible_record_metadata(metadata, fields, *, standalone_note):
    result = {"tags": metadata["tags"], "properties": metadata["properties"]}
    labels = {code: label for code, label in (metadata.get("property_labels") or {}).items() if code in fields}
    hidden = sorted(code for code in (metadata.get("hidden_property_codes") or []) if code in fields)
    if labels:
        result["property_labels"] = labels
    if hidden:
        result["hidden_property_codes"] = hidden
    if standalone_note and (note := metadata.get("note_markdown")):
        result["note_markdown"] = note
    return result


def _merge_record_metadata(current, proposed, expected, fields, *, standalone_note):
    if any(current[key] != expected[key] for key in ("tags", "properties")):
        raise HTTPException(409, "对象标签或自定义属性已变化，请重新打开后再保存")

    result = {**current, "tags": proposed["tags"], "properties": proposed["properties"]}
    proposed_labels = proposed.get("property_labels")
    if proposed_labels is not None:
        if proposed_labels.keys() - fields:
            raise HTTPException(403, "包含不可编辑的对象属性名称")
        current_labels = current.get("property_labels") or {}
        editable_labels = {code: label for code, label in current_labels.items() if code in fields}
        if editable_labels != (expected.get("property_labels") or {}):
            raise HTTPException(409, "对象属性名称已变化，请重新打开后再保存")
        protected = {code: label for code, label in current_labels.items() if code not in fields}
        labels = {**protected, **proposed_labels}
        if labels:
            result["property_labels"] = labels
        else:
            result.pop("property_labels", None)

    proposed_hidden = proposed.get("hidden_property_codes")
    if proposed_hidden is not None:
        hidden = set(proposed_hidden)
        if hidden - fields:
            raise HTTPException(403, "包含不可编辑的对象属性")
        current_hidden = set(current.get("hidden_property_codes") or [])
        if current_hidden & fields != set(expected.get("hidden_property_codes") or []):
            raise HTTPException(409, "隐藏属性已变化，请重新打开后再保存")
        hidden.update(current_hidden - fields)
        if hidden:
            result["hidden_property_codes"] = sorted(hidden)
        else:
            result.pop("hidden_property_codes", None)

    note = proposed.get("note_markdown")
    if note is not None:
        if not standalone_note:
            raise HTTPException(403, "请通过映射字段编辑对象正文")
        if (current.get("note_markdown") or "") != (expected.get("note_markdown") or ""):
            raise HTTPException(409, "对象正文已变化，请重新打开后再保存")
        if note:
            result["note_markdown"] = note
        else:
            result.pop("note_markdown", None)
    return result


async def _write_record_metadata(db, user, view, raw, row, current, next_metadata):
    tenant_id, object_id, form_id, record_id = _metadata_identity(view, raw)
    if next_metadata == {"tags": None, "properties": []}:
        if row is not None:
            await db.delete(row)
    else:
        if row is None:
            row = OntologyRecordMetadata(tenant_id=tenant_id, object_id=object_id, form_id=form_id, record_id=record_id)
            db.add(row)
        row.record_created_at = _record_creation_identity(raw)
        row.metadata_json = next_metadata
    context = {"object_id": object_id, "form_id": form_id}
    await records.change_audit(
        db, action="update", resource_type="ontology_record_metadata", resource_id=record_id,
        tenant_id=tenant_id, user_id=current_user_id(user),
        old_values={**context, "record_metadata": {k: v for k, v in current.items() if k != "action_ids"}},
        new_values={**context, "record_metadata": {k: v for k, v in next_metadata.items() if k != "action_ids"}},
    )


async def get_instance(db, user, object_id, key, *, instance_id=None) -> dict:
    tenant_id = current_tenant_id(user)
    obj = await _published_type(db, tenant_id, object_id=object_id)
    views = await _active_views(db, user, obj)
    view, item, masked, raw = (await resolve_identity(db, user, views, instance_id) if instance_id
                               else await _find_instance(db, user, views, key))
    _, record_metadata = await _load_record_metadata(db, view, raw)
    relations = (await db.scalars(select(OntologyRelation).where(
        OntologyRelation.tenant_id == tenant_id, OntologyRelation.status == "published",
        or_(OntologyRelation.source_object_code == obj.code, OntologyRelation.target_object_code == obj.code),
    ).order_by(OntologyRelation.id))).all()
    explicit_links = await _explicit_links_for_instance(db, view, raw) if relations else {}
    sections = []
    for rel in relations:
        for outgoing, code in ((True, rel.source_object_code), (False, rel.target_object_code)):
            if code != obj.code:
                continue
            try:
                section = await _related_records(
                    db, user, view, item, masked, rel,
                    explicit_links.get((rel.id, outgoing), ()), outgoing=outgoing,
                )
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                continue
            if section is not None:
                sections.append(section)
    visible_fields = set(item["values"]) - masked
    sources = await _mapped_sources(db, view, visible_fields & view.properties.keys())
    for other in view.supplements:
        codes = {code for code, form in item.get("supplemental_sources", {}).items() if form["id"] == other.form.id}
        sources.update(await _mapped_sources(db, other, codes) if codes else {})
        for code in codes:
            sources.setdefault(code, {"source_name": other.form.name, "source_field": other.properties[code]})
    return {
        **item, "binding_form": view.form_info, "relations": sections,
        "record_metadata": _visible_record_metadata(
            record_metadata, visible_fields, standalone_note="wiki_markdown" not in view.properties,
        ),
        "sources": sources,
    }


async def get_instances(db, user, refs: list[tuple[int, str]]) -> list[dict]:
    results = []
    for object_id, key in refs:
        entry = {"object_id": object_id, "key": key}
        try:
            results.append({**entry, "status": 200, "data": await get_instance(db, user, object_id, key)})
        except HTTPException as exc:
            if exc.status_code not in {403, 404, 409, 422}:
                raise
            results.append({**entry, "status": exc.status_code, "detail": exc.detail})
    return results


async def get_instance_attachment(db, user, object_id, key, property_code, file_id) -> tuple[dict, Asset]:
    obj = await _published_type(db, current_tenant_id(user), object_id=object_id)
    view, item, masked, raw = await _find_instance(db, user, await _active_views(db, user, obj), key)
    if property_code in item.get("supplemental_sources", {}):
        other = next(source for source in view.supplements if property_code in source.properties)
        view, item, masked, raw = await _find_instance(db, user, [other], key)
    field_name = view.properties.get(property_code)
    field = next((field for field in view.fields if field.field_name == field_name), None)
    if field is None or field.archived or field.field_type != "json" or property_code in masked:
        raise HTTPException(404, "附件不存在")
    ui = field.ui_config or {}
    if ui.get("controlType") != "upload" or not form_rules.states([field], raw["data"])[field_name]["visible"]:
        raise HTTPException(404, "附件不存在")
    attachments = item["values"].get(property_code)
    if not isinstance(attachments, list) or not any(
        isinstance(attachment, dict) and attachment.get("id") == file_id for attachment in attachments
    ):
        raise HTTPException(404, "附件不存在")
    return form_files.attachment(view.form.tenant_id, view.form.id, field.field_name, file_id)


def _edit_options(field):
    options = field.enum_values
    if isinstance(options, str):
        try:
            options = parse_options(options)
        except ValueError:
            return []
    if isinstance(options, dict):
        options = options.get("values", options)
    if isinstance(options, dict):
        options = [{"value": value, "label": label} for value, label in options.items()]
    if not isinstance(options, list):
        return []
    result = []
    for option in options:
        value = option.get("value") if isinstance(option, dict) else option
        if type(value) in {str, int, float} and (type(value) is not float or math.isfinite(value)):
            label = option.get("label", value) if isinstance(option, dict) else value
            result.append({"label": str(label), "value": value})
    return result


def _edit_field(code, label, field, required):
    kind = str(field.field_type or "string").lower()
    ui = field_config(field)
    control = ui.get("controlType") or field.control_type
    rules = ui.get("typeSettings") or {}
    if form_rules.relation(field) or control not in {
        None, "field", "text", "textarea", "markdown", "code", "number", "switch", "date", "datetime", "select",
    }:
        return None
    descriptor = {"code": code, "label": label, "field_type": kind, "required": required}
    if kind == "enum":
        if rules.get("selectionMode") == "multiple" or rules.get("displayMode") == "tags":
            return None
        options = _edit_options(field)
        if not options:
            return None
        descriptor.update(control_type="select", options=options)
    elif kind in {"date", "datetime"}:
        if rules.get("dateMode") not in {None, "date", "datetime"}:
            return None
        descriptor["control_type"] = kind
    elif kind == "boolean":
        descriptor["control_type"] = "switch"
    elif kind in _EDIT_INTEGER_TYPES or kind in _EDIT_DECIMAL_TYPES:
        descriptor["control_type"] = "number"
    elif kind in _EDIT_TEXT_TYPES:
        if control in {"select", "datetime", "date", "switch", "number"}:
            return None
        descriptor["control_type"] = "textarea" if kind == "text" or code == "wiki_markdown" or control in {"textarea", "markdown"} else "text"
    else:
        return None
    type_settings = {name: value for name, value in rules.items() if name in _EDIT_SETTINGS and value is not None}
    if type_settings:
        descriptor["type_settings"] = type_settings
    return descriptor


def _edit_token(user, view, key, raw):
    identity = [view.object_type.tenant_id, current_user_id(user), view.object_type.id, view.form.id,
                view.form_version, view.key_field, view.properties, key, raw["id"], raw.get("created_at")]
    serialized = json.dumps(identity, sort_keys=True, ensure_ascii=False, default=str).encode()
    return hmac.digest(settings.SECRET_KEY.encode(), serialized, "sha256").hex()


async def _record_editor(db, user, object_id, key, *, lock_record=False):
    obj = await _published_type(db, current_tenant_id(user), object_id=object_id)
    view, item, masked, raw = await _find_instance(db, user, await _active_views(db, user, obj), key)
    cache = {}
    await records.require_form_permission(db, user, view.form.id, "edit", cache=cache)
    if lock_record:
        locked = await records.read_raw(db, view.form, raw["id"], lock=True, fields=view.fields)
        if locked != raw:
            raise HTTPException(409, "对象记录已变化，请重新打开后再保存")
    await records.require_record_permission(db, user, view.form, "edit", raw, cache=cache)
    if view.form.code == "material-application":
        raise HTTPException(409, "料号申请请通过专用入口修改")
    if await guard_edit(db, view.form, raw, user, cache=cache):
        await require_action(db, user, view.form, "saveDraft", cache=cache)
    await _protect_pending_form_record(db, view.object_type.tenant_id, view.form.id, raw["id"])

    record_data = records.policy_data(raw)
    visible = await allowed_form_fields(user, view.form.id, "view", view.fields, db, record_data=record_data, cache=cache)
    writable = await allowed_form_fields(user, view.form.id, "edit", view.fields, db, record_data=record_data, cache=cache)
    policy = await current_policy(db, user, view.form, raw["id"], cache=cache)
    role_fields = await field_settings(db, user, view.fields, cache=cache)
    states = form_rules.states(view.fields, raw["data"])
    derived = set()
    for field in view.fields:
        ui = field_config(field)
        if not field.archived and ui.get("assignmentRulesEnabled") is not False:
            derived.update((form_rules.relation(field) or {}).get("backfill") or {})
            derived.update(rule.get("targetField") for rule in ui.get("assignmentRules") or [])
    backing_fields = {field.field_name: field for field in view.fields}
    fields, values = {}, {}
    for prop in sorted(obj.fields, key=lambda field: field.id):
        code = prop.code
        name = view.properties.get(code)
        if not name or code in masked or name not in visible or name not in writable or name in derived:
            continue
        state, flags = states[name], policy.get(name) or {}
        backing_field = backing_fields[name]
        if (backing_field.visible_in_form is False or not state["visible"] or state["readonly"]
                or flags.get("visible") is False or flags.get("editable") is False):
            continue
        required = bool(name == view.key_field or state["required"] or flags.get("required") or role_fields.get(name, {}).get("required"))
        field = _edit_field(code, prop.name or code, backing_field, required)
        if field is not None:
            fields[code] = field
            values[code] = item["values"].get(code)
    return view, raw, fields, values


async def get_instance_editor(db, user, object_id, key) -> dict:
    view, raw, fields, values = await _record_editor(db, user, object_id, key)
    _, record_metadata = await _load_record_metadata(db, view, raw)
    standalone_note = "wiki_markdown" not in view.properties
    result = {"fields": list(fields.values()), "values": values, "token": _edit_token(user, view, key, raw),
              "record_metadata": _visible_record_metadata(record_metadata, fields, standalone_note=standalone_note)}
    if standalone_note:
        result["can_edit_note_markdown"] = True
    return result


def _validate_edit_value(field, value):
    if value is None and not field["required"]:
        return
    kind = field["field_type"]
    valid_type = type(value) in _EDIT_VALUE_TYPES[kind]
    finite_value = type(value) is not float or math.isfinite(value)
    valid_enum = kind != "enum" or any(str(option["value"]) == str(value) for option in field["options"])
    if not valid_type or not finite_value or not valid_enum or (field["required"] and value == ""):
        raise HTTPException(422, f"字段「{field['label']}」的值无效")


async def _rename_dependencies(db, user, view):
    tenant_id = view.object_type.tenant_id
    objects = (await db.scalars(select(OntologyObject).options(selectinload(OntologyObject.fields)).where(
        OntologyObject.tenant_id == tenant_id, OntologyObject.status == "published",
    ))).all()
    by_code = {obj.code: obj for obj in objects}
    bindings = {obj.code: record_bindings(obj) for obj in objects}
    target_codes = {code for code, items in bindings.items()
                    if any(binding["form_id"] == view.form.id and binding["key_field"] == view.key_field for binding in items)}
    if any(binding.get("mode") == "supplement" for code in target_codes for binding in bindings[code]):
        raise HTTPException(409, "此主键关联补充来源，请先核对并解除补充映射后再改号")
    primary_fields = {}
    for items in bindings.values():
        for binding in items:
            primary_fields.setdefault(binding["form_id"], set()).add(binding["key_field"])

    sync = MappedFormSyncBinding
    if await db.scalar(select(sync.id).where(
        sync.tenant_id == tenant_id, sync.form_id == view.form.id, sync.object_code.in_(target_codes),
    ).limit(1)) is not None:
        raise HTTPException(409, "此对象主键由已保存的同步配置管理，请先处理该配置")

    relations = (await db.scalars(select(OntologyRelation).where(
        OntologyRelation.tenant_id == tenant_id, OntologyRelation.status == "published",
    ))).all()
    source_forms = {view.form.id} | {binding["form_id"] for rel in relations if rel.target_object_code in target_codes
                                   for binding in bindings.get(rel.source_object_code, [])}
    views = {view.object_type.code: [view]}
    references, outgoing = {}, {}
    for relation in relations:
        if not any(binding["form_id"] in source_forms for binding in bindings.get(relation.source_object_code, [])):
            continue
        link = record_link(relation)
        if not link:
            continue
        for code in (relation.source_object_code, relation.target_object_code):
            if code in views or code not in by_code:
                continue
            try:
                # Discover real dependencies even if the editor cannot see their source rows.
                views[code] = await _active_views(db, user, by_code[code], require_view=False)
            except HTTPException as exc:
                if exc.status_code not in {404, 409, 422}:
                    raise
                views[code] = []
        for source in views.get(relation.source_object_code) or []:
            for target in views.get(relation.target_object_code) or []:
                if not _valid_link(source, target, link):
                    continue
                field = source.properties[link["source_field"]]
                if relation.target_object_code in target_codes:
                    references.setdefault(source.form.id, (source, set()))[1].add(field)
                else:
                    outgoing.setdefault((source.form.id, field), {})[(target.form.id, target.key_field)] = target

    managed_fields = {}
    if references:
        mapping = OntologyMapping
        managed = (await db.execute(select(sync.form_id, sync.object_code, mapping.target_field_code).join(mapping, and_(
            mapping.tenant_id == sync.tenant_id, mapping.source_system == cast(sync.source_id, String),
            mapping.source_entity == sync.entity_name, mapping.target_object_code == sync.object_code,
        )).where(
            sync.tenant_id == tenant_id, sync.form_id.in_(references), mapping.target_field_code.is_not(None),
            mapping.status.in_(("approved", "published")),
        ))).all()
        for form_id, code, property_code in managed:
            properties = next((binding["property_fields"] for binding in bindings.get(code, []) if binding["form_id"] == form_id), {})
            managed_fields.setdefault(form_id, set()).add(properties.get(property_code, property_code))
    return references, outgoing, primary_fields, managed_fields


async def _require_no_other_link_target(db, outgoing, matches, form_id, fields, old_key):
    for field in fields:
        for identity, target in outgoing.get((form_id, field), {}).items():
            if identity not in matches:
                matches[identity] = False
                async for raw in records.iter_raw(db, target.form, fields=target.fields, equals=(target.key_field, old_key)):
                    if raw.get("status") not in {"draft", "archived"} and _key(raw["data"].get(target.key_field)) == old_key:
                        matches[identity] = True
                        break
            if matches[identity]:
                raise HTTPException(409, "当前主键或关联字段仍关联其他对象主键，请先解除该关联")


async def _rename_record_links(db, user, view, original, saved, old_key, new_key):
    references, outgoing, primary_fields, managed_fields = await _rename_dependencies(db, user, view)
    new_value = saved["data"][view.key_field]
    other_keys = primary_fields.get(view.form.id, set()) - {view.key_field}
    if any(original["data"].get(field) != saved["data"].get(field) for field in other_keys):
        raise HTTPException(409, "表单规则会同时改变其他对象主键，无法保存当前主键")
    matches = {}
    await _require_no_other_link_target(db, outgoing, matches, view.form.id, [view.key_field], old_key)

    for form_id, (source, fields) in references.items():
        cache = {}
        source_keys = primary_fields.get(form_id, set())
        protected = source_keys | managed_fields.get(form_id, set())
        hidden = {field.field_name for field in source.fields if field.visible_in_form is False}
        async for raw in records.iter_raw(db, source.form, fields=source.fields):
            if raw.get("status") == "archived":
                continue
            data = raw["data"]
            names = {name for name in fields if _key(data.get(name)) == old_key}
            if not names:
                continue
            if names & protected:
                raise HTTPException(409, "关联字段由同步配置管理或也是对象主键，请先处理关联记录")
            if raw.get("status") != "draft":
                await _require_no_other_link_target(db, outgoing, matches, form_id, names, old_key)
            try:
                await records.require_form_permission(db, user, form_id, "view", cache=cache)
                await records.require_record_permission(db, user, source.form, "view", raw, cache=cache)
                projected = await records.project_record(db, user, source.form, raw, source.fields, cache=cache)
                states = projected["field_states"]
                policy = await current_policy(db, user, source.form, raw["id"], cache=cache)
                if any(name in hidden or name not in projected["data"] or states.get(name, {}).get("masked")
                       or states.get(name, {}).get("readonly") or states.get(name, {}).get("visible") is False
                       or (policy.get(name) or {}).get("editable") is False for name in names):
                    raise HTTPException(403, "关联属性不可编辑")
                await records.update_record(form_id, raw["id"], DynamicRecordUpdate(
                    data=dict.fromkeys(names, new_value), expected_values={name: data[name] for name in names},
                ), db, user, defer_commit=True)
                updated = (await records.read_raw(db, source.form, raw["id"], fields=source.fields))["data"]
                if (any(_key(updated.get(name)) != new_key for name in names)
                        or any(updated.get(name) != data.get(name) for name in source_keys)):
                    raise HTTPException(409, "表单规则改变了关联值或对象主键")
            except HTTPException as exc:
                if exc.status_code not in {403, 404, 409, 422}:
                    raise
                status = 403 if exc.status_code == 403 else 409
                raise HTTPException(status, "关联记录无法同步修改，请检查编辑权限、表单规则或记录状态") from exc


async def update_instance(db, user, object_id, key, data, expected_values, token, *,
                          record_metadata=None, expected_record_metadata=None) -> dict:
    if set(data) != set(expected_values):
        raise HTTPException(422, "请提供每个修改属性的原值")
    if (record_metadata is None) != (expected_record_metadata is None):
        raise HTTPException(422, "请同时提供标签和自定义属性的更新值与原值")
    if not data and record_metadata is None:
        raise HTTPException(422, "没有需要保存的对象属性、标签或自定义属性")
    await field_uniqueness.lock(db, current_tenant_id(user))
    view, raw, fields, _ = await _record_editor(db, user, object_id, key, lock_record=True)
    if not hmac.compare_digest(token, _edit_token(user, view, key, raw)):
        raise HTTPException(409, "对象记录或绑定已变化，请重新打开后再保存")
    if set(data) - fields.keys():
        raise HTTPException(403, "包含不可编辑的对象属性")

    metadata_row = current_metadata = None
    if record_metadata is not None:
        metadata_row, current_metadata = await _load_record_metadata(db, view, raw)
        record_metadata = _merge_record_metadata(
            current_metadata, record_metadata, expected_record_metadata, fields.keys(),
            standalone_note="wiki_markdown" not in view.properties,
        )

    changes, expected = {}, {}
    for code, value in data.items():
        _validate_edit_value(fields[code], value)
        name = view.properties[code]
        if name in changes:
            raise HTTPException(422, "不能同时修改映射到同一表单字段的多个属性")
        changes[name] = value
        expected[name] = expected_values[code]
    saved_key = key
    if changes:
        requested_key = _key(changes[view.key_field]) if view.key_field in changes else key
        if requested_key is None:
            raise HTTPException(422, f"对象主键必须为非空且不超过 {MAX_KEY_LENGTH} 个字符的文本或整数")
        try:
            await records.update_record(view.form.id, raw["id"], DynamicRecordUpdate(data=changes, expected_values=expected),
                                        db, user, defer_commit=True)
            saved = await records.read_raw(db, view.form, raw["id"], fields=view.fields)
            saved_key = _key(saved["data"].get(view.key_field))
            if saved_key != key:
                if requested_key == key or saved_key is None:
                    raise HTTPException(409, "表单规则会改变当前对象的主键，无法从对象记录保存")
                await _rename_record_links(db, user, view, raw, saved, key, saved_key)
        except HTTPException:
            await db.rollback()
            raise
    if record_metadata is not None and record_metadata != current_metadata:
        await _write_record_metadata(db, user, view, raw, metadata_row, current_metadata, record_metadata)
    await db.commit()
    return {"key": saved_key}
