"""Administrative operations for the authenticated tenant only."""
from dataclasses import asdict
from datetime import date, datetime, timezone
import json
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.api.database_health import router as health_router
from app.api.deps import current_tenant_id, current_user_id, get_db, require_admin
from app.config import settings
from app.core.production_errors import database_unavailable
from app.models.relational import AuditLog
from app.services.database_inventory import collect_inventory
from app.services.database_operations import Month, RequestId, Revision, control, read_control
from app.services.operations_channel import ChannelError, channel
from scripts.retention_policy import Policy


router = APIRouter(prefix="/database-operations")
router.include_router(health_router)


class RevisionGuard(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Revision


class PolicyChange(RevisionGuard):
    hot_months: StrictInt
    review_after_months: StrictInt
    batch_months: StrictInt
    enabled: StrictBool
    hold_months: list[Month] = Field(max_length=1200)


class CancelRequest(RevisionGuard):
    request_id: RequestId


@router.get("")
async def overview(response: Response, user: dict = Depends(require_admin)):
    tenant = current_tenant_id(user)
    state = control(tenant)
    try:
        zone = settings.AUDIT_OPERATIONS_TIMEZONE
        today = datetime.now(ZoneInfo(zone)).date() if zone else date.today()
        async with database._engine.connect() as conn:
            inventory = await collect_inventory(conn, tenant, Policy(**state["policy"]), today)
    except Exception:
        raise database_unavailable("无法读取当前租户的审计与历史容量，请检查数据库版本和访问权限") from None
    response.headers["Cache-Control"] = "no-store"
    return dict(tenant_id=tenant, as_of=today.isoformat(), measured_at=datetime.now(timezone.utc),
                inventory=inventory, control=state)


@router.get("/status")
async def status(response: Response, user: dict = Depends(require_admin)):
    response.headers["Cache-Control"] = "no-store"
    return control(current_tenant_id(user))


async def _change(body, user, db):
    tenant, actor = current_tenant_id(user), current_user_id(user)
    if not actor:
        raise HTTPException(403, "缺少管理员身份")
    if not settings.AUDIT_OPERATIONS_DIR:
        raise HTTPException(409, "尚未接入归档管理目录")
    try:
        with channel(Path(settings.AUDIT_OPERATIONS_DIR), tenant) as link:
            state = read_control(link, tenant)
            if state["revision"] != body.revision:
                raise HTTPException(409, "策略已发生变化，请刷新后重试")
            worker = state["worker"] or {}
            pending = state["pending"]
            if worker.get("status") == "running":
                raise HTTPException(409, "归档正在运行，请等待本轮完成")
            old = None
            if isinstance(body, CancelRequest):
                if not pending or pending["id"] != body.request_id:
                    raise HTTPException(409, "任务已被处理，请刷新状态")
                action, name, payload = "cancel_archive", "request.json", None
                details = {"request_id": pending["id"]}
            elif pending:
                raise HTTPException(409, "已有任务等待处理，请等待完成或取消待处理请求")
            elif isinstance(body, PolicyChange):
                try:
                    policy = Policy(1, tenant, **body.model_dump(exclude={"revision"}))
                except ValueError:
                    raise HTTPException(422, "请检查热数据月数、复核期限、每批月数及冻结月份") from None
                action, name, payload = "request_policy_change", "policy.json", asdict(policy)
                old, details = state["policy"], payload
            else:
                if not state["online"] or not state["policy"]["enabled"]:
                    raise HTTPException(409, "自动归档未开启或维护进程离线")
                action, name = "request_archive", "request.json"
                payload = dict(id=uuid4().hex, revision=body.revision,
                               requested_at=datetime.now(timezone.utc).isoformat())
                details = {"request_id": payload["id"]}
            # Persist intent before filesystem publication. This event never claims a job succeeded.
            db.add(AuditLog(tenant_id=tenant, user_id=actor, action=action, resource_type="audit_retention",
                            old_values=json.dumps(old) if old else None, new_values=json.dumps(details)))
            try:
                await db.commit()
            except Exception:
                await db.rollback()
                raise database_unavailable("未能记录运维请求，操作未提交") from None
            if payload is None:
                link.remove(name)
            else:
                link.write(name, payload)
            return read_control(link, tenant)
    except ChannelError as exc:
        if str(exc) == "busy":
            raise HTTPException(409, "运维状态正在更新，请稍后重试") from None
        raise HTTPException(503, "归档管理目录不可用，请检查接入配置和文件权限") from None


@router.put("/policy")
async def save_policy(body: PolicyChange, user: dict = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    return await _change(body, user, db)


@router.post("/requests", status_code=202)
async def request_run(body: RevisionGuard, user: dict = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    return await _change(body, user, db)


@router.post("/requests/cancel")
async def cancel_run(body: CancelRequest, user: dict = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    return await _change(body, user, db)
