"""Server-owned manufacturing checks shared by object details, explorer, AI and approval."""

import re
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from pydantic import Field

from app.services.ontology_interfaces import FIT_ROLES, StrictBody
from app.services.ontology_sets import MAX_RESULTS, Address, AnalysisRequest, Graph

CONDITION = ("aging_method", "aging_temperature", "aging_hours")
PARTICIPANTS = ("product_spec", "material_grade", "process_version")


def _text(value):
    if isinstance(value, str) and "****" not in value and value.strip() != "••••••":
        return value.strip() or None
    return None


def _code(value):
    return str(value) if type(value) is int else _text(value)


def _number(value):
    literal = str(value).strip()
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", literal) or len(literal) > 80:
        return None
    try:
        number = Decimal(literal)
        return number if number.is_finite() and abs(number.adjusted()) <= 100 else None
    except InvalidOperation:
        return None


def _condition(node):
    return tuple((_text if key == "aging_method" else _number)(node.slot(key)) for key in CONDITION)


async def _trials(graph, material):
    grade = _code(material.slot("grade_code"))
    trials = {}
    if not grade:
        return []
    relations = list(graph.adjacent(material.obj.code, {"aging_test"}))
    if not relations:
        graph.warn("尚未发布材料与试验的关联，不能仅凭牌号选用试验。")
    for rel, outgoing, _ in relations:
        for node, via in await graph.neighbors(material, rel, outgoing):
            other = _code(node.slot("grade_code"))
            if other != grade:
                graph.warn("关联试验的牌号不一致或受限，请核对试验与材料的关联。")
            else:
                trials.setdefault(node, via)
    return list(trials.items())


def _select_trial(product, trials, complete):
    condition = _condition(product)
    method, temperature, hours = condition
    if None in condition or hours < 0:
        return None, "待补齐产品要求的试验方法、温度与时长。"
    if not complete:
        return None, "试验资料不完整，待核对同条件试验。"
    description = f"{method} · {temperature} ℃ · {hours} h"
    matches = []
    for trial in trials:
        actual = _condition(trial)
        if any(value is not None and value != expected for value, expected in zip(actual, condition)):
            continue
        if None in actual:
            return None, f"{description}。可能符合条件的试验缺少关键数据。"
        matches.append(trial)
    if not matches:
        return None, f"{description}。待补齐该牌号的同条件试验。"
    if len(matches) != 1 or matches[0].duplicate_key:
        return None, f"{description}。同条件试验或试验编号不唯一，请确认取值规则。"
    trial = matches[0]
    specimen = _code(trial.slot("specimen_code"))
    source = f"记录 {trial.key}" + (f"，试样 {specimen}" if specimen else "")
    return trial, f"{description}，取自{source}。"


def _check(code, label, passed, explanation):
    return {"code": code, "label": label, "status": "pending" if passed is None else "pass" if passed else "fail",
            "explanation": explanation}


def _window(code, label, node, setpoint):
    low, high = (_number(node.slot(name)) for name in ("forming_temperature_min", "forming_temperature_max"))
    if None in (low, high, setpoint) or low > high:
        return _check(code, label, None, "请核对成型温度设定值和允许范围上下限。")
    passed = low <= setpoint <= high
    return _check(code, label, passed, f"设定 {setpoint} ℃{'在' if passed else '超出'}允许范围 {low}–{high} ℃。")


def evaluate(product, material, process, trials, complete):
    trial, description = _select_trial(product, trials, complete)
    strength = _number(trial.slot("tensile_strength")) if trial else None
    minimum = _number(product.slot("strength_min"))
    measured = strength is not None and minimum is not None and min(strength, minimum) >= 0
    operations = [_text(node.slot("operation")) for node in (product, material, process)]
    temperature = _number(process.slot("forming_temperature"))
    checks = [
        _check("condition", "筛选同条件试验", True if trial else None, description),
        _check("strength", "比较老化后抗拉强度", strength >= minimum if measured else None,
               f"实测 {strength} MPa {'≥' if strength >= minimum else '<'} 产品下限 {minimum} MPa。"
               if measured else "待核对同条件实测强度和产品下限。"),
        _check("operation", "核对工序", len(set(operations)) == 1 if all(operations) else None,
               f"产品 {operations[0]} · 材料 {operations[1]} · 工艺 {operations[2]}。"
               if all(operations) else "待补齐产品、材料和工艺的工序。"),
        _window("product-temperature", "核对产品温度范围", product, temperature),
        _window("material-temperature", "核对材料加工窗口", material, temperature),
    ]
    states = {check["status"] for check in checks}
    return {"status": "rejected" if "fail" in states else "candidate" if states == {"pass"} else "pending",
            "checks": checks, "selected_trial": trial.ref() if trial else None}


async def match(graph, root, body):
    if root.role not in FIT_ROLES[:-1]:
        raise HTTPException(422, "请从工艺配套、产品规格、材料牌号或工艺版本发起适配分析")
    fits = [root] if root.role == "process_fit" else [node for node, _ in await graph.related(root, "process_fit")]
    if len(fits) > MAX_RESULTS:
        graph.warn("关联的配套过多，请从指定配套记录发起分析。")
    base = {"kind": "match", "fits": [item.ref() for item in fits[:MAX_RESULTS]]}
    if body.fit:
        fit = await graph.locate(body.fit)
        if fit not in fits:
            raise HTTPException(422, "所选配套与起点没有已确认的关联")
    elif len(fits) == 1:
        fit = fits[0]
    else:
        graph.warn("请选择要核对的工艺配套。" if fits else "未找到已确认关联的工艺配套。")
        return graph.response(**base, status="pending", checks=[])
    base["fit"] = fit.ref()
    members = {}
    for role in PARTICIPANTS:
        choices = await graph.related(fit, role)
        if len(choices) != 1:
            graph.warn("配套需要唯一且可见的产品、原材料和工艺，请核对已确认的关系。")
            return graph.response(**base, status="pending", checks=[])
        member, via = choices[0]
        members[role] = member
        base[role] = {**member.ref(), "via": via}
    product, original, process = (members[role] for role in PARTICIPANTS)
    material = await graph.locate(body.material) if body.material else original
    if material.obj.id != original.obj.id:
        raise HTTPException(422, "备选材料必须属于原牌号的对象类型")
    grades = [_code(node.slot("grade_code")) for node in (material, original)]
    if not all(grades) or (material is not original and grades[0] == grades[1]):
        graph.warn("牌号为空、受限或与原牌号重复，无法确认替代关系。")
    linked_trials = await _trials(graph, material)
    trials = [node for node, _ in linked_trials]
    result = evaluate(product, material, process, trials, not graph.warnings)
    if result["selected_trial"]:
        result["selected_trial"]["via"] = next(via for node, via in linked_trials
                                                if node.id == result["selected_trial"]["instance_id"])
    return graph.response(**base, **result, material=material.ref(), substitution=original is not material,
                          trial_count=len(trials), trials=[{**node.ref(), "via": via}
                                                           for node, via in linked_trials[:MAX_RESULTS]])


class MatchEvidenceRequest(StrictBody):
    fits: list[Address] = Field(min_length=1, max_length=30)


async def match_evidence(db, user, body):
    """Batch graph annotations. Never derive a decision from a partially loaded visual graph."""
    graph = await Graph.open(db, user)
    results = []
    for address in body.fits:
        graph.warnings = []
        try:
            fit = await graph.locate(address)
            if fit.role != "process_fit":
                continue
            result = await match(graph, fit, AnalysisRequest(kind="match", roots=[address]))
        except HTTPException as exc:
            if exc.status_code not in {403, 404, 409, 422}:
                raise
            continue
        if not result.get("checks"):
            continue
        selected = result.get("selected_trial")
        preview = result["trials"][:100]
        if selected and selected not in preview:
            preview[-1:] = [selected]
        trials = []
        for ref in preview:
            node = graph.seen[ref["instance_id"]]
            trials.append({"key": node.key, "instance_id": node.id, "binding_form": node.view.form_info,
                           "values": {slot: node.slot(slot) for slot in node.interface["fields"]}})
        results.append({
            "fit": fit.ref(), "status": result["status"], "checks": result["checks"],
            "participants": {role: result[role] for role in PARTICIPANTS},
            "selected_trial_id": selected["instance_id"] if selected else None, "trials": trials,
        })
    return results
