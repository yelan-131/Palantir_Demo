"""Runtime configuration and decisions on published ontology instances."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_tenant_id, current_user_id, get_current_user, get_db, require_admin
from app.core.production_errors import diagnose_operation
from app.models.relational import Role
from app.services import field_uniqueness, ontology_link_policy as links
from app.services.ontology_analysis import calculate
from app.services import ontology_actions as actions
from app.services.ontology_interfaces import MAX_CATALOG_ID, InterfaceBody, contract_catalog, validate_interface
from app.services.ontology_match import MatchEvidenceRequest, match_evidence
from app.services.ontology_record_service import _published_type
from app.services.ontology_service import log_ontology_action, object_payload, record_bindings, relation_payload
from app.services.ontology_sets import AnalysisRequest

router = APIRouter()
Database = Annotated[AsyncSession, Depends(get_db)]
Reader = Annotated[dict, Depends(get_current_user)]
Admin = Annotated[dict, Depends(require_admin)]
ResourceId = Annotated[int, Path(gt=0, le=MAX_CATALOG_ID)]


@router.get("/ontology-interfaces")
async def list_interfaces(db: Database, user: Admin):
    roles = await db.scalars(select(Role).where(Role.tenant_id == current_tenant_id(user)).order_by(Role.id))
    return {"data": {"interfaces": contract_catalog(), "roles": [{"id": r.id, "label": r.label} for r in roles]}}


@router.put("/ontology-objects/{object_id}/interface")
@diagnose_operation("ONTOLOGY_OBJECT_WRITE_FAILED")
async def configure_interface(object_id: ResourceId, body: InterfaceBody, db: Database, user: Admin):
    tenant, actor = current_tenant_id(user), current_user_id(user)
    await field_uniqueness.lock(db, tenant)
    obj = await _published_type(db, tenant, object_id=object_id)
    await validate_interface(db, obj, body, record_bindings(obj))
    obj.metadata_json = {**(obj.metadata_json or {}), "business_interface": body.model_dump()}
    obj.updated_by = actor
    await log_ontology_action(db, tenant_id=tenant, actor_id=actor, action="set_interface",
                              resource_type="ontology_object", resource_id=obj.id,
                              detail={"role": body.role, "sets": len(body.sets), "action_enabled": body.action.enabled})
    payload = object_payload(obj, include_runtime_config=True)
    await db.commit()
    return {"data": payload}


@router.put("/ontology-relations/{relation_id}/policy")
@diagnose_operation("ONTOLOGY_OBJECT_WRITE_FAILED")
async def configure_policy(relation_id: ResourceId, body: links.LinkPolicy, db: Database, user: Admin):
    rel = await links.set_link_policy(db, user, relation_id, body)
    payload = relation_payload(rel, include_runtime_config=True)
    await db.commit()
    return {"data": payload}


@router.post("/ontology-links/proposals")
@diagnose_operation("ONTOLOGY_OBJECT_WRITE_FAILED")
async def propose_link(body: links.LinkProposal, db: Database, user: Reader):
    data = await links.propose(db, user, body)
    await db.commit()
    return {"data": data}


@router.get("/ontology-links/proposals")
async def pending_links(db: Database, user: Admin, relation_id: int | None = Query(None, gt=0, le=MAX_CATALOG_ID)):
    return {"data": await links.link_queue(db, user, relation_id)}


@router.get("/ontology-relations/{relation_id}/manual-links")
async def manual_links(relation_id: ResourceId, db: Database, user: Admin, page: int = Query(1, ge=1, le=100000),
                       page_size: int = Query(20, ge=1, le=100)):
    return {"data": await links.manual_links(db, user, relation_id, page, page_size)}


@router.post("/ontology-links/proposals/{proposal_id}/review")
@diagnose_operation("ONTOLOGY_OBJECT_WRITE_FAILED")
async def review_link(proposal_id: ResourceId, body: links.LinkDecision, db: Database, user: Admin):
    data = await links.review(db, user, proposal_id, body)
    await db.commit()
    return {"data": data}


@router.post("/ontology-analysis")
async def analyze_instances(body: AnalysisRequest, db: Database, user: Reader):
    graph, result = await calculate(db, user, body)
    result["actions"] = await actions.offers(graph, result)
    return {"data": result}


@router.post("/ontology-analysis/match-evidence")
async def graph_match_evidence(body: MatchEvidenceRequest, db: Database, user: Reader):
    return {"data": await match_evidence(db, user, body)}


@router.post("/ontology-actions")
@diagnose_operation("ONTOLOGY_OBJECT_WRITE_FAILED")
async def submit_action(body: actions.SubmitAction, db: Database, user: Reader):
    data = await actions.submit(db, user, body)
    await db.commit()
    return {"data": data}


@router.post("/ontology-actions/{workflow_id}/complete")
@diagnose_operation("ONTOLOGY_OBJECT_WRITE_FAILED")
async def complete_action(workflow_id: ResourceId, body: actions.CompleteAction, db: Database, user: Reader):
    data = await actions.complete(db, user, workflow_id, body)
    await db.commit()
    return {"data": data}
