import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import insert, select

from app.models.relational import DynamicRecord, Form, FormPermission, OntologyObject, OntologyRecordLink, OntologyRelation
from app.services import records
from app.services.ai import agent_registry
from app.services.ai.relationship_tools import parse_relationship_query, query_object_relationships
from app.services.form_schemas import DynamicRecordCreate, DynamicRecordUpdate
from app.services.ontology_match import _select_trial
from app.services.ontology_sets import Graph
from scripts.import_relationship_demo import import_fixture, validate_fixture, verify
from tests.test_ontology_records import DEFECTS, ORDER, ROOT, configure, instance, object_client  # noqa: F401

pytestmark = pytest.mark.asyncio
ANALYSIS = f"{ROOT}/ontology-analysis"
PROPOSALS = f"{ROOT}/ontology-links/proposals"
POLICY = f"{ROOT}/ontology-relations/1/policy"
SOURCE = {"object_id": 1, "key": ORDER}
INCOMING = {"relation_id": 1, "direction": "incoming"}
OUTGOING = {"relation_id": 1, "direction": "outgoing"}


async def load_demo(sessions, user, name, modify=None):
    fixture_path = Path(__file__).resolve().parents[2] / "data" / "seed" / f"{name}_demo.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    validate_fixture(fixture)
    if modify:
        modify({obj["code"].removeprefix("demo_relation_").removeprefix("plm_lifecycle_"): obj["records"]
                for obj in fixture["objects"]})
    async with sessions.begin() as db:
        await import_fixture(db, user, fixture)
        if not modify and name == "material_fit":
            assert (await verify(db, user, fixture))["record_links"] == 7
        return {obj.code.removeprefix("demo_relation_").removeprefix("plm_lifecycle_"): obj.id
                for obj in await db.scalars(select(OntologyObject))}


async def analyze(client, **body):
    response = await client.post(ANALYSIS, json=body)
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_stored_relationship_schema_upgrades_only_the_bundled_contract():
    name = "graph.query_object_relationships"
    old = {"handler_key": name, "enabled": False, "side_effect": "read", "description": "自定义说明",
           "input_schema": agent_registry._PREVIOUS_RELATIONSHIP_SCHEMA}
    tools = {name: old.copy()}
    agent_registry._refresh_stored_input_schemas(tools)
    refreshed = tools[name]
    assert refreshed["enabled"] is False and refreshed["description"] == "自定义说明"
    assert refreshed["side_effect"] == "read"
    assert refreshed["input_schema"]["properties"]["intent"]["enum"][-2:] == ["impact_trace", "material_match"]
    for changes in ({"handler_key": "custom"}, {"input_schema": {"type": "object", "properties": {}}}):
        custom = {**old, **changes}
        tools = {name: custom.copy()}
        agent_registry._refresh_stored_input_schemas(tools)
        assert tools[name] == custom


async def test_lifecycle_deduplicates_with_full_evidence_and_dates(object_client):
    client, sessions, user = object_client
    ids = await load_demo(sessions, user, "product_lifecycle")
    roots = [{"object_id": ids["material_lot"], "key": f"PLM-IN-0{i}"} for i in (1, 2, 1)]
    request = {"kind": "trace", "roots": roots}
    result = await analyze(client, **request, as_of="2025-09-12")
    assert result["complete"] and result["total"] == 1
    assert result["counts"] == {"active": 1, "retired": 0, "not_started": 0, "unknown": 0}
    assert len(result["roots"]) == 2
    assert len(result["orders"]) == len(result["sales_orders"]) == len(result["customers"]) == 1
    assert result["batches"][0]["key"] == "PLM-LOT-01"
    product = result["items"][0]
    assert product["retired_on"] == "2026-07-15"
    assert product["retirement"]["key"] == "PLM-EOL-01"
    assert len(product["paths"]) == 2
    assert [step["key"] for step in product["paths"][0]] == [
        "PLM-IN-01", "PLM-ISSUE-01", "PLM-LOT-01", "PLM-QC-01", "PLM-DN-01", "PLM-SN-EM40-0001",
    ]
    assert product["paths"][0][1]["via"]["direction"] == "incoming"
    assert product["paths"][0][2]["via"]["origin"] == "rule"
    for day, state in (("2021-08-04", "not_started"), ("2021-08-05", "active"), ("2026-07-15", "retired")):
        assert (await analyze(client, **request, as_of=day))["counts"][state] == 1
    async with sessions() as db:
        query = parse_relationship_query("PLM-IN-01 在 2025-06-01 影响哪些产品？")
        answer = await query_object_relationships(db, user, query)
        assert "在役 1 台" in answer["message"] and product["key"] in answer["message"]
        assert answer["relationship_query"]["object_key"] == "PLM-IN-01"
        assert "token" not in json.dumps(answer) and "actions" not in answer
    user["tenant_id"] = 2
    assert (await client.post(ANALYSIS, json=request)).status_code == 404


async def test_material_checks_original_alternative_pending_and_failure(object_client):
    client, sessions, user = object_client
    ids = await load_demo(sessions, user, "material_fit")
    spec = {"object_id": ids["product_spec"], "key": "FIT-SPEC-01"}
    body = {"kind": "match", "roots": [spec]}
    initial = await analyze(client, **body)
    assert initial["status"] == "candidate" and initial["substitution"] is False
    assert initial["fit"]["key"] == "FIT-01" and initial["selected_trial"]["key"] == "FIT-TEST-A"
    assert initial["selected_trial"]["via"]["origin"] == "rule"
    fit_ref = {"object_id": ids["process_fit"], "instance_id": initial["fit"]["instance_id"]}
    graph_response = await client.post(ANALYSIS + "/match-evidence", json={"fits": [fit_ref]})
    annotation = graph_response.json()["data"][0]
    assert annotation["checks"] == initial["checks"]
    assert annotation["trials"][0]["instance_id"] == annotation["selected_trial_id"]
    assert "actions" not in annotation and "token" not in annotation
    async with sessions() as db:
        args = parse_relationship_query("FIT-01 与 FIT-MAT-C 是否适配？")
        answer = await query_object_relationships(db, user, args)
        assert "不满足适配条件" in answer["message"] and "45 MPa" in answer["message"]
        inaccessible = await query_object_relationships(db, user, {**args, "material_key": "NONE"})
        assert inaccessible["status"] == "no_match"
        with pytest.raises(HTTPException):
            await query_object_relationships(db, user, {**args, "action": "approve"})
    for grade, status in (("B", "candidate"), ("C", "rejected"), ("D", "pending")):
        material = {"object_id": ids["material_grade"], "key": f"FIT-MAT-{grade}"}
        review = await analyze(client, **body, material=material)
        assert review["status"] == status and review["substitution"]
        assert len(review["checks"]) == 5
        if grade == "C":
            assert [c["code"] for c in review["checks"] if c["status"] == "fail"] == ["strength", "material-temperature"]
        if grade == "D":
            assert review["selected_trial"] is None
    assert (await client.post(ANALYSIS, json={**body, "material": spec})).status_code == 422


async def test_graph_annotations_isolate_incomplete_fit_and_require_published_trial_links(object_client):
    client, sessions, user = object_client

    def incomplete(rows):
        rows["process_fit"].append({**rows["process_fit"][0], "record_no": "INCOMPLETE", "material_no": "UNKNOWN"})

    ids = await load_demo(sessions, user, "material_fit", incomplete)
    addresses = [{"object_id": ids["process_fit"], "key": key} for key in ("INCOMPLETE", "FIT-01")]
    response = await client.post(ANALYSIS + "/match-evidence", json={"fits": addresses})
    assert [(item["fit"]["key"], item["status"]) for item in response.json()["data"]] == [("FIT-01", "candidate")]
    async with sessions.begin() as db:
        rel = await db.scalar(select(OntologyRelation).filter_by(source_object_code="demo_relation_aging_test"))
        rel.status = "draft"
    result = await analyze(client, kind="match", roots=addresses[1:])
    assert not result["complete"] and result["status"] == "pending" and result["selected_trial"] is None
    assert "FIT-TEST-A" not in str(result) and "token" not in result["actions"][0]


async def test_visible_empty_retirement_is_distinct_from_denied_retirement(object_client):
    client, sessions, user = object_client

    def still_active(rows):
        rows["product_instance"][0].pop("retirement_no")
        rows["product_instance"][0]["operational_status"] = "在役"

    ids = await load_demo(sessions, user, "product_lifecycle", still_active)
    request = {"kind": "trace", "roots": [{"object_id": ids["product_instance"], "key": "PLM-SN-EM40-0001"}]}
    result = await analyze(client, **request)
    assert result["complete"] and result["counts"]["active"] == 1
    async with sessions.begin() as db:
        for form in await db.scalars(select(Form).where(Form.code.in_(
            ["plm_lifecycle_product_instance", "plm_lifecycle_retirement"],
        ))):
            db.add(FormPermission(tenant_id=1, form_id=form.id, role_id=1, action="view", effect="allow"))
            if form.code == "plm_lifecycle_product_instance":
                db.add(FormPermission(tenant_id=1, form_id=form.id, role_id=1, action="view",
                                      field_name="retirement_no", effect="deny"))
    user["is_admin"] = False
    result = await analyze(client, **request)
    assert result["counts"]["unknown"] == 1 and not result["complete"]
    assert "token" not in result["actions"][0]


async def test_restricted_reverse_reference_cannot_certify_in_service_status(object_client):
    client, sessions, user = object_client
    await configure(client)
    # Use custom object codes and an incoming retirement link. The reader cannot
    # read order_ref, so the absence of a visible retirement is not evidence.
    async with sessions.begin() as db:
        row = await db.get(DynamicRecord, 1)
        row.data = {**row.data, "eta": "2020-08-04", "category": "在役"}
        retired = await db.get(DynamicRecord, 3)
        retired.data = {**retired.data, "defect_id": "2024-08-04"}
        (await db.get(DynamicRecord, 4)).status = "archived"
    for object_id, config in [
        (1, {"role": "product_instance", "fields": {"commissioned_on": "eta", "operational_status": "category"},
             "action": {"enabled": True, "submit_role_id": 1}}),
        (2, {"role": "retirement", "fields": {"retired_on": "defect_id"}}),
    ]:
        assert (await client.put(f"{ROOT}/ontology-objects/{object_id}/interface", json=config)).status_code == 200
    result = await analyze(client, kind="trace", roots=[SOURCE])
    assert result["counts"]["retired"] == 1
    user["is_admin"] = False
    result = await analyze(client, kind="trace", roots=[SOURCE])
    assert not result["complete"] and result["counts"]["unknown"] == 1
    assert "token" not in result["actions"][0] and "2024-08-04" not in json.dumps(result)


async def test_unrelated_incomplete_trial_does_not_block_another_grade(object_client):
    client, sessions, user = object_client
    ids = await load_demo(sessions, user, "material_fit")
    async with sessions.begin() as db:
        form = await db.scalar(select(Form).filter_by(code="demo_relation_aging_test"))
        row = await records.read_raw(db, form, 2)
        await records.write_fields(db, form, row, {"grade_code": None}, user=user, system=True)
    result = await analyze(client, kind="match", roots=[{"object_id": ids["process_fit"], "key": "FIT-01"}])
    assert result["complete"] and result["status"] == "candidate"
    assert result["selected_trial"]["key"] == "FIT-TEST-A" and result["trial_count"] == 1


async def test_hidden_competing_trial_prevents_a_false_unique_match(object_client, monkeypatch):
    client, sessions, user = object_client

    def duplicate(rows):
        rows["aging_test"].append({**rows["aging_test"][0], "record_no": "INVISIBLE-DUPLICATE"})

    ids = await load_demo(sessions, user, "material_fit", duplicate)
    allowed = records.record_allowed

    async def restrict(db, user, form, action, record, **kwargs):
        if record["data"].get("record_no") == "INVISIBLE-DUPLICATE":
            return False
        return await allowed(db, user, form, action, record, **kwargs)

    monkeypatch.setattr(records, "record_allowed", restrict)
    fit = {"object_id": ids["process_fit"], "key": "FIT-01"}
    result = await analyze(client, kind="match", roots=[fit])
    assert result["trial_count"] == 1 and result["selected_trial"] is None
    assert result["status"] == "pending" and not result["complete"]
    assert "INVISIBLE-DUPLICATE" not in str(result) and "token" not in result["actions"][0]
    batch = await client.post(ANALYSIS + "/match-evidence", json={"fits": [fit, fit]})
    assert [row["status"] for row in batch.json()["data"]] == ["pending", "pending"]


async def test_trial_business_keys_are_scoped_to_their_object_type():
    def trial(type_id, hours, *, duplicate=False):
        data = {"aging_method": "A", "aging_temperature": 120, "aging_hours": hours}
        return SimpleNamespace(key="001", obj=SimpleNamespace(id=type_id), slot=data.get, duplicate_key=duplicate)

    chosen = trial(1, 168)
    assert _select_trial(chosen, [chosen, trial(2, 72)], True)[0] is chosen
    assert _select_trial(chosen, [trial(1, 168, duplicate=True), trial(1, 72, duplicate=True)], True)[0] is None
    assert _select_trial(chosen, [chosen, trial(2, 168)], True)[0] is None


async def test_match_checks_all_trials_and_declines_ambiguous_evidence(object_client):
    client, sessions, user = object_client

    def duplicates(rows):
        trial = rows["aging_test"][0]
        rows["aging_test"].extend({**trial, "record_no": f"EXTRA-{i}", "aging_hours": 50} for i in range(105))
        rows["aging_test"].append({**trial, "record_no": "ALSO-MATCHES", "tensile_strength": 10})

    ids = await load_demo(sessions, user, "material_fit", duplicates)
    review = await analyze(client, kind="match", roots=[{"object_id": ids["process_fit"], "key": "FIT-01"}])
    assert review["trial_count"] == 107
    assert review["status"] == "pending" and review["selected_trial"] is None


async def test_named_sets_ignore_preview_cap_apply_permissions_and_validate_steps(object_client):
    client, sessions, user = object_client
    await configure(client)
    async with sessions.begin() as db:
        db.add_all([DynamicRecord(tenant_id=1, form_id=2, status="active",
                                  data={"defect_id": f"FOUND-{i}", "order_ref": ORDER}) for i in range(30)])
    assert len((await instance(client, 1, ORDER))["relations"][0]["records"]) == 20
    body = {"kind": "set", "roots": [SOURCE], "steps": [INCOMING]}
    assert (await analyze(client, **body))["total"] == 32
    assert (await analyze(client, **body, filters=[{"field": "defect_id", "operator": "contains", "value": "FOUND"}]))["total"] == 30
    assert (await client.post(ANALYSIS, json={**body, "steps": [OUTGOING]})).status_code == 422
    endpoint = f"{ROOT}/ontology-objects/1/interface"
    saved = {"sets": [{"name": "相关缺陷", "steps": [INCOMING]}]}
    assert (await client.put(endpoint, json=saved)).json()["data"]["object_sets"] == saved["sets"]
    assert (await client.put(endpoint, json={"sets": [{"name": "错误方向", "steps": [OUTGOING]}]})).status_code == 422
    assert (await client.put(endpoint, json={"role": "product_instance", "fields": {"commissioned_on": "eta"}})).status_code == 422
    assert (await client.put(endpoint, json={"action": {"enabled": True}})).status_code == 422
    user["is_admin"] = False
    assert (await client.put(endpoint, json=saved)).status_code == 403
    assert "business_interface" not in (await client.get(f"{ROOT}/ontology-objects")).json()["data"][0]
    assert (await analyze(client, **body))["total"] == 0
    async with sessions.begin() as db:
        db.add(FormPermission(tenant_id=1, form_id=1, role_id=1, action="view", field_name="completed", effect="deny"))
    reversed_set = await analyze(client, kind="set", roots=[{"object_id": 2, "key": DEFECTS[0]}], steps=[OUTGOING])
    assert not reversed_set["complete"] and reversed_set["total"] == 0


async def test_proposals_require_governed_confirmation_and_honor_intervals(object_client):
    client, sessions, user = object_client
    await configure(client)
    source, target = await instance(client, 2, "ORPHAN"), await instance(client, 1, ORDER)
    body = {"relation_id": 1, "source_instance_id": source["instance_id"], "target_instance_id": target["instance_id"],
            "evidence": "复核交接单", "valid_from": "2021-09-01", "valid_until": "2099-01-01"}
    query = {"kind": "set", "roots": [SOURCE], "steps": [INCOMING]}
    user["is_admin"] = False
    proposal = (await client.post(PROPOSALS, json=body)).json()["data"]
    assert (await client.post(PROPOSALS, json=body)).status_code == 409
    assert not (await client.get(f"{ROOT}/ontology-candidates")).json()["data"]
    endpoint = f"{PROPOSALS}/{proposal['id']}/review"
    decision = {"decision": "approve", "note": "凭单据确认关联"}
    assert (await client.post(endpoint, json=decision)).status_code == 403
    user["is_admin"] = True
    assert (await analyze(client, **query))["total"] == 2
    assert (await client.get(PROPOSALS, params={"relation_id": 1})).json()["data"][0]["source_key"] == "ORPHAN"
    assert (await client.post(f"{ROOT}/ontology-candidates/{proposal['id']}/approve")).status_code >= 400
    assert (await client.post(endpoint, json=decision)).json()["data"]["status"] == "approved"
    assert (await client.post(endpoint, json=decision)).status_code == 409
    assert (await client.post(PROPOSALS, json=body)).status_code == 409
    assert (await analyze(client, **query, as_of="2021-08-31"))["total"] == 2
    assert (await analyze(client, **query, as_of="2099-01-01"))["total"] == 3
    assert (await analyze(client, **query, as_of="2099-01-02"))["total"] == 2
    linked = (await instance(client, 2, "ORPHAN"))["relations"][0]["records"][0]
    assert linked["origin"] == "reviewed" and linked["evidence_note"] == "复核交接单"
    user["is_admin"] = False
    assert "evidence_note" not in (await instance(client, 2, "ORPHAN"))["relations"][0]["records"][0]


async def test_proposal_expiry_is_visible_and_large_ids_are_rejected_at_the_api(object_client, monkeypatch):
    client, _, _ = object_client
    await configure(client)
    monkeypatch.setattr("app.services.ontology_link_policy.business_date", lambda: date(2026, 1, 1))
    body = {"relation_id": 1, "source_instance_id": (await instance(client, 2, "ORPHAN"))["instance_id"],
            "target_instance_id": (await instance(client, 1, ORDER))["instance_id"],
            "evidence": "验收", "valid_until": "2026-01-01"}
    proposal = (await client.post(PROPOSALS, json=body)).json()["data"]
    assert not (await client.get(PROPOSALS)).json()["data"][0]["stale"]
    monkeypatch.setattr("app.services.ontology_link_policy.business_date", lambda: date(2026, 1, 2))
    assert (await client.get(PROPOSALS)).json()["data"][0]["stale"]
    decision = {"decision": "approve", "note": "按有效期复核"}
    assert (await client.post(f"{PROPOSALS}/{proposal['id']}/review", json=decision)).status_code == 409
    invalid = 2**63
    assert (await client.post(f"{PROPOSALS}/{invalid}/review", json=decision)).status_code == 422
    assert (await client.post(PROPOSALS, json={**body, "relation_id": invalid})).status_code == 422
    interface = f"{ROOT}/ontology-objects/1/interface"
    assert (await client.put(interface, json={"action": {"review_role_id": invalid}})).status_code == 422
    steps = [{"relation_id": invalid, "direction": "incoming"}]
    assert (await client.put(interface, json={"sets": [{"name": "测试", "steps": steps}]})).status_code == 422


async def test_manual_edge_projection_deduplicates_and_limits_reachable_edges(object_client, monkeypatch):
    client, sessions, user = object_client
    await configure(client)
    async with sessions.begin() as db:
        await db.execute(insert(OntologyRecordLink), [
            dict(tenant_id=1, relation_id=1, source_form_id=2, target_form_id=1, source_record_id=i,
                 target_record_id=i, source_created_at="left", target_created_at="right")
            for i in range(1, 401)
        ])
        graph = await Graph.open(db, user)
        relation = graph.relations[1]
        sources = [(2, i, "left") for i in range(1, 321)]
        targets = [(1, i, "right") for i in range(360, 60, -1)]
        assert not await graph._manual_links(relation, [], [])
        assert not await graph._manual_links(relation, [(2, 1, "reused")], [(1, 1, "reused")])
        # A record ID from one tuple and creation identity from another must never cross-match.
        assert not await graph._manual_links(relation, [(2, 1, "new"), (2, 501, "left")],
                                             [(1, 1, "new"), (1, 501, "right")])
        assert (await graph._manual_links(relation, [], [(1, 2, "right")]))[0].source_record_id == 2
        assert (await graph._manual_links(relation, [(2, 3, "left")], []))[0].target_record_id == 3
        monkeypatch.setattr("app.services.ontology_sets.MAX_ROWS", 360)
        links = await graph._manual_links(relation, sources, targets)
        assert [link.source_record_id for link in links] == list(range(1, 361))
        assert not graph.warnings
        links = await graph._manual_links(relation, sources + [(2, 361, "left")], targets)
        assert len(links) == 360 and graph.warnings


async def test_cardinality_checks_both_ends_and_counts_rule_and_manual_once(object_client):
    client, sessions, _ = object_client
    await configure(client)
    assert (await client.put(POLICY, json={"cardinality": "one_to_one"})).status_code == 409
    assert (await client.put(POLICY, json={"cardinality": "many_to_one"})).status_code == 200
    async with sessions.begin() as db:
        db.add(DynamicRecord(tenant_id=1, form_id=1, status="active", data={"order_no": "NEW"}))
    manual = {"source_key": DEFECTS[0], "target_key": ORDER, "relation_id": 1}
    endpoint = f"{ROOT}/ontology-links"
    assert (await client.post(endpoint, json=manual)).status_code == 200
    assert (await client.post(endpoint, json={**manual, "target_key": "NEW"})).status_code == 409
    assert (await instance(client, 2, DEFECTS[0]))["relations"][0]["total"] == 1
    dated = {**manual, "source_key": "ORPHAN", "valid_until": "2023-02-01"}
    assert (await client.post(endpoint, json=dated)).status_code == 200
    second = {**manual, "source_key": "ORPHAN", "target_key": "NEW", "valid_from": "2023-02-01"}
    assert (await client.post(endpoint, json=second)).status_code == 409
    assert (await client.post(endpoint, json={**second, "valid_from": "2023-02-02"})).status_code == 200
    assert (await instance(client, 2, "ORPHAN"))["relations"][0]["records"][0]["key"] == "NEW"
    registry = (await client.get(f"{ROOT}/ontology-relations/1/manual-links")).json()["data"]["items"]
    assert [row["active"] for row in registry if row["source_key"] == "ORPHAN"] == [True, False]


async def test_expired_manual_link_does_not_block_new_rule_or_report_false_success(object_client, monkeypatch):
    client, sessions, user = object_client
    await configure(client)
    assert (await client.put(POLICY, json={"cardinality": "many_to_one"})).status_code == 200
    endpoint = f"{ROOT}/ontology-links"
    manual = {"relation_id": 1, "source_key": "ORPHAN", "target_key": ORDER}
    monkeypatch.setattr("app.services.ontology_link_policy.business_date", lambda: date(2025, 9, 23))
    assert (await client.post(endpoint, json={**manual, "valid_until": "2025-09-23"})).status_code == 200
    body = DynamicRecordCreate(data={"order_no": "LOCAL_404"}, status="active")
    with pytest.raises(HTTPException) as caught:
        async with sessions.begin() as db:
            await records.create_record(1, body, db, user, defer_commit=True)
    assert caught.value.status_code == 409 and "基数" in caught.value.detail
    for module in ("ontology_link_policy", "ontology_record_service"):
        monkeypatch.setattr(f"app.services.{module}.business_date", lambda: date(2025, 9, 24))
    assert (await client.post(endpoint, json=manual)).status_code == 409
    async with sessions.begin() as db:
        await records.create_record(1, body, db, user, defer_commit=True)
    section = (await instance(client, 2, "ORPHAN"))["relations"][0]
    assert [record["key"] for record in section["records"]] == ["LOCAL_404"]


async def test_workflow_activation_and_removing_last_source_respect_cardinality(object_client):
    client, sessions, user = object_client
    await configure(client)
    assert (await client.put(POLICY, json={"cardinality": "many_to_one"})).status_code == 200
    manual = {"relation_id": 1, "source_key": "ORPHAN", "target_key": ORDER}
    assert (await client.post(f"{ROOT}/ontology-links", json=manual)).status_code == 200
    async with sessions.begin() as db:
        draft = await db.get(DynamicRecord, 2)
        draft.data = {**draft.data, "order_no": "LOCAL_404"}
    with pytest.raises(HTTPException) as caught:
        async with sessions.begin() as db:
            form = await db.get(Form, 1)
            draft = await records.read_raw(db, form, 2)
            await records.set_record_status(db, form, draft, "pending", user)
    assert caught.value.status_code == 409 and "基数" in caught.value.detail
    async with sessions() as db:
        assert (await db.get(DynamicRecord, 2)).status == "draft"
    models = (await client.get(f"{ROOT}/ontology-objects")).json()["data"]
    source = next(obj for obj in models if obj["db_id"] == 2)["record_sources"][0]
    assert (await client.delete(f"{ROOT}/ontology-objects/2/record-sources/{source['id']}")).status_code == 409


async def test_regular_form_and_object_edits_cannot_break_cardinality(object_client):
    client, sessions, user = object_client
    await configure(client)
    async with sessions.begin() as db:
        db.add(DynamicRecord(tenant_id=1, form_id=1, status="active", data={"order_no": "WO-OTHER"}))
    assert (await client.put(POLICY, json={"cardinality": "many_to_one"})).status_code == 200
    link = {"relation_id": 1, "source_key": DEFECTS[0], "target_key": ORDER}
    assert (await client.post(f"{ROOT}/ontology-links", json=link)).status_code == 200
    with pytest.raises(HTTPException) as error:
        async with sessions.begin() as db:
            await records.update_record(2, 3, DynamicRecordUpdate(data={"order_ref": "WO-OTHER"}), db, user, defer_commit=True)
    assert error.value.status_code == 409 and "基数" in error.value.detail
    url = f"{ROOT}/ontology-objects/2/record-edit"
    params = {"key": DEFECTS[0]}
    editor = (await client.get(url, params=params)).json()["data"]
    edit = await client.put(url, params=params, json={
        "data": {"work_order_id": "WO-OTHER"}, "expected_values": {"work_order_id": ORDER}, "token": editor["token"],
    })
    assert edit.status_code == 409 and "基数" in edit.json()["detail"]
    assert (await instance(client, 2, DEFECTS[0]))["values"]["work_order_id"] == ORDER
