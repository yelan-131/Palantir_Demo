"""Legacy master-data graph timeline. Object and relation modelling lives in semantic_assets."""

import asyncio
import logging
from datetime import datetime

from fastapi import APIRouter, Depends

from app.api.deps import require_admin
from app.core.production_errors import graph_unavailable
from app.models.graph_models import CYPHER_TEMPLATES

router = APIRouter(dependencies=[Depends(require_admin)])
logger = logging.getLogger(__name__)


@router.get("/timeline/{entity_id}")
async def get_entity_timeline(
    entity_id: int,
    timestamp: str | None = None,
):
    """实体时间旅行 — 查看某时间点的实体状态."""
    from app.database import neo4j_driver

    ts = timestamp or datetime.now().isoformat(timespec="seconds")
    if not neo4j_driver:
        raise graph_unavailable("图谱服务未配置，无法查询实体时间线")

    async def _timeline():
        async with neo4j_driver.session() as neo4j_session:
            result = await neo4j_session.run(CYPHER_TEMPLATES["entity_timeline"].format(), entity_id=entity_id, timestamp=ts)
            return await result.data()

    try:
        records = await asyncio.wait_for(_timeline(), timeout=5)
    except Exception as exc:  # noqa: BLE001 — any driver failure means the graph cannot answer
        logger.warning("Neo4j timeline query failed (entity_id=%s): %s", entity_id, exc)
        raise graph_unavailable("图谱服务暂时不可用，无法查询实体时间线") from exc
    return {"entity_id": entity_id, "timestamp": ts, "versions": records}
