"""Record keys on workflow instances, including the rolling upgrade from revision 0057."""
from __future__ import annotations

import json
import logging

from sqlalchemy import and_, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.database_domains import fixed_table_sql
from app.models.relational import WorkflowDef, WorkflowDefVersion, WorkflowInstance

logger = logging.getLogger(__name__)


async def source_columns_available(db: AsyncSession) -> bool:
    """Check once per session. SQLite adds the columns at startup."""
    if db.get_bind().dialect.name == "sqlite":
        return True
    if "workflow_source_columns" not in db.info:
        db.info["workflow_source_columns"] = await db.scalar(text(
            "SELECT count(*) = 2 FROM pg_catalog.pg_attribute "
            "WHERE attrelid = to_regclass(:relation) AND NOT attisdropped "
            "AND attname IN ('form_id', 'record_id')"
        ), {"relation": fixed_table_sql("workflow_instances")})
    return db.info["workflow_source_columns"]


async def source_values(db: AsyncSession, form_id: int | None, record_id: int | None) -> dict:
    """Call only with a validated form and source. A bare resource ID isn't a record key."""
    if form_id is None or not await source_columns_available(db):
        return {}
    return {"form_id": form_id, "record_id": record_id}


def _object(raw) -> dict:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return {}
    return raw if isinstance(raw, dict) else {}


def _open_instances(tenant_id):
    # One join replaces the per-instance snapshot query. Version zero was
    # treated as unversioned by the original edit/delete guard.
    instance, definition, version = WorkflowInstance, WorkflowDef, WorkflowDefVersion
    return (
        select(instance.id, func.coalesce(version.config, definition.config), instance.workflow_state)
        .select_from(instance)
        .join(definition, and_(definition.id == instance.workflow_id,
                               definition.tenant_id == instance.tenant_id))
        .outerjoin(version, and_(version.workflow_id == instance.workflow_id,
                                 version.tenant_id == instance.tenant_id,
                                 version.version == instance.workflow_version,
                                 instance.workflow_version != 0))
        .where(instance.tenant_id == tenant_id, instance.status.in_(("pending", "in_progress")))
    )


def _matches_state(state, form_id, record_id) -> bool:
    variables = _object(state).get("variables")
    if not isinstance(variables, dict):
        return False
    # The original guard compares variables only. In particular, inferring
    # a record from resource_id on backfill cannot create a new edit lock.
    return (str(variables.get("form_id")) == str(form_id)
            and str(variables.get("record_id")) == str(record_id))


async def record_under_approval(db: AsyncSession, tenant_id: int, form_id: int, record_id: int) -> bool:
    """Use source keys to narrow candidates, never to replace the original business rule."""
    mode = settings.WORKFLOW_SOURCE_LOOKUP
    if mode != "legacy" and not await source_columns_available(db):
        mode = "legacy"

    instance = WorkflowInstance
    query = _open_instances(tenant_id)
    if mode == "compatible":
        direct = query.where(instance.form_id == form_id, instance.record_id == record_id)
        # Include partially populated historical rows. Both branches share
        # one statement snapshot and are disjoint, even during backfill.
        unresolved = query.where(instance.record_id.is_(None), instance.workflow_state.is_not(None))
        query = direct.union_all(unresolved)
    elif mode == "compare":
        # Compare on the same snapshot so concurrent approvals cannot cause
        # false differences. Use the old decision even if the columns disagree.
        query = query.add_columns(instance.form_id, instance.record_id)

    protected = False
    for row in await db.execute(query):
        instance_id, config, state = row[:3]
        matches = _matches_state(state, form_id, record_id)
        if not matches and (mode != "compare" or row[3:] != (form_id, record_id)):
            continue
        if _object(config).get("domainCode") != f"form-approval:{form_id}":
            continue
        if mode == "compare":
            source_form, source_record = row[3:]
            if source_record is not None and matches != (source_form == form_id and source_record == record_id):
                logger.warning(
                    "Workflow source mismatch tenant=%s instance=%s form=%s record=%s",
                    tenant_id, instance_id, form_id, record_id,
                )
        if matches:
            if mode != "compare":
                return True
            protected = True
    return protected
