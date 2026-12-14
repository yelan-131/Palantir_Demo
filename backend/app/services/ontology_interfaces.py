"""Shared semantic slots for published types. Contracts never grant access to records."""

from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.models.relational import OntologyRelation, Role

# Names describe the business role, independently of tenants' form and property codes.
TRACE_CHAIN = ("material_lot", "material_issue", "production_batch", "inspection", "delivery", "product_instance")
ORDER_CHAIN = ("production_order", "process_route", "prototype_validation", "product_revision",
               "product", "requirement", "project", "sales_order")
FIT_ROLES = ("process_fit", "product_spec", "material_grade", "process_version", "aging_test")
ROLE_NAMES = {
    "material_lot": "来料批次", "material_issue": "领料记录", "production_batch": "生产批次",
    "inspection": "检验记录", "delivery": "交付记录", "product_instance": "产品实例",
    "retirement": "退役记录", "production_order": "生产工单", "process_route": "工艺路线",
    "prototype_validation": "样机验证", "product_revision": "产品版本", "product": "产品型号",
    "requirement": "产品需求", "project": "项目", "sales_order": "销售订单",
    "process_fit": "工艺配套", "product_spec": "产品规格", "material_grade": "材料牌号",
    "process_version": "工艺版本", "aging_test": "老化试验",
}
_CONDITION = {"aging_method": "试验方法", "aging_temperature": "试验温度", "aging_hours": "试验时长"}
_WINDOW = {"operation": "工序", "forming_temperature_min": "成型温度下限", "forming_temperature_max": "成型温度上限"}
SLOTS = {
    "delivery": {"customer_name": "客户名称"},
    "product_instance": {"commissioned_on": "投运日期", "operational_status": "运行状态", "retirement_no": "退役单号"},
    "retirement": {"retired_on": "退役日期"},
    "product_spec": {**_CONDITION, **_WINDOW, "strength_min": "抗拉强度下限"},
    "material_grade": {**_WINDOW, "grade_code": "牌号"},
    "process_version": {"operation": "工序", "forming_temperature": "成型设定温度"},
    "aging_test": {**_CONDITION, "grade_code": "牌号", "tensile_strength": "抗拉强度", "specimen_code": "试样编号"},
}
UNITS = {"aging_hours": "h", "tensile_strength": "MPa", "strength_min": "MPa",
         **{k: "℃" for k in ("aging_temperature", "forming_temperature", "forming_temperature_min", "forming_temperature_max")}}
OPTIONAL = {"specimen_code", "retirement_no"}
ACTIONS = {"product_instance": "quality_review", "process_fit": "material_substitution"}
# Catalog and workflow identifiers are stored as PostgreSQL INTEGER.
MAX_CATALOG_ID = 2**31 - 1
CatalogId = Annotated[int, Field(gt=0, le=MAX_CATALOG_ID, strict=True)]
DEFAULT_ROLES = {("plm_lifecycle_" + role): role for role in ROLE_NAMES if role not in FIT_ROLES}
DEFAULT_ROLES.update({key: role for role in FIT_ROLES for key in (role, "demo_relation_" + role)})


def business_date():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PathStep(StrictBody):
    relation_id: CatalogId
    direction: Literal["incoming", "outgoing"]


class NamedSet(StrictBody):
    name: str = Field(min_length=1, max_length=40)
    steps: list[PathStep] = Field(min_length=1, max_length=12)


class ActionPolicy(StrictBody):
    enabled: bool = False
    submit_role_id: CatalogId | None = None
    review_role_id: CatalogId | None = None


class InterfaceBody(StrictBody):
    role: str | None = Field(default=None, max_length=60)
    fields: dict[str, str] = Field(default_factory=dict, max_length=20)
    sets: list[NamedSet] = Field(default_factory=list, max_length=12)
    action: ActionPolicy = Field(default_factory=ActionPolicy)


def interface_for(obj) -> dict:
    saved = (obj.metadata_json or {}).get("business_interface")
    if isinstance(saved, dict):
        return InterfaceBody.model_validate(saved).model_dump()
    role = DEFAULT_ROLES.get(obj.code)
    available = {field.code for field in obj.fields if field.status == "published"}
    return InterfaceBody(role=role, fields={key: key for key in SLOTS.get(role, {}) if key in available}).model_dump()


def contract_catalog():
    return [{
        "role": role, "name": label, "action_type": ACTIONS.get(role),
        "fields": [{"code": code, "name": name, "unit": UNITS.get(code), "optional": code in OPTIONAL}
                   for code, name in SLOTS.get(role, {}).items()],
    } for role, label in ROLE_NAMES.items()]


def valid_unit(slot, field) -> bool:
    declared = str((field.metadata_json or {}).get("unit") or "").strip().replace("°C", "℃")
    return not declared or slot not in UNITS or declared == UNITS[slot]


def follow_step(current, rel, direction):
    if rel:
        source, target = rel.source_object_code, rel.target_object_code
        if direction == "incoming":
            source, target = target, source
        if source == current:
            return target
    raise HTTPException(422, "路径中的关系未发布、方向有误或端点不连续")


async def validate_interface(db, obj, body, bindings):
    tenant_id = obj.tenant_id
    if body.role is not None and body.role not in ROLE_NAMES:
        raise HTTPException(422, "请选择有效的业务接口")
    slots = SLOTS.get(body.role, {})
    if (body.fields.keys() - slots.keys() or slots.keys() - OPTIONAL - body.fields.keys()
            or len(set(body.fields.values())) != len(body.fields)):
        raise HTTPException(422, "请为每个必需项分别选择对应的对象属性")
    mapped = {code for binding in bindings for code in binding["property_fields"]}
    available = {field.code: field for field in obj.fields if field.status == "published" and field.code in mapped}
    for key, code in body.fields.items():
        if code not in available:
            raise HTTPException(422, f"「{slots[key]}」需要已发布且有来源的属性")
        if not valid_unit(key, available[code]):
            raise HTTPException(422, f"「{slots[key]}」的单位应为 {UNITS[key]}，请先在来源中换算")
    if body.action.enabled and body.role not in ACTIONS:
        raise HTTPException(422, "此业务接口未定义审批动作")
    roles = {body.action.submit_role_id, body.action.review_role_id} - {None}
    if roles and set(await db.scalars(select(Role.id).where(Role.tenant_id == tenant_id, Role.id.in_(roles)))) != roles:
        raise HTTPException(422, "请选择当前租户的角色")
    if len({item.name for item in body.sets}) != len(body.sets):
        raise HTTPException(422, "同一类型下的对象集不能重名")
    ids = {step.relation_id for item in body.sets for step in item.steps}
    if ids:
        relations = {rel.id: rel for rel in await db.scalars(select(OntologyRelation).where(
            OntologyRelation.tenant_id == tenant_id, OntologyRelation.status == "published", OntologyRelation.id.in_(ids),
        ))}
        for item in body.sets:
            current = obj.code
            for step in item.steps:
                current = follow_step(current, relations.get(step.relation_id), step.direction)
