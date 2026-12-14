"""Bridge between managed object actions and the normal versioned approval inbox."""

import json
from urllib.parse import urlencode

from fastapi import HTTPException
from sqlalchemy import select

from app.core.principal import current_tenant_id, current_user_id
from app.models.relational import WorkflowApproval, WorkflowDef, WorkflowInstance
from app.services import ontology_actions as actions
from app.services.ontology_sets import Address, Graph
from app.services.workflow_approvals import _add_approval_notifications, _set_current_assignees
from app.services.workflow_definitions import WorkflowDefCreate, stage_workflow_definition

DOMAIN = "ontology-action:"


def managed(config):
    return str(config.get("domainCode", "")).startswith(DOMAIN)


async def start_approval(db, user, action):
    tenant = current_tenant_id(user)
    name = actions.LABELS[action["kind"]]
    config = {"domainCode": DOMAIN + action["kind"], "steps": [
        {"node_id": "start", "name": "提交申请", "type": "start"},
        {"node_id": "review", "name": name, "type": "approval", "approval_mode": "single"},
        {"node_id": "end", "name": "审批结束", "type": "end"},
    ]}
    # The tenant write lock is already held. Reuse only the exact managed single-step definition.
    candidates = await db.scalars(select(WorkflowDef).filter_by(tenant_id=tenant, name=name, status="published"))
    definition = next((item for item in candidates if json.loads(item.config) == config), None)
    if not definition:
        definition = await stage_workflow_definition(db, WorkflowDefCreate(
            name=name, description="从对象详情或关系图提交的业务申请", config=config, status="published",
        ), user)
    state = {"current_node": "review", "current_step": 1, "resource_type": "ontology_action",
             "variables": {}, "ontology_action": action}
    _set_current_assignees(state, [action["reviewer_id"]])
    instance = WorkflowInstance(
        tenant_id=tenant, workflow_id=definition.id, workflow_version=definition.version,
        initiator_id=current_user_id(user), status="pending", title=name,
        workflow_state=json.dumps(state, ensure_ascii=False), form_data="{}",
    )
    db.add(instance)
    await db.flush()
    db.add(WorkflowApproval(instance_id=instance.id, approver_id=action["reviewer_id"], node_id="review"))
    await _add_approval_notifications(db, tenant, [action["reviewer_id"]], name, instance.id)
    return instance


async def _review_fields(db, user, action, graph):
    """Render only the current reader's evidence after matching the submitted digest."""
    try:
        result = await actions.revalidate(db, user, action, graph=graph.independent())
    except HTTPException as exc:
        if exc.status_code not in {403, 404, 409, 422}:
            raise
        return {"复核提示": "证据或审批配置已变化，无法按原申请通过。请核实后驳回或撤销。"}
    if result["kind"] == "match":
        return {
            "产品规格": result["product_spec"]["key"], "工艺版本": result["process_version"]["key"],
            "原材料": result["material_grade"]["key"], "依据试验": result["selected_trial"]["key"],
            **{check["label"]: check["explanation"] for check in result["checks"]},
        }
    item = next(row for row in result["items"] if row["instance_id"] == action["target"]["instance_id"])
    return {"投运日期": item["commissioned_on"], "当前状态": "在役",
            "追溯路径": " → ".join(step["key"] for step in item["paths"][0]),
            "证据路径数": len(item["paths"])}


async def visible_approval(db, user, instance, state, *, graph=None):
    """Never serialize internal evidence, digests, original state or unprojected identifiers."""
    action = state["ontology_action"]
    actor, tenant = current_user_id(user), current_tenant_id(user)
    if actor not in {instance.initiator_id, action["reviewer_id"]} and not user.get("is_admin"):
        return None
    graph = graph or await Graph.open(db, user)
    try:
        node = await graph.locate(Address.model_validate(action["target"]))
        policy = node.interface["action"]
        if actions.ACTIONS.get(node.role) != action["kind"]:
            return None
        if actor == action["reviewer_id"]:
            await actions._actor(db, tenant, actor, policy["review_role_id"])
        elif actor == instance.initiator_id:
            await actions._actor(db, tenant, actor, policy["submit_role_id"])
        roots, material = await actions.action_sources(graph, action)
        data = {"申请事项": actions.LABELS[action["kind"]], "对象": node.key, "申请理由": action["reason"]}
        data["来源对象"] = "、".join(root.key for root in roots)
        if material:
            data["拟替代材料"] = material.key
        if instance.status == "pending":
            data.update(await _review_fields(db, user, action, graph))
        if action.get("completion"):
            data["处理结果"] = action["completion"]["outcome"]
    except HTTPException as exc:
        if exc.status_code not in {403, 404, 409, 422}:
            raise
        return None
    safe = {key: state.get(key) for key in ("current_node", "current_step", "resource_type",
                                           "current_assignee_ids", "current_assignee_id")}
    route = "/data-center/objects?" + urlencode({"view": "browse", "objectType": node.obj.id, "objectInstance": node.id})
    return data, safe, route


async def authorize_review(db, user, instance, state, approval, decision, comment):
    action = state["ontology_action"]
    actor, tenant = current_user_id(user), current_tenant_id(user)
    if not approval or actor == instance.initiator_id or actor != action["reviewer_id"]:
        raise HTTPException(403, "仅本次指定的独立审批人可以处理此申请")
    if decision == "reject" and not (comment or "").strip():
        raise HTTPException(422, "请填写驳回原因")
    graph = await Graph.open(db, user)
    node = await graph.locate(Address.model_validate(action["target"]))
    policy = node.interface["action"]
    await actions._actor(db, tenant, actor, policy["review_role_id"])
    if decision == "approve":
        initiator = await actions._actor(db, tenant, instance.initiator_id, policy["submit_role_id"])
        await actions.revalidate(db, initiator, action)
        await actions.revalidate(db, user, action)
    elif not await visible_approval(db, user, instance, state, graph=graph):
        raise HTTPException(403, "当前账号无法查看此申请的来源对象")
