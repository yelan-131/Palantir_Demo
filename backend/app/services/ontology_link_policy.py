"""Governance for confirmed links. A proposal alone can never satisfy a traversal."""

from collections import defaultdict
from datetime import date, datetime
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy import or_, select

from app.core.principal import current_tenant_id, current_user_id
from app.models.relational import OntologyCandidate, OntologyObject, OntologyObjectSource, OntologyRecordLink, OntologyRelation
from app.services import field_uniqueness
from app.services.ontology_interfaces import CatalogId, StrictBody, business_date
from app.services.ontology_service import log_ontology_action, record_link

Cardinality = Literal["many_to_many", "many_to_one", "one_to_many", "one_to_one"]


class LinkPolicy(StrictBody):
    cardinality: Cardinality


class LinkProof(StrictBody):
    valid_from: date | None = None
    valid_until: date | None = None
    evidence: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def validate_dates(self):
        if self.valid_from and self.valid_until and self.valid_until < self.valid_from:
            raise ValueError("生效日期不能晚于截止日期")
        return self


class LinkProposal(LinkProof):
    relation_id: CatalogId
    source_instance_id: str = Field(min_length=1, max_length=120)
    target_instance_id: str = Field(min_length=1, max_length=120)
    evidence: str = Field(min_length=1, max_length=500)


class LinkDecision(StrictBody):
    decision: Literal["approve", "reject"]
    note: str = Field(min_length=1, max_length=500)


def single_target(rel, outgoing):
    value = (rel.metadata_json or {}).get("cardinality")
    return value in {"one_to_one", "many_to_one" if outgoing else "one_to_many"}


def effective(proof, day):
    return (not proof.get("valid_from") or proof["valid_from"] <= day.isoformat()) and (
        not proof.get("valid_until") or day.isoformat() <= proof["valid_until"])


async def link_proofs(db, tenant_id, links):
    ids = list({link.id for link in links})
    if not ids:
        return {}
    proofs = {}
    for offset in range(0, len(ids), 900):
        rows = await db.scalars(select(OntologyCandidate).where(
            OntologyCandidate.tenant_id == tenant_id, OntologyCandidate.candidate_type == "record_link",
            OntologyCandidate.status == "approved", OntologyCandidate.merge_target_id.in_(ids[offset:offset + 900]),
        ))
        for row in rows:
            proofs[row.merge_target_id] = {
                "origin": "reviewed" if row.source_type == "proposal" else "manual",
                "valid_from": row.payload.get("valid_from"), "valid_until": row.payload.get("valid_until"),
                "evidence_note": row.payload.get("evidence"), "review_note": row.review_note,
            }
    return proofs


def public_proof(proof, admin):
    return {key: value for key, value in proof.items()
            if value and (admin or key not in {"evidence_note", "review_note"})}


async def check_cardinality(db, user, relation):
    """Validate overlaps, including future intervals and rule/manual duplicates, under the tenant lock."""
    from app.services import ontology_record_service as runtime

    if not any(single_target(relation, outgoing) for outgoing in (True, False)):
        return
    tenant = relation.tenant_id
    # Integrity checks use stored keys, never the caller's visibility into other rows.
    # A conflict is reported without identifying an inaccessible endpoint.
    sides, rule = [], record_link(relation)
    for code, slot in ((relation.source_object_code, "source_field"), (relation.target_object_code, "target_field")):
        obj = await runtime._published_type(db, tenant, code=code)
        views = await runtime._active_views(db, user, obj, require_view=False)
        rows = {}
        for view in views:
            field = view.properties.get(rule[slot]) if rule else None
            if rule and not field:
                raise HTTPException(409, "请先恢复关系所需的属性映射")
            async for raw in runtime.records.iter_raw(db, view.form, fields=view.fields):
                if raw.get("status") in {"draft", "archived"} or runtime._key(raw["data"].get(view.key_field)) is None:
                    continue
                endpoint = view.form.id, raw["id"], runtime._record_creation_identity(raw)
                rows[endpoint] = runtime._key(raw["data"].get(field)) if field else None
        sides.append(rows)
    sources, targets = sides
    neighbors = defaultdict(list)

    def add(source, target, proof):
        start = proof.get("valid_from") or "0001-01-01"
        end = proof.get("valid_until") or "9999-12-31"
        for outgoing, own, other in ((True, source, target), (False, target, source)):
            if not single_target(relation, outgoing):
                continue
            group = neighbors[outgoing, own]
            if any(other != existing and start <= until and since <= end for existing, since, until in group):
                raise HTTPException(409, "同一有效期内存在多个关联对象，与关系基数冲突")
            group.append((other, start, end))

    if rule:
        # Derived edges describe current data. They have no historical version to
        # enforce against a manual interval that ended before today's write.
        current_rule = {"valid_from": business_date().isoformat()}
        by_key = defaultdict(list)
        for endpoint, key in targets.items():
            if key is not None:
                by_key[key].append(endpoint)
        for endpoint, value in sources.items():
            for target in by_key.get(value, ()):
                add(endpoint, target, current_rule)
    links = (await db.scalars(select(OntologyRecordLink).filter_by(tenant_id=tenant, relation_id=relation.id))).all()
    proofs = await link_proofs(db, tenant, links)
    for link in links:
        source = runtime._link_endpoint(link, source=True)
        target = runtime._link_endpoint(link, source=False)
        if source in sources and target in targets:
            add(source, target, proofs.get(link.id, {}))


async def check_relations_for(db, user, codes):
    if not codes:
        return
    relations = await db.scalars(select(OntologyRelation).where(
        OntologyRelation.tenant_id == current_tenant_id(user), OntologyRelation.status == "published",
        or_(OntologyRelation.source_object_code.in_(codes), OntologyRelation.target_object_code.in_(codes)),
        OntologyRelation.metadata_json["cardinality"].as_string().in_(("one_to_one", "one_to_many", "many_to_one")),
    ))
    for relation in relations:
        await check_cardinality(db, user, relation)


async def check_record_write(db, user, form, record, *, previous=None):
    """Run after writes and before commit, including ordinary form and workflow writers."""
    if record.get("status") in {"draft", "archived"}:
        return
    from app.services import ontology_record_service as runtime

    source = OntologyObjectSource
    obj = OntologyObject
    owners = (await db.execute(select(obj.id, obj.code, obj.metadata_json, source.id, source.key_field)
        .join(source, source.object_id == obj.id).where(
            obj.status == "published", obj.tenant_id == form.tenant_id, source.tenant_id == form.tenant_id,
            source.form_id == form.id,
        ))).all()
    codes = set()
    for object_id, code, metadata, source_id, key_field in owners:
        extra = (metadata or {}).get("supplement_sources", {})
        key = runtime._key(record["data"].get(key_field))
        old_key = runtime._key(previous["data"].get(key_field)) if previous else None
        if extra and old_key is not None and key != old_key:
            raise HTTPException(409, "对象按主键补充属性，请先解除该绑定再修改主键")
        if extra.get(str(source_id)) == form.id:
            continue
        codes.add(code)
        if key is None or (previous and key == old_key and previous.get("status") not in {"draft", "archived"}):
            continue
        peers = await db.execute(select(source.id, source.form_id, source.key_field).where(
            source.tenant_id == form.tenant_id, source.object_id == object_id, source.id != source_id,
        ))
        for peer_id, form_id, other_key in peers:
            if extra.get(str(peer_id)) == form_id:
                continue
            peer = await runtime.records.resolve_form(db, user, form_id=form_id)
            async for item in runtime.records.iter_raw(db, peer, equals=(other_key, key)):
                if item.get("status") not in {"draft", "archived"} and runtime._key(item["data"].get(other_key)) == key:
                    raise HTTPException(409, "该业务主键已用于同一对象的其他记录来源")
    await check_relations_for(db, user, codes)


async def set_link_policy(db, user, relation_id, body):
    from app.services.ontology_record_service import _link_relation

    tenant = current_tenant_id(user)
    await field_uniqueness.lock(db, tenant)
    relation = await _link_relation(db, tenant, relation_id)
    relation.metadata_json = {**(relation.metadata_json or {}), **body.model_dump()}
    await check_cardinality(db, user, relation)
    await log_ontology_action(db, tenant_id=tenant, actor_id=current_user_id(user), action="set_cardinality",
                              resource_type="ontology_relation", resource_id=relation.id, detail=body.model_dump())
    return relation


async def resolve_pair(db, user, body):
    from app.services import ontology_record_service as runtime

    tenant = current_tenant_id(user)
    relation = await runtime._link_relation(db, tenant, body.relation_id)
    pair = []
    identity = {"tenant_id": tenant, "relation_id": relation.id}
    for side, code, ref in (("source", relation.source_object_code, body.source_instance_id),
                            ("target", relation.target_object_code, body.target_instance_id)):
        obj = await runtime._published_type(db, tenant, code=code)
        views = await runtime._active_views(db, user, obj)
        view, item, _, raw = await runtime.resolve_identity(db, user, views, ref)
        pair.append(item["key"])
        identity.update(runtime.link_identity(side, view, raw))
    if await db.scalar(select(OntologyRecordLink.id).filter_by(**identity)):
        raise HTTPException(409, "这对对象已有人工关联，请管理员核对原关联和有效期")
    return pair


def new_proof(tenant_id, user_id, payload, *, link_id=None):
    return OntologyCandidate(
        tenant_id=tenant_id, candidate_key=f"record_link:{uuid4().hex}", candidate_type="record_link",
        title="对象实例关联", source_type="proposal" if link_id is None else "manual",
        source_ref=str(payload["relation_id"]), payload={**payload, "proposed_by": user_id},
        status="pending_review" if link_id is None else "approved", merge_target_id=link_id,
        reviewed_by=user_id if link_id is not None else None, reviewed_at=datetime.now() if link_id is not None else None,
    )


async def propose(db, user, body):
    tenant, actor = current_tenant_id(user), current_user_id(user)
    await field_uniqueness.lock(db, tenant)
    pair = await resolve_pair(db, user, body)
    if body.valid_until and body.valid_until < business_date():
        raise HTTPException(422, "不能提交已经失效的关联")
    pending = await _pending(db, tenant, body.relation_id)
    if any(row.payload["source_instance_id"] == body.source_instance_id and
           row.payload["target_instance_id"] == body.target_instance_id for row in pending):
        raise HTTPException(409, "这对对象已有待审核的关联")
    proposal = new_proof(tenant, actor, {**body.model_dump(mode="json"), "keys": pair})
    db.add(proposal)
    await db.flush()
    await _audit(db, tenant, actor, "propose_link", proposal)
    return {"id": proposal.id, "status": proposal.status}


async def _pending(db, tenant, relation_id):
    query = select(OntologyCandidate).filter_by(
        tenant_id=tenant, candidate_type="record_link", status="pending_review",
    )
    if relation_id is not None:
        query = query.filter_by(source_ref=str(relation_id))
    return (await db.scalars(query.order_by(OntologyCandidate.id))).all()


async def _audit(db, tenant, actor, action, row):
    await log_ontology_action(db, tenant_id=tenant, actor_id=actor, action=action, resource_type="ontology_link_review",
                              resource_id=row.id, detail={"relation_id": row.payload["relation_id"], "status": row.status})


async def link_queue(db, user, relation_id):
    items = []
    for row in await _pending(db, current_tenant_id(user), relation_id):
        proposal = LinkProposal.model_validate({k: v for k, v in row.payload.items() if k in LinkProposal.model_fields})
        try:
            pair = await resolve_pair(db, user, proposal)
        except HTTPException as exc:
            if exc.status_code not in {403, 404, 409, 422}:
                raise
            items.append({"id": row.id, "relation_id": proposal.relation_id, "stale": True})
            continue
        expired = bool(proposal.valid_until and proposal.valid_until < business_date())
        items.append({"id": row.id, "stale": expired or pair != row.payload["keys"], **proposal.model_dump(),
                      "source_key": pair[0], "target_key": pair[1]})
    return items


async def manual_links(db, user, relation_id, page, page_size):
    """Keep dated links manageable even when they no longer appear in the current graph."""
    from app.services import ontology_record_service as runtime

    tenant = current_tenant_id(user)
    relation = await runtime._link_relation(db, tenant, relation_id)
    links = (await db.scalars(select(OntologyRecordLink).filter_by(
        tenant_id=tenant, relation_id=relation_id,
    ).order_by(OntologyRecordLink.id.desc()).limit(page_size + 1).offset((page - 1) * page_size))).all()
    if not links:
        return {"items": [], "more": False}
    by_form = []
    for code in (relation.source_object_code, relation.target_object_code):
        obj = await runtime._published_type(db, tenant, code=code)
        by_form.append({view.form.id: view for view in await runtime._active_views(db, user, obj)})
    proofs = await link_proofs(db, tenant, links)
    items, cache = [], {}
    for link in links[:page_size]:
        ends = [await runtime._read_link_endpoint(
            db, user, views, runtime._link_endpoint(link, source=i == 0), cache,
        ) for i, views in enumerate(by_form)]
        if all(ends):
            proof = proofs.get(link.id, {})
            items.append({"id": link.id, "source_key": ends[0]["key"], "target_key": ends[1]["key"],
                          "active": effective(proof, business_date()), "origin": "manual", **public_proof(proof, True)})
    return {"items": items, "more": len(links) > page_size}


async def review(db, user, proposal_id, decision):
    from app.services.ontology_record_service import add_explicit_link

    tenant, actor = current_tenant_id(user), current_user_id(user)
    await field_uniqueness.lock(db, tenant)
    row = await db.scalar(select(OntologyCandidate).filter_by(
        id=proposal_id, tenant_id=tenant, candidate_type="record_link",
    ).with_for_update())
    if not row:
        raise HTTPException(404, "未找到关联申请")
    if row.status != "pending_review":
        raise HTTPException(409, "该关联申请已处理")
    if decision.decision == "approve":
        proposal = LinkProposal.model_validate({k: v for k, v in row.payload.items() if k in LinkProposal.model_fields})
        pair = await resolve_pair(db, user, proposal)
        if pair != row.payload["keys"] or (proposal.valid_until and proposal.valid_until < business_date()):
            raise HTTPException(409, "对象标识或有效期已变化，请驳回后重新申请")
        await add_explicit_link(db, user, proposal.relation_id, *pair, proposal=row)
    else:
        row.status = "rejected"
    row.reviewed_by, row.reviewed_at, row.review_note = actor, datetime.now(), decision.note
    await _audit(db, tenant, actor, "review_link", row)
    return {"id": row.id, "status": row.status, "link_id": row.merge_target_id}
