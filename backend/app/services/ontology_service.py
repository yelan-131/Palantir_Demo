"""Object & Relation Center persistence and governance services."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.relational import (
    AuditLog,
    Form,
    KnowledgeObjectLink,
    OntologyCandidate,
    OntologyField,
    OntologyMapping,
    OntologyObject,
    OntologyObjectSource,
    OntologyPublishLog,
    OntologyRecordLink,
    OntologyRelation,
    OntologyVersion,
)
from app.services import field_uniqueness
from app.services.ontology_interfaces import interface_for


class OntologySimilarityFeature(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str = Field(min_length=1, max_length=120)
    dimension: str | None = Field(default=None, min_length=1, max_length=120)
    kind: Literal["number", "category"]
    tolerance: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)
    weight: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)
    scale: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)
    offset: float | None = Field(default=None, allow_inf_nan=False, strict=True)

    @model_validator(mode="after")
    def validate_comparison(self):
        if self.kind == "number" and self.tolerance is None:
            raise ValueError("数值特征需要填写大于 0 的容差")
        if self.kind == "category" and any(value is not None for value in (self.tolerance, self.scale, self.offset)):
            raise ValueError("分类特征使用值相等比较")
        return self


_SIMILARITY_NUMBER_TYPES = frozenset((
    "number", "int", "integer", "smallint", "bigint", "float", "float32", "float64",
    "decimal", "numeric", "double", "double_precision", "real",
))
_SIMILARITY_CATEGORY_TYPES = frozenset((
    "string", "text", "short_text", "long_text", "varchar", "char", "enum",
    "select", "single_select", "boolean", "bool", "radio",
))


def _similarity_field_kinds(obj: OntologyObject) -> dict[str, str]:
    supported = {**dict.fromkeys(_SIMILARITY_NUMBER_TYPES, "number"), **dict.fromkeys(_SIMILARITY_CATEGORY_TYPES, "category")}
    kinds = {}
    for field in obj.fields:
        field_type = field.field_type.strip().lower().replace("-", "_").replace(" ", "_")
        if field.status == "published" and field_type in supported:
            kinds[field.code] = supported[field_type]
    return kinds


def _similarity_features_payload(obj: OntologyObject, configured: list) -> list[dict[str, Any]]:
    fields = _similarity_field_kinds(obj)
    payload = []
    for entry in configured:
        try:
            feature = OntologySimilarityFeature.model_validate(entry)
        except ValidationError:
            continue
        if fields.get(feature.code) == feature.kind:
            payload.append(feature.model_dump(exclude_none=True))
    return payload


async def set_similarity_features(
    db: AsyncSession,
    *,
    tenant_id: int,
    object_id: int,
    actor_id: int | None,
    features: list[OntologySimilarityFeature],
) -> OntologyObject:
    await field_uniqueness.lock(db, tenant_id)
    obj = await db.scalar(select(OntologyObject).options(selectinload(OntologyObject.fields)).where(
        OntologyObject.id == object_id,
        OntologyObject.tenant_id == tenant_id,
        OntologyObject.status != "deprecated",
    ))
    if obj is None:
        raise HTTPException(404, "未找到可配置的对象类型")

    fields = _similarity_field_kinds(obj)
    codes = set()
    dimensions = set()
    for feature in features:
        if fields.get(feature.code) != feature.kind:
            raise HTTPException(422, f"属性「{feature.code}」不存在、未发布或类型与比较方式不符")
        if feature.code in codes:
            raise HTTPException(422, f"属性「{feature.code}」重复配置")
        codes.add(feature.code)
        if feature.dimension:
            if feature.dimension in dimensions:
                raise HTTPException(422, f"共享维度「{feature.dimension}」重复配置")
            dimensions.add(feature.dimension)

    configuration = [feature.model_dump(exclude_none=True) for feature in features]
    metadata = obj.metadata_json or {}
    if metadata.get("similarity_features") != configuration:
        obj.metadata_json = {**metadata, "similarity_features": configuration}
        obj.updated_by = actor_id
        await log_ontology_action(
            db, tenant_id=tenant_id, action="set_similarity_features", resource_type="ontology_object",
            resource_id=obj.id, actor_id=actor_id, detail={"similarity_features": configuration},
        )
    return obj


def source_binding(source: OntologyObjectSource) -> dict[str, Any]:
    return {
        "form_id": source.form_id,
        "key_field": source.key_field,
        "property_fields": {prop.field.code: prop.form_field for prop in source.properties},
    }


def record_bindings(obj: OntologyObject) -> list[dict[str, Any]]:
    supplements = (obj.metadata_json or {}).get("supplement_sources", {})
    bindings = []
    for source in obj.sources:
        binding = {"id": source.id, **source_binding(source)}
        if supplements.get(str(source.id)) == source.form_id:
            binding["mode"] = "supplement"
        bindings.append(binding)
    # The legacy single-source response must never point at a supplemental table.
    return sorted(bindings, key=lambda item: item.get("mode") == "supplement")


def record_link(rel: OntologyRelation) -> dict[str, str] | None:
    rule = next((rule for rule in rel.rules if rule.rule_type == "property_match"), None)
    if rule is None or rule.source_field is None or rule.target_field is None:
        return None
    return {"source_field": rule.source_field.code, "target_field": rule.target_field.code}


def _source_model_match(rel: OntologyRelation) -> dict[str, str] | None:
    match = (rel.metadata_json or {}).get("source_modeling_match")
    if not isinstance(match, dict) or not match.get("source_field") or not match.get("target_field"):
        return None
    return {"source_field": match["source_field"], "target_field": match["target_field"]}


def object_payload(obj: OntologyObject, *, include_runtime_config: bool = False) -> dict[str, Any]:
    bindings = record_bindings(obj)
    similarity_features = (obj.metadata_json or {}).get("similarity_features")
    payload = {
        "id": str(obj.id),
        "db_id": obj.id,
        "name": obj.name,
        "code": obj.code,
        "domain": obj.domain,
        "source": obj.source_ref or obj.source_type,
        "description": obj.description or "",
        "status": obj.status,
        "version": obj.version,
        "confidence": obj.confidence,
        "review_status": obj.review_status,
        "record_bound": any(binding.get("mode") != "supplement" for binding in bindings),
        "fields": [
            {
                "id": field.id,
                "name": field.code,
                "label": field.name,
                "code": field.code,
                "type": field.field_type,
                "source_field": field.source_ref,
                "list": field.visible_in_list,
                "form": field.visible_in_form,
                "search": field.searchable,
                "status": field.status,
                "confidence": field.confidence,
                **({"unit": field.metadata_json["unit"]} if (field.metadata_json or {}).get("unit") else {}),
            }
            for field in sorted(obj.fields, key=lambda item: item.id)
        ],
    }
    interface = interface_for(obj)
    payload["business_role"] = interface["role"]
    if interface["sets"]:
        payload["object_sets"] = interface["sets"]
    if include_runtime_config:
        payload["business_interface"] = interface
        payload["record_binding"] = {key: value for key, value in bindings[0].items() if key != "id"} if payload["record_bound"] else None
        payload["record_sources"] = bindings
    if isinstance(similarity_features, list):
        payload["similarity_features"] = _similarity_features_payload(obj, similarity_features)
    return payload


def relation_payload(rel: OntologyRelation, *, include_runtime_config: bool = False) -> dict[str, Any]:
    link = record_link(rel)
    payload = {
        "id": str(rel.id),
        "db_id": rel.id,
        "code": rel.code,
        "source": rel.source_object_code,
        "target": rel.target_object_code,
        "label": rel.name,
        "type": rel.relation_type,
        "graph": rel.graph_enabled,
        "description": rel.description or "",
        "status": rel.status,
        "version": rel.version,
        "confidence": rel.confidence,
        "review_status": rel.review_status,
        "source_ref": rel.source_ref,
        "record_linked": bool(link),
        "cardinality": (rel.metadata_json or {}).get("cardinality", "many_to_many"),
    }
    if include_runtime_config:
        payload["record_link"] = link
        if match := _source_model_match(rel):
            payload["source_model_match"] = match
    return payload


def mapping_payload(mapping: OntologyMapping) -> dict[str, Any]:
    return {
        "id": mapping.id,
        "source_system": mapping.source_system,
        "source_type": mapping.source_type,
        "source_entity": mapping.source_entity,
        "source_field": mapping.source_field,
        "source_field_type": mapping.source_field_type,
        "target_object_code": mapping.target_object_code,
        "target_field_code": mapping.target_field_code,
        "confidence": mapping.confidence,
        "status": mapping.status,
        "evidence": mapping.evidence,
        **({"identity_field": True} if (mapping.metadata_json or {}).get("identity_field") else {}),
    }


def candidate_payload(candidate: OntologyCandidate) -> dict[str, Any]:
    return {
        "id": candidate.id,
        "candidate_key": candidate.candidate_key,
        "candidate_type": candidate.candidate_type,
        "title": candidate.title,
        "payload": candidate.payload,
        "source_type": candidate.source_type,
        "source_ref": candidate.source_ref,
        "confidence": candidate.confidence,
        "status": candidate.status,
        "merge_target_id": candidate.merge_target_id,
        "review_note": candidate.review_note,
        "created_at": candidate.created_at.isoformat() if candidate.created_at else None,
    }


async def list_published_objects(db: AsyncSession, tenant_id: int, *, include_runtime_config: bool = False) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(OntologyObject)
            .options(selectinload(OntologyObject.fields))
            .where(OntologyObject.tenant_id == tenant_id, OntologyObject.status != "deprecated")
            .order_by(OntologyObject.code)
        )
    ).scalars().all()
    return [object_payload(row, include_runtime_config=include_runtime_config) for row in rows]


async def list_published_relations(db: AsyncSession, tenant_id: int, *, include_runtime_config: bool = False) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(OntologyRelation)
            .where(OntologyRelation.tenant_id == tenant_id, OntologyRelation.status != "deprecated")
            .order_by(OntologyRelation.code)
        )
    ).scalars().all()
    return [relation_payload(row, include_runtime_config=include_runtime_config) for row in rows]


async def create_or_update_object(
    db: AsyncSession,
    *,
    tenant_id: int,
    data: dict[str, Any],
    actor_id: int | None = None,
    status: str = "published",
) -> OntologyObject:
    code = str(data.get("code") or data.get("name") or "").strip()
    if not code:
        raise ValueError("Ontology object code is required")
    existing = await db.scalar(select(OntologyObject).where(OntologyObject.tenant_id == tenant_id, OntologyObject.code == code))
    now = datetime.now()
    if existing:
        existing.name = str(data.get("name") or existing.name)
        existing.description = data.get("description") if data.get("description") is not None else existing.description
        existing.domain = str(data.get("domain") or existing.domain)
        existing.status = status or existing.status
        existing.review_status = "approved"
        existing.reviewed_by = actor_id
        existing.reviewed_at = now
        existing.updated_by = actor_id
        obj = existing
    else:
        obj = OntologyObject(
            tenant_id=tenant_id,
            code=code,
            name=str(data.get("name") or code),
            domain=str(data.get("domain") or "manufacturing"),
            description=data.get("description"),
            status=status,
            confidence=float(data.get("confidence") or 1),
            source_type=str(data.get("source_type") or "manual"),
            source_ref=data.get("source_ref"),
            review_status="approved",
            reviewed_by=actor_id,
            reviewed_at=now,
            created_by=actor_id,
            updated_by=actor_id,
            metadata_json=data.get("metadata") or {},
            sources=[],
        )
        db.add(obj)
        await db.flush()

    for field in data.get("fields") or []:
        await create_or_update_field(db, tenant_id=tenant_id, obj=obj, data=field)
    await db.flush()
    await db.refresh(obj, attribute_names=["fields"])
    return obj


async def create_or_update_field(
    db: AsyncSession,
    *,
    tenant_id: int,
    obj: OntologyObject,
    data: dict[str, Any],
) -> OntologyField:
    code = str(data.get("code") or data.get("name") or "").strip()
    if not code:
        raise ValueError("Ontology field code is required")
    existing = await db.scalar(
        select(OntologyField).where(
            OntologyField.tenant_id == tenant_id,
            OntologyField.object_id == obj.id,
            OntologyField.code == code,
        )
    )
    if existing:
        existing.name = str(data.get("label") or data.get("name") or existing.name)
        existing.field_type = str(data.get("field_type") or data.get("type") or existing.field_type)
        existing.searchable = bool(data.get("searchable", data.get("search", existing.searchable)))
        existing.visible_in_list = bool(data.get("visible_in_list", data.get("list", existing.visible_in_list)))
        existing.visible_in_form = bool(data.get("visible_in_form", data.get("form", existing.visible_in_form)))
        existing.source_ref = data.get("source_ref") or data.get("source_field") or existing.source_ref
        existing.status = "published"
        return existing
    field = OntologyField(
        tenant_id=tenant_id,
        object_id=obj.id,
        code=code,
        name=str(data.get("label") or data.get("name") or code),
        field_type=str(data.get("field_type") or data.get("type") or "string"),
        required=bool(data.get("required", False)),
        searchable=bool(data.get("searchable", data.get("search", False))),
        sortable=bool(data.get("sortable", False)),
        visible_in_list=bool(data.get("visible_in_list", data.get("list", True))),
        visible_in_form=bool(data.get("visible_in_form", data.get("form", True))),
        status="published",
        confidence=float(data.get("confidence") or 1),
        source_type=str(data.get("source_type") or obj.source_type),
        source_ref=data.get("source_ref") or data.get("source_field"),
        metadata_json=data.get("metadata") or {},
    )
    db.add(field)
    await db.flush()
    return field


async def _field_usages(db: AsyncSession, *, tenant_id: int, obj: OntologyObject, field: OntologyField) -> list[str]:
    usages = []
    if any(prop.field_id == field.id for source in obj.sources for prop in source.properties):
        usages.append("记录来源")
    relations = (await db.scalars(select(OntologyRelation).where(
        OntologyRelation.tenant_id == tenant_id,
        or_(OntologyRelation.source_object_code == obj.code, OntologyRelation.target_object_code == obj.code),
    ))).all()
    for rel in relations:
        if any(field.id in (rule.source_field_id, rule.target_field_id) for rule in rel.rules):
            usages.append(f"关系「{rel.name}」的实例匹配")
        elif match := _source_model_match(rel):
            if ((rel.source_object_code == obj.code and match["source_field"] == field.code)
                or (rel.target_object_code == obj.code and match["target_field"] == field.code)):
                usages.append(f"关系「{rel.name}」的字段匹配")
    mapping_id = await db.scalar(select(OntologyMapping.id).where(
        OntologyMapping.tenant_id == tenant_id,
        or_(
            OntologyMapping.target_field_id == field.id,
            and_(OntologyMapping.target_object_code == obj.code, OntologyMapping.target_field_code == field.code),
        ),
    ).limit(1))
    if mapping_id is not None:
        usages.append("字段映射")
    return usages


async def replace_object_fields(
    db: AsyncSession,
    *,
    tenant_id: int,
    obj: OntologyObject,
    fields: list[dict[str, Any]],
) -> None:
    kept = set()
    for data in fields:
        kept.add((await create_or_update_field(db, tenant_id=tenant_id, obj=obj, data=data)).code)
    await db.flush()
    await db.refresh(obj, attribute_names=["fields"])
    removed = [field for field in obj.fields if field.code not in kept]
    blocked = []
    for field in removed:
        usages = await _field_usages(db, tenant_id=tenant_id, obj=obj, field=field)
        if usages:
            blocked.append(f"「{field.name}」被{'、'.join(usages)}使用")
    if blocked:
        raise HTTPException(409, f"无法删除属性：{'；'.join(blocked)}。请先解除这些配置后再删除")
    for field in removed:
        obj.fields.remove(field)
    await db.flush()


def relation_code(data: dict[str, Any]) -> str:
    return str(data.get("code") or f"{data.get('source_object_code')}_{data.get('relation_type')}_{data.get('target_object_code')}")


async def create_or_update_relation(
    db: AsyncSession,
    *,
    tenant_id: int,
    data: dict[str, Any],
    actor_id: int | None = None,
    status: str = "published",
) -> OntologyRelation:
    await field_uniqueness.lock(db, tenant_id)
    code = relation_code(data)
    existing = await db.scalar(select(OntologyRelation).where(
        OntologyRelation.tenant_id == tenant_id, OntologyRelation.code == code,
    ).with_for_update())
    source_obj = await db.scalar(select(OntologyObject).where(OntologyObject.tenant_id == tenant_id, OntologyObject.code == data.get("source_object_code")))
    target_obj = await db.scalar(select(OntologyObject).where(OntologyObject.tenant_id == tenant_id, OntologyObject.code == data.get("target_object_code")))
    now = datetime.now()
    if existing:
        source_code = str(data.get("source_object_code") or existing.source_object_code)
        target_code = str(data.get("target_object_code") or existing.target_object_code)
        if (source_code, target_code) != (existing.source_object_code, existing.target_object_code):
            has_links = await db.scalar(select(OntologyRecordLink.id).where(
                OntologyRecordLink.tenant_id == tenant_id, OntologyRecordLink.relation_id == existing.id,
            ).limit(1))
            if has_links is not None:
                raise HTTPException(409, "此关系已有手工关联，请先移除关联再更换两端对象")
            existing.rules.clear()
            if "source_modeling_match" in (existing.metadata_json or {}):
                existing.metadata_json = {key: value for key, value in existing.metadata_json.items() if key != "source_modeling_match"}
        existing.name = str(data.get("name") or existing.name)
        existing.relation_type = str(data.get("relation_type") or existing.relation_type)
        existing.source_object_id = source_obj.id if source_obj else existing.source_object_id
        existing.target_object_id = target_obj.id if target_obj else existing.target_object_id
        existing.source_object_code = source_code
        existing.target_object_code = target_code
        existing.description = data.get("description") if data.get("description") is not None else existing.description
        existing.status = status
        existing.review_status = "approved"
        existing.reviewed_by = actor_id
        existing.reviewed_at = now
        return existing
    relation = OntologyRelation(
        tenant_id=tenant_id,
        code=code,
        name=str(data.get("name") or code),
        relation_type=str(data.get("relation_type") or "RELATED_TO"),
        source_object_id=source_obj.id if source_obj else None,
        target_object_id=target_obj.id if target_obj else None,
        source_object_code=str(data.get("source_object_code") or ""),
        target_object_code=str(data.get("target_object_code") or ""),
        description=data.get("description"),
        graph_enabled=bool(data.get("graph_enabled", True)),
        status=status,
        confidence=float(data.get("confidence") or 1),
        source_type=str(data.get("source_type") or "manual"),
        source_ref=data.get("source_ref"),
        review_status="approved",
        reviewed_by=actor_id,
        reviewed_at=now,
        metadata_json=data.get("metadata") or {},
        rules=[],
    )
    db.add(relation)
    await db.flush()
    return relation


async def create_or_update_mapping(
    db: AsyncSession,
    *,
    tenant_id: int,
    data: dict[str, Any],
    status: str = "approved",
) -> OntologyMapping:
    target_object = await db.scalar(select(OntologyObject).where(OntologyObject.tenant_id == tenant_id, OntologyObject.code == data.get("target_object_code")))
    target_field = None
    if target_object and data.get("target_field_code"):
        target_field = await db.scalar(
            select(OntologyField).where(
                OntologyField.tenant_id == tenant_id,
                OntologyField.object_id == target_object.id,
                OntologyField.code == data.get("target_field_code"),
            )
        )
    filters = [
        OntologyMapping.tenant_id == tenant_id,
        OntologyMapping.source_system == str(data.get("source_system") or ""),
        OntologyMapping.source_entity == str(data.get("source_entity") or ""),
        OntologyMapping.source_field == str(data.get("source_field") or ""),
        OntologyMapping.target_object_code == str(data.get("target_object_code") or ""),
        OntologyMapping.target_field_code == data.get("target_field_code"),
    ]
    existing = await db.scalar(select(OntologyMapping).where(*filters))
    if existing:
        existing.confidence = float(data.get("confidence") or existing.confidence)
        existing.status = status
        existing.evidence = data.get("evidence") or existing.evidence
        existing.target_object_id = target_object.id if target_object else existing.target_object_id
        existing.target_field_id = target_field.id if target_field else existing.target_field_id
        return existing
    mapping = OntologyMapping(
        tenant_id=tenant_id,
        source_system=str(data.get("source_system") or ""),
        source_type=str(data.get("source_type") or "database"),
        source_entity=str(data.get("source_entity") or ""),
        source_field=str(data.get("source_field") or ""),
        source_field_type=data.get("source_field_type"),
        target_object_id=target_object.id if target_object else None,
        target_field_id=target_field.id if target_field else None,
        target_object_code=str(data.get("target_object_code") or ""),
        target_field_code=data.get("target_field_code"),
        confidence=float(data.get("confidence") or 0),
        status=status,
        evidence=data.get("evidence"),
        metadata_json=data.get("metadata") or {},
    )
    db.add(mapping)
    await db.flush()
    return mapping


async def approve_candidate(
    db: AsyncSession,
    *,
    tenant_id: int,
    candidate_id: int,
    actor_id: int | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    await field_uniqueness.lock(db, tenant_id)
    candidate = await db.scalar(select(OntologyCandidate).where(
        OntologyCandidate.id == candidate_id, OntologyCandidate.tenant_id == tenant_id,
        OntologyCandidate.candidate_type != "record_link",
    ).with_for_update())
    if not candidate:
        raise ValueError("Ontology candidate not found")
    if candidate.candidate_type == "source_model":
        if candidate.status == "pending_publish":
            return {"candidate": candidate_payload(candidate), "created": {}}
        if candidate.status != "pending_review":
            raise HTTPException(409, "建模方案已处理，请刷新审核列表")
        candidate.status = "pending_publish"
        candidate.reviewed_by = actor_id
        candidate.reviewed_at = datetime.now()
        candidate.review_note = note
        await log_ontology_action(
            db, tenant_id=tenant_id, action="approve", resource_type="ontology_candidate",
            resource_id=candidate.id, actor_id=actor_id, detail={"status": candidate.status},
        )
        return {"candidate": candidate_payload(candidate), "created": {}}
    payload = candidate.payload or {}
    created: dict[str, Any] = {}
    if payload.get("object"):
        obj_data = {**payload["object"], "confidence": candidate.confidence}
        if payload.get("field"):
            obj_data.setdefault("fields", []).append(payload["field"])
        obj = await create_or_update_object(db, tenant_id=tenant_id, data=obj_data, actor_id=actor_id)
        created["object"] = object_payload(obj)
    if payload.get("field") and not payload.get("object"):
        object_code = payload["field"].get("object_code")
        obj = await db.scalar(select(OntologyObject).where(OntologyObject.tenant_id == tenant_id, OntologyObject.code == object_code))
        if obj:
            field = await create_or_update_field(db, tenant_id=tenant_id, obj=obj, data={**payload["field"], "confidence": candidate.confidence})
            created["field"] = field.code
    if payload.get("relation"):
        relation = await create_or_update_relation(db, tenant_id=tenant_id, data={**payload["relation"], "confidence": candidate.confidence}, actor_id=actor_id)
        created["relation"] = relation_payload(relation)
    if payload.get("mapping"):
        mapping = await create_or_update_mapping(db, tenant_id=tenant_id, data={**payload["mapping"], "confidence": candidate.confidence}, status="approved")
        created["mapping"] = mapping_payload(mapping)

    now = datetime.now()
    candidate.status = "approved"
    candidate.reviewed_by = actor_id
    candidate.reviewed_at = now
    candidate.review_note = note
    await log_ontology_action(db, tenant_id=tenant_id, action="approve", resource_type="ontology_candidate", resource_id=candidate.id, actor_id=actor_id, detail=created)
    return {"candidate": candidate_payload(candidate), "created": created}


async def reject_candidate(
    db: AsyncSession,
    *,
    tenant_id: int,
    candidate_id: int,
    actor_id: int | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    await field_uniqueness.lock(db, tenant_id)
    candidate = await db.scalar(select(OntologyCandidate).where(
        OntologyCandidate.id == candidate_id, OntologyCandidate.tenant_id == tenant_id,
        OntologyCandidate.candidate_type != "record_link",
    ).with_for_update())
    if not candidate:
        raise ValueError("Ontology candidate not found")
    if candidate.candidate_type == "source_model" and candidate.status not in {"pending_review", "pending_publish", "rejected"}:
        raise HTTPException(409, "这个建模方案已发布，请通过新版本调整")
    candidate.status = "rejected"
    candidate.reviewed_by = actor_id
    candidate.reviewed_at = datetime.now()
    candidate.review_note = note
    await log_ontology_action(db, tenant_id=tenant_id, action="reject", resource_type="ontology_candidate", resource_id=candidate.id, actor_id=actor_id, detail={"note": note})
    return candidate_payload(candidate)


async def publish_version(
    db: AsyncSession,
    *,
    tenant_id: int,
    actor_id: int | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    from app.services.source_modeling_service import apply_source_model

    await field_uniqueness.lock(db, tenant_id)
    next_version = int(await db.scalar(select(func.max(OntologyVersion.version)).where(OntologyVersion.tenant_id == tenant_id)) or 0) + 1
    promoted = await _promote_drafts(db, tenant_id=tenant_id, actor_id=actor_id)
    source_models = (await db.scalars(select(OntologyCandidate).where(
        OntologyCandidate.tenant_id == tenant_id,
        OntologyCandidate.candidate_type == "source_model",
        OntologyCandidate.status == "pending_publish",
    ).order_by(OntologyCandidate.id).with_for_update())).all()
    for candidate in source_models:
        await apply_source_model(db, tenant_id=tenant_id, actor_id=actor_id, candidate=candidate)
        candidate.status = "published"
        candidate.payload = {**candidate.payload, "published_version": next_version}
    if source_models:
        promoted["source_models"] = len(source_models)
    await db.flush()
    objects = await list_published_objects(db, tenant_id, include_runtime_config=True)
    relations = await list_published_relations(db, tenant_id, include_runtime_config=True)
    mappings = [
        mapping_payload(row)
        for row in (await db.execute(select(OntologyMapping).where(OntologyMapping.tenant_id == tenant_id).order_by(OntologyMapping.id))).scalars().all()
    ]
    version = OntologyVersion(
        tenant_id=tenant_id,
        version=next_version,
        title=title or f"Object model v{next_version}",
        snapshot={"objects": objects, "relations": relations, "mappings": mappings},
        status="published",
        published_by=actor_id,
        published_at=datetime.now(),
    )
    db.add(version)
    await log_ontology_action(db, tenant_id=tenant_id, action="publish", resource_type="ontology_version", resource_id=None, actor_id=actor_id, detail={"version": next_version, "promoted": promoted})
    await db.flush()
    return {
        "version": version.version,
        "title": version.title,
        "snapshot": version.snapshot,
        "promoted": promoted,
        "published_at": version.published_at.isoformat() if version.published_at else None,
    }


async def _promote_drafts(db: AsyncSession, *, tenant_id: int, actor_id: int | None) -> dict[str, int]:
    objects = (await db.execute(
        select(OntologyObject).options(selectinload(OntologyObject.fields))
        .where(OntologyObject.tenant_id == tenant_id, OntologyObject.status != "deprecated")
    )).scalars().all()
    live_codes = {obj.code for obj in objects}
    draft_objects = [obj for obj in objects if obj.status == "draft"]
    for obj in draft_objects:
        obj.status = "published"
        obj.updated_by = actor_id
    draft_fields = [field for obj in objects for field in obj.fields if field.status == "draft"]
    for field in draft_fields:
        field.status = "published"
    relations = (await db.execute(
        select(OntologyRelation).where(OntologyRelation.tenant_id == tenant_id, OntologyRelation.status == "draft")
    )).scalars().all()
    draft_relations = [rel for rel in relations if {rel.source_object_code, rel.target_object_code} <= live_codes]
    for rel in draft_relations:
        rel.status = "published"
    await db.flush()
    return {"objects": len(draft_objects), "fields": len(draft_fields), "relations": len(draft_relations)}


def visible_version_snapshot(snapshot: dict, user: dict) -> dict:
    if user.get("is_admin"):
        return snapshot
    return {
        **snapshot,
        "objects": [{key: value for key, value in item.items() if key not in {"record_binding", "record_sources", "business_interface"}}
                    for item in snapshot.get("objects", [])],
        "relations": [{key: value for key, value in item.items() if key not in {"record_link", "source_model_match"}}
                      for item in snapshot.get("relations", [])],
    }


async def impact_analysis(
    db: AsyncSession,
    *,
    tenant_id: int,
    object_code: str | None = None,
    field_code: str | None = None,
    include_runtime_config: bool = False,
) -> dict[str, Any]:
    impacted_forms: list[dict[str, Any]] = []
    impacted_relations: list[dict[str, Any]] = []
    impacted_mappings: list[dict[str, Any]] = []
    impacted_knowledge: list[dict[str, Any]] = []
    obj = await db.scalar(select(OntologyObject).where(OntologyObject.tenant_id == tenant_id, OntologyObject.code == object_code)) if object_code else None

    if obj:
        for binding in record_bindings(obj) if include_runtime_config else []:
            bound_field = binding["property_fields"].get(field_code) if field_code else None
            if field_code and not bound_field:
                continue
            form = await db.get(Form, binding["form_id"])
            if form and form.tenant_id == tenant_id:
                impact = f"记录来源字段 {bound_field}" if bound_field else "对象记录来源"
                impacted_forms.append({"id": form.id, "name": form.name, "code": form.code, "impact": impact})

        relations = (await db.execute(
            select(OntologyRelation)
            .where(
                OntologyRelation.tenant_id == tenant_id,
                OntologyRelation.status != "deprecated",
                or_(OntologyRelation.source_object_code == obj.code, OntologyRelation.target_object_code == obj.code),
            )
            .order_by(OntologyRelation.code)
        )).scalars().all()
        for rel in relations:
            link = record_link(rel) or _source_model_match(rel) or {}
            link_fields = {link.get("source_field") if rel.source_object_code == obj.code else None,
                           link.get("target_field") if rel.target_object_code == obj.code else None}
            if field_code and field_code not in link_fields:
                continue
            impacted_relations.append({
                "id": rel.id,
                "name": rel.name,
                "code": rel.code,
                "impact": "关系匹配字段" if field_code else ("关系一端，已配置记录匹配" if link else "关系一端"),
            })

        mappings_query = select(OntologyMapping).where(OntologyMapping.tenant_id == tenant_id, OntologyMapping.target_object_code == obj.code)
        if field_code:
            mappings_query = mappings_query.where(OntologyMapping.target_field_code == field_code)
        impacted_mappings.extend(
            {**mapping_payload(row), "name": f"{row.source_entity}.{row.source_field}", "impact": f"映射到 {row.target_field_code or obj.code}"}
            for row in (await db.execute(mappings_query)).scalars().all()
        )

        if not field_code:
            links = (await db.execute(
                select(KnowledgeObjectLink).where(KnowledgeObjectLink.tenant_id == tenant_id, KnowledgeObjectLink.object_type == obj.code).limit(100)
            )).scalars().all()
            impacted_knowledge.extend({"id": link.id, "document_id": link.document_id, "name": link.object_name, "impact": "知识对象链接"} for link in links)

    blocking = bool(impacted_forms or impacted_relations or impacted_mappings)
    return {
        "blocking": blocking,
        "items": {
            "forms": impacted_forms,
            "relations": impacted_relations,
            "mappings": impacted_mappings,
            "knowledge": impacted_knowledge,
        },
        "warnings": ["修改或废弃会影响记录来源、关系或字段映射。"] if blocking else [],
    }


async def log_ontology_action(
    db: AsyncSession,
    *,
    tenant_id: int,
    action: str,
    resource_type: str,
    resource_id: int | None,
    actor_id: int | None,
    detail: dict[str, Any],
) -> None:
    db.add(OntologyPublishLog(
        tenant_id=tenant_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        actor_id=actor_id,
        detail=detail,
    ))
    db.add(AuditLog(
        tenant_id=tenant_id,
        user_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        new_values=json.dumps(detail, ensure_ascii=False),
    ))
