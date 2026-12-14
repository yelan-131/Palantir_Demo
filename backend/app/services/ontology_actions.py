"""Controlled ontology actions: immutable evidence, user-bound previews and object history."""

import hashlib
import hmac
import json
from datetime import datetime

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select, tuple_

from app.config import settings
from app.core.principal import current_tenant_id, current_user_id
from app.models.relational import OntologyRecordMetadata, Role, User, UserRole, WorkflowInstance
from app.services import field_uniqueness
from app.services.ontology_analysis import calculate, evaluate_request
from app.services.ontology_interfaces import ACTIONS, StrictBody, business_date
from app.services.ontology_service import log_ontology_action
from app.services.ontology_sets import Address, AnalysisRequest, Graph, Ref

LABELS = {"quality_review": "质量复核", "material_substitution": "材料替代评审"}
STALE = "对象、证据或审批配置已变化，请刷新分析后重新申请"


class SubmitAction(StrictBody):
    analysis: AnalysisRequest
    target_instance_id: Ref
    token: str = Field(pattern="^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=500)


class CompleteAction(StrictBody):
    outcome: str = Field(min_length=1, max_length=1000)


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _signature(user, digest, history):
    latest = history[0] if history else None
    payload = [current_tenant_id(user), current_user_id(user), business_date(), digest,
               [latest["id"], latest["status"]] if latest else None]
    return hmac.digest(settings.SECRET_KEY.encode(), _json(payload).encode(), "sha256").hex()


def _canonical(graph, result):
    def address(ref):
        return graph.seen[ref["instance_id"]].address()
    return AnalysisRequest(kind=result["kind"], roots=[address(ref) for ref in result["roots"]],
                           fit=address(result["fit"]) if result.get("fit") else None,
                           material=address(result["material"]) if result.get("material") else None)


def _evidence(graph, result, target):
    """Only the chosen target, its proof and its decision inputs belong to the action."""
    request = _canonical(graph, result)
    if target.role == "product_instance":
        proof = next(item for item in result["items"] if item["instance_id"] == target.id)
    else:
        proof = {k: result.get(k) for k in ("fit", "product_spec", "material_grade", "process_version",
                                          "material", "selected_trial", "status", "checks", "substitution")}
    nodes = {}

    def flatten(value):
        if isinstance(value, list):
            return [flatten(entry) for entry in value]
        if isinstance(value, dict):
            if "instance_id" in value:
                node = graph.seen[value["instance_id"]]
                nodes[node.id] = {
                    "version": node.view.form_version, "key": node.key,
                    "role": node.role, "fields": node.interface["fields"],
                    "values": {slot: node.slot(slot) for slot in node.interface["fields"]},
                }
            return {k: flatten(v) for k, v in value.items() if k not in {"label", "object_name", "name"}}
        return value

    snapshot = [request.model_dump(), flatten(proof), nodes, target.interface["action"]]
    return hashlib.sha256(_json(snapshot).encode()).hexdigest()


def _targets(graph, result):
    if result["kind"] == "trace":
        return [graph.seen[item["instance_id"]] for item in result["items"]]
    if result["kind"] == "match" and result.get("fit"):
        return [graph.seen[result["fit"]["instance_id"]]]
    return []


def _blocked(graph, result, target):
    if graph.day != business_date():
        return "日期推演仅供查阅，请切回今天后再申请。"
    if not result["complete"]:
        return "证据不完整，暂不能申请。"
    if target.role == "product_instance":
        item = next(item for item in result["items"] if item["instance_id"] == target.id)
        if item["state"] != "active":
            return "只有已确认在役的产品可以申请质量复核。"
    elif target.role == "process_fit":
        if not result.get("substitution"):
            return "请选择与原牌号不同的备选材料。"
        if result["status"] != "candidate":
            return "全部五项通过后才能申请材料替代评审。"
    else:
        return "此对象未定义业务动作。"
    if not target.interface["action"]["enabled"]:
        return "该对象类型尚未启用审批动作。"
    return None


def _members(tenant, role_id):
    query = select(User.id, User.is_admin, User.username).where(User.tenant_id == tenant, User.is_active.is_(True))
    if role_id is None:
        return query.where(User.is_admin.is_(True))
    ids = select(UserRole.user_id).join(Role, Role.id == UserRole.role_id).where(
        Role.tenant_id == tenant, UserRole.tenant_id == tenant, UserRole.role_id == role_id,
    )
    return query.where(User.id.in_(ids))


async def _actor(db, tenant, uid, role_id):
    row = (await db.execute(_members(tenant, role_id).where(User.id == uid))).first()
    if row is None:
        raise HTTPException(403, "当前账号不具有此动作所需的角色")
    return {"uid": uid, "tenant_id": tenant, "sub": row.username, "is_admin": row.is_admin}


def _status(instance, action):
    return "completed" if instance.status == "approved" and action.get("completion") else instance.status


def _record_id(node):
    return node.obj.tenant_id, node.obj.id, *node.endpoint[:2]


async def action_sources(graph, action):
    """Apply the original source permissions to both inbox and object history reads."""
    query = AnalysisRequest.model_validate(action["analysis"])
    roots = [await graph.locate(address) for address in query.roots]
    material = await graph.locate(query.material) if query.material else None
    return roots, material


async def history_for(graph, targets, *, for_write=False):
    """Never reuse the history of a deleted record, even when a storage ID was recycled."""
    if not targets:
        return {}
    m = OntologyRecordMetadata
    metadata = await graph.db.scalars(select(m).where(
        m.tenant_id == graph.tenant,
        tuple_(m.object_id, m.form_id, m.record_id).in_([_record_id(n)[1:] for n in targets]),
    ))
    by_record = {(row.tenant_id, row.object_id, row.form_id, row.record_id): row for row in metadata}
    latest = {}
    for node in targets:
        row = by_record.get(_record_id(node))
        if row and row.record_created_at == node.endpoint[2]:
            for identifier in row.metadata_json.get("action_ids", [])[-20:]:
                latest[identifier] = node
    histories = {node.id: [] for node in targets}
    if latest:
        granted = {}
        visibility = graph.independent()
        instances = await graph.db.scalars(select(WorkflowInstance).where(
            WorkflowInstance.tenant_id == graph.tenant, WorkflowInstance.id.in_(latest),
        ).order_by(WorkflowInstance.id.desc()))
        for instance in instances:
            node = latest[instance.id]
            action = json.loads(instance.workflow_state or "{}").get("ontology_action")
            if not action or action["target"]["instance_id"] != node.id:
                continue
            status = _status(instance, action)
            actor = current_user_id(graph.user)
            participant = actor in {instance.initiator_id, action["reviewer_id"]}
            if participant and not for_write:
                role_key = "submit_role_id" if actor == instance.initiator_id else "review_role_id"
                role_id = node.interface["action"][role_key]
                if role_id not in granted:
                    granted[role_id] = await graph.db.scalar(_members(graph.tenant, role_id).where(User.id == actor))
                participant = bool(granted[role_id]) and ACTIONS.get(node.role) == action["kind"]
                if participant:
                    try:
                        await action_sources(visibility, action)
                    except HTTPException as exc:
                        if exc.status_code not in {403, 404, 409, 422}:
                            raise
                        participant = False
            summary = {"id": instance.id, "kind": action["kind"], "status": status,
                       "created_at": instance.created_at.isoformat(), "participant": participant,
                       "can_complete": (participant and status == "approved" and actor == instance.initiator_id
                                        and graph.day == business_date() and node.interface["action"]["enabled"]
                                        and ACTIONS.get(node.role) == action["kind"])}
            if participant:
                summary["view"] = ("initiated" if actor == instance.initiator_id
                                   else "pending" if status == "pending" else "processed")
            if participant and action.get("completion") and not for_write:
                summary["completed_at"] = action["completion"]["at"]
                if actor == instance.initiator_id:
                    summary["outcome"] = action["completion"]["outcome"]
            histories[node.id].append(summary)
    return histories


async def offers(graph, result):
    targets = _targets(graph, result)
    histories = await history_for(graph, targets)
    allowed = {}
    actions = []
    for node in targets:
        kind = ACTIONS[node.role]
        history = histories[node.id]
        reason = _blocked(graph, result, node)
        if any(item["status"] in {"pending", "approved"} for item in history):
            reason = "该对象已有审批中或待反馈的申请。"
        if not reason:
            role_id = node.interface["action"]["submit_role_id"]
            if role_id not in allowed:
                allowed[role_id] = await graph.db.scalar(_members(graph.tenant, role_id).where(
                    User.id == current_user_id(graph.user),
                ))
            if not allowed[role_id]:
                reason = "你没有该动作的申请权限。"
        offer = {"kind": kind, "target": node.ref(), "history": [h for h in history if h["participant"]], "reason": reason}
        if not reason:
            offer["token"] = _signature(graph.user, _evidence(graph, result, node), history)
        actions.append(offer)
    return actions


async def _link_history(db, target, instance):
    tenant, obj_id, form_id, record_id = _record_id(target)
    row = await db.get(OntologyRecordMetadata, (tenant, obj_id, form_id, record_id), with_for_update=True)
    if row is None:
        row = OntologyRecordMetadata(tenant_id=tenant, object_id=obj_id, form_id=form_id, record_id=record_id)
        db.add(row)
    metadata = row.metadata_json if row.record_created_at == target.endpoint[2] else {"tags": None, "properties": []}
    row.record_created_at = target.endpoint[2]
    row.metadata_json = {**metadata, "action_ids": [*metadata.get("action_ids", []), instance.id]}


async def audit(db, user, instance, action, event):
    await log_ontology_action(
        db, tenant_id=instance.tenant_id, actor_id=current_user_id(user), action=event,
        resource_type="ontology_action", resource_id=instance.id,
        detail={"kind": action["kind"], "object_id": action["target"]["object_id"],
                "status": _status(instance, action), "evidence_digest": action["digest"]},
    )


async def revalidate(db, user, action, *, graph=None):
    graph = graph or await Graph.open(db, user)
    result = await evaluate_request(graph, AnalysisRequest.model_validate(action["analysis"]))
    node = next((item for item in _targets(graph, result) if item.id == action["target"]["instance_id"]), None)
    if node is None or _blocked(graph, result, node) or _evidence(graph, result, node) != action["digest"]:
        raise HTTPException(409, STALE)
    return result


async def _choose_reviewer(db, user, policy, action):
    tenant = current_tenant_id(user)
    members = await db.execute(_members(tenant, policy["review_role_id"]).where(
        User.id != current_user_id(user),
    ).order_by(User.id))
    for uid, admin, username in members:
        try:
            await revalidate(db, {"uid": uid, "tenant_id": tenant, "is_admin": admin, "sub": username}, action)
        except HTTPException as exc:
            if exc.status_code not in {403, 404, 409, 422}:
                raise
            continue
        return uid
    raise HTTPException(409, "没有可独立审批且能核对相同证据的用户，请检查审批角色与数据权限")


async def submit(db, user, body):
    from app.services.ontology_approval import start_approval

    tenant = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant)
    graph, result = await calculate(db, user, body.analysis)
    target = next((node for node in _targets(graph, result) if node.id == body.target_instance_id), None)
    if not target or _blocked(graph, result, target):
        raise HTTPException(409, STALE)
    policy = target.interface["action"]
    await _actor(db, tenant, current_user_id(user), policy["submit_role_id"])
    history = (await history_for(graph, [target], for_write=True))[target.id]
    if any(item["status"] in {"pending", "approved"} for item in history):
        raise HTTPException(409, "该对象已有审批中或待反馈的申请")
    digest = _evidence(graph, result, target)
    if not hmac.compare_digest(_signature(user, digest, history), body.token):
        raise HTTPException(409, STALE)
    action = {"kind": ACTIONS[target.role], "target": target.address().model_dump(exclude_none=True),
              "analysis": _canonical(graph, result).model_dump(mode="json", exclude_none=True),
              "reason": body.reason, "digest": digest}
    action["reviewer_id"] = await _choose_reviewer(db, user, policy, action)
    instance = await start_approval(db, user, action)
    await _link_history(db, target, instance)
    await audit(db, user, instance, action, "submit")
    return {"id": instance.id, "status": instance.status, "kind": action["kind"]}


async def complete(db, user, workflow_id, body):
    tenant, actor = current_tenant_id(user), current_user_id(user)
    await field_uniqueness.lock(db, tenant)
    instance = await db.scalar(select(WorkflowInstance).filter_by(tenant_id=tenant, id=workflow_id).with_for_update())
    state = json.loads(instance.workflow_state or "{}") if instance else {}
    action = state.get("ontology_action")
    if not action:
        raise HTTPException(404, "未找到申请")
    if actor != instance.initiator_id:
        raise HTTPException(403, "请由发起人填写处理结果")
    if _status(instance, action) != "approved":
        raise HTTPException(409, "只有已通过且尚未反馈的申请可以登记结果")
    graph = await Graph.open(db, user)
    node = await graph.locate(Address.model_validate(action["target"]))
    await _actor(db, tenant, actor, node.interface["action"]["submit_role_id"])
    await action_sources(graph, action)
    if ACTIONS.get(node.role) != action["kind"] or not node.interface["action"]["enabled"]:
        raise HTTPException(409, "原动作已停用，无法登记处理结果")
    action["completion"] = {"at": datetime.now().isoformat(), "outcome": body.outcome, "by": actor}
    instance.workflow_state = _json(state)
    await audit(db, user, instance, action, "complete")
    return {"id": instance.id, "status": "completed", "kind": action["kind"]}
