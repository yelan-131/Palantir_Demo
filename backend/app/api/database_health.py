"""Platform-only database diagnostics and audited backup requests."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.api.deps import current_user_id, get_db, require_platform_admin
from app.config import settings
from app.core.production_errors import database_unavailable
from app.models.relational import AuditLog
from app.services import monitor_delivery, sql_diagnostics
from app.services.backup_control import Command, Pending, Plan, PlanChange, messages, state
from app.services.database_monitor import overview
from app.services.monitor_runner import monitor_dir, snapshot
from app.services.operations_channel import ChannelError, channel
from app.services.postgres_health import collect_postgres_health
from scripts.backup_rules import slot


router = APIRouter(dependencies=[Depends(require_platform_admin)])


@router.get("/health")
async def health(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await snapshot(database, collect_postgres_health)
    except Exception:
        raise database_unavailable("健康采样失败，请检查连接和统计权限") from None


@router.get("/diagnostics")
async def diagnostics(response: Response):
    response.headers["Cache-Control"] = "no-store"
    if database.DB_TYPE != "postgresql":
        return {"mode": "disabled"}
    try:
        async with asyncio.timeout(12), database.AsyncSessionLocal() as session:
            data = await sql_diagnostics.diagnose(session)
        return dict(mode="managed", measured_at=datetime.now(timezone.utc),
                    expected_standbys=settings.DATABASE_EXPECTED_STANDBYS,
                    replay_limit_mib=settings.DATABASE_REPLAY_LIMIT_MIB, **data)
    except Exception:
        raise database_unavailable("无法读取性能诊断，请检查连接与统计权限") from None


@router.get("/monitor")
async def monitor(response: Response, hours: int = 24):
    response.headers["Cache-Control"] = "no-store"
    if hours not in (1, 24, 168):
        raise HTTPException(422, "请选择一小时、一天或七天")
    if database.DB_TYPE != "postgresql" or not settings.DATABASE_MONITOR_DIR:
        return {"mode": "disabled"}
    now = datetime.now(timezone.utc)
    try:
        root = monitor_dir()
        data = await asyncio.to_thread(overview, root, hours, now)
        data["delivery"] = await asyncio.to_thread(monitor_delivery.status, root)
        stamp = data["last_sample_at"]
        fresh = stamp and -30 <= (now - datetime.fromisoformat(stamp)).total_seconds() <= 150
        return dict(mode="managed", online=bool(fresh), **data)
    except Exception:
        raise HTTPException(503, "暂时无法读取监测记录，请核对目录与采样进程") from None


def _exchange():
    path = settings.DATABASE_BACKUP_DIR
    if not path or database.DB_TYPE != "postgresql":
        return None
    if path in (settings.AUDIT_OPERATIONS_DIR, settings.DATABASE_DISK_DIR):
        raise ChannelError("wrong_exchange")
    return Path(path)


@router.get("/backups")
async def backups(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        root = _exchange()
        if not root:
            return state(mode="disabled")
        with channel(root, 1) as link:
            return state(*messages(link))
    except ChannelError as exc:
        if str(exc) == "busy":
            raise HTTPException(409, "备份进程正在更新状态，请稍后刷新") from None
        return state(mode="unavailable")


@router.post("/backups", status_code=202)
async def submit(body: Command, response: Response, user: dict = Depends(require_platform_admin),
                 db: AsyncSession = Depends(get_db)):
    return await _change(body, response, user, db)


@router.put("/backups/plan")
async def save_plan(body: PlanChange, response: Response, user: dict = Depends(require_platform_admin),
                    db: AsyncSession = Depends(get_db)):
    return await _change(body, response, user, db)


async def _change(body, response, user, db):
    response.headers["Cache-Control"] = "no-store"
    actor = current_user_id(user)
    if not actor:
        raise HTTPException(403, "缺少管理员身份")
    try:
        root = _exchange()
        if not root:
            raise HTTPException(409, "尚未接入 PostgreSQL 备份服务")
        with channel(root, 1) as link:
            report, pending = messages(link)
            if (not report or not report.online or pending or report.running or report.deferred_slot
                    or body.revision != report.revision):
                raise HTTPException(409, "进程离线、任务未完成或备份状态已变化，请刷新后核对")
            now = datetime.now(timezone.utc)
            if isinstance(body, PlanChange):
                if not report.automation or (body.replicate and not report.remote_enabled):
                    raise HTTPException(409, "请检查备份进程版本和异地仓库配置")
                before = report.plan.model_dump(mode="json")
                report.plan = Plan(**body.model_dump(exclude={"revision"}), updated_at=now)
                report.revision = uuid4().hex
                report.candidates = None
                _, report.next_at = slot(report.plan, now, report.last_slot)
                task, action = None, "backup_plan"
                details = report.plan.model_dump(mode="json")
            else:
                if not report.accepts(body):
                    raise HTTPException(409, "备份编号或异地仓库状态已变化，请刷新后核对")
                task = Pending(**body.model_dump(), id=uuid4().hex, requested_at=now)
                action, before = "backup_" + body.action, None
                details = {"request_id": task.id, "backup_id": task.backup_id or task.id}
            db.add(AuditLog(tenant_id=1, user_id=actor, resource_type="database_backup",
                            action=action, old_values=json.dumps(before) if before else None,
                            new_values=json.dumps(details)))
            try:
                await db.commit()
            except Exception:
                await db.rollback()
                raise database_unavailable("备份请求未能写入审计，任务未提交") from None
            if task is None:
                link.write("report.json", report.model_dump(mode="json"))
            else:
                link.write("request.json", task.model_dump(mode="json"))
            return state(report, task)
    except ChannelError as exc:
        if str(exc) == "busy":
            raise HTTPException(409, "进程正在更新，请稍后重试") from None
        raise HTTPException(503, "备份控制目录不可用，请检查配置与权限") from None
