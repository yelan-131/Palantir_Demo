"""Admin API — User/Role/Permission CRUD."""

import json
from datetime import datetime
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.api.database_operations import router as operations_router
from app.api.deps import current_tenant_id, current_user_id, get_db, require_admin, require_platform_admin
from app.config import settings
from app.core.audit import write_audit_log
from app.core.production_errors import database_unavailable
from app.core.permissions import evaluate_form_permission, has_permission
from app.core.security import hash_password
from app.models.relational import AuditLog, OrgUnit, Tenant
from app.services.audit_classification import category_expression, risk_expression
from app.services.audit_query import AuditCursor, audit_timestamp, exact_summary, fetch_page
from app.services.iam import ROLE_TEMPLATES, get_oidc_config, load_iam_settings, revoke_session, save_iam_settings, validate_password_policy
from app.services.roles import stage_role
from app.services.tenant_onboarding import assert_tenant_quota

router = APIRouter(dependencies=[Depends(require_admin)])
router.include_router(operations_router)


# ── Schemas ───────────────────────────────────────────────

PhoneNumber = Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]


class UserCreate(BaseModel):
    username: str
    display_name: Optional[str] = None
    email: Optional[str] = None
    phone: PhoneNumber | None = None
    avatar_url: Optional[str] = None
    password: str
    is_admin: bool = False
    role_ids: list[int] = []
    org_unit_ids: list[int] = []
    primary_org_unit_id: Optional[int] = None
    position_title: Optional[str] = None


class UserUpdate(BaseModel):
    display_name: Optional[str] = None
    email: Optional[str] = None
    phone: PhoneNumber | None = None
    avatar_url: Optional[str] = None
    is_active: Optional[bool] = None
    is_admin: Optional[bool] = None
    role_ids: Optional[list[int]] = None
    org_unit_ids: Optional[list[int]] = None
    primary_org_unit_id: Optional[int] = None
    position_title: Optional[str] = None


class RoleCreate(BaseModel):
    name: str
    label: str
    description: Optional[str] = None


class RoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    description: Optional[str] = None


class PermissionSet(BaseModel):
    role_id: int
    permissions: list[dict]


class UserSecurityAction(BaseModel):
    password: Optional[str] = None
    locked: Optional[bool] = None
    force_password_change: Optional[bool] = None
    is_active: Optional[bool] = None
    sso_provider: Optional[str] = None
    sso_subject: Optional[str] = None


class PermissionSimulateRequest(BaseModel):
    user_id: int
    resource_type: str
    resource_key: str
    action: str
    form_id: Optional[int] = None
    field_name: Optional[str] = None
    record: dict = {}


class IamSettingsUpdate(BaseModel):
    security: dict = {}
    oidc: dict = {}


class ReferenceDataSettings(BaseModel):
    dictionaries: list[dict] = []
    masterData: list[dict] = []


class OrgUnitCreate(BaseModel):
    code: str
    name: str
    parent_id: Optional[int] = None
    org_type: str = "department"
    sort_order: int = 0
    status: str = "active"
    description: Optional[str] = None


class OrgUnitUpdate(BaseModel):
    code: Optional[str] = None
    name: Optional[str] = None
    parent_id: Optional[int] = None
    org_type: Optional[str] = None
    sort_order: Optional[int] = None
    status: Optional[str] = None
    description: Optional[str] = None


class OrgUnitMove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_id: int = Field(gt=0)
    placement: Literal["before", "inside", "after"]


# ── Mock data ─────────────────────────────────────────────

_MOCK_USERS_ADMIN = [
    {"id": 1, "username": "admin", "display_name": "系统管理员", "email": "admin@manufoundry.local",
     "is_active": True, "is_admin": True, "roles": [{"id": 1, "name": "admin", "label": "管理员"}]},
    {"id": 2, "username": "zhangsan", "display_name": "张三", "email": "zhangsan@manufoundry.local",
     "is_active": True, "is_admin": False, "roles": [{"id": 2, "name": "production_manager", "label": "生产主管"}]},
    {"id": 3, "username": "lisi", "display_name": "李四", "email": "lisi@manufoundry.local",
     "is_active": True, "is_admin": False, "roles": [{"id": 3, "name": "quality_inspector", "label": "质检员"}]},
]

_MOCK_ROLES = [
    {"id": 1, "name": "admin", "label": "管理员", "description": "系统管理员，拥有全部权限",
     "permissions": [
         {"resource_type": "all", "resource_key": "*", "action": "*"},
     ]},
    {"id": 2, "name": "production_manager", "label": "生产主管", "description": "管理生产相关模块",
     "permissions": [
         {"resource_type": "menu", "resource_key": "/", "action": "view"},
         {"resource_type": "menu", "resource_key": "/maintenance", "action": "view"},
         {"resource_type": "action", "resource_key": "work_order", "action": "create"},
     ]},
    {"id": 3, "name": "quality_inspector", "label": "质检员", "description": "质量管理相关权限",
     "permissions": [
         {"resource_type": "menu", "resource_key": "/quality", "action": "view"},
         {"resource_type": "action", "resource_key": "inspection", "action": "create"},
     ]},
]

_EXTRA_MOCK_ROLES = [
    {"id": 4, "name": "quality_engineer", "label": "\u8d28\u91cf\u5de5\u7a0b\u5e08", "description": "\u8d28\u91cf\u603b\u89c8\u3001\u68c0\u9a8c\u6279\u6b21\u3001\u7f3a\u9677\u5206\u6790\u548c CAPA \u8ddf\u8e2a\u3002", "permissions": [
        {"resource_type": "menu", "resource_key": "quality-analytics", "action": "view"},
        {"resource_type": "form", "resource_key": "quality-event", "action": "edit"},
    ]},
    {"id": 5, "name": "maintenance_manager", "label": "\u8bbe\u5907\u7ef4\u62a4\u7ecf\u7406", "description": "\u8bbe\u5907\u5065\u5eb7\u3001\u6545\u969c\u9884\u6d4b\u3001\u7ef4\u4fee\u5de5\u5355\u548c\u7ef4\u62a4\u62a5\u8868\u3002", "permissions": [
        {"resource_type": "menu", "resource_key": "predictive-maintenance", "action": "view"},
        {"resource_type": "form", "resource_key": "maintenance-order", "action": "approve"},
    ]},
    {"id": 6, "name": "maintenance_engineer", "label": "\u7ef4\u4fee\u5de5\u7a0b\u5e08", "description": "\u7ef4\u4fee\u5de5\u5355\u6267\u884c\u3001\u8bbe\u5907\u70b9\u68c0\u548c\u544a\u8b66\u786e\u8ba4\u3002", "permissions": [
        {"resource_type": "form", "resource_key": "maintenance-order", "action": "edit"},
    ]},
    {"id": 7, "name": "process_engineer", "label": "\u5de5\u827a\u5de5\u7a0b\u5e08", "description": "\u8fc7\u7a0b\u80fd\u529b\u3001\u5de5\u827a\u53c2\u6570\u548c\u5f02\u5e38\u5206\u6790\u3002", "permissions": [
        {"resource_type": "report", "resource_key": "process-capability-dashboard", "action": "view"},
    ]},
    {"id": 8, "name": "supply_chain_manager", "label": "\u4f9b\u5e94\u94fe\u7ecf\u7406", "description": "\u4f9b\u5e94\u94fe\u98ce\u9669\u3001\u7269\u6599\u5f71\u54cd\u548c\u98ce\u9669\u590d\u6838\u3002", "permissions": [
        {"resource_type": "menu", "resource_key": "supply-chain-risk", "action": "view"},
        {"resource_type": "form", "resource_key": "risk-review", "action": "approve"},
    ]},
    {"id": 9, "name": "warehouse_operator", "label": "\u4ed3\u50a8\u64cd\u4f5c\u5458", "description": "\u7269\u6599\u51fa\u5165\u5e93\u3001\u5e93\u5b58\u6838\u5bf9\u548c\u5f71\u54cd\u8303\u56f4\u786e\u8ba4\u3002", "permissions": [
        {"resource_type": "form", "resource_key": "material-impact", "action": "edit"},
    ]},
    {"id": 10, "name": "data_steward", "label": "\u6570\u636e\u4e13\u5458", "description": "\u4e3b\u6570\u636e\u7ef4\u62a4\u3001\u6570\u636e\u8d28\u91cf\u68c0\u67e5\u548c\u6570\u636e\u53d8\u66f4\u5ba1\u6279\u3002", "permissions": [
        {"resource_type": "data", "resource_key": "master-data", "action": "edit"},
    ]},
    {"id": 11, "name": "approval_lead", "label": "\u5ba1\u6279\u8d1f\u8d23\u4eba", "description": "\u8de8\u6a21\u5757\u5ba1\u6279\u3001\u98ce\u9669\u653e\u884c\u548c\u4e1a\u52a1\u6d41\u7a0b\u7ec8\u5ba1\u3002", "permissions": [
        {"resource_type": "workflow", "resource_key": "*", "action": "approve"},
    ]},
    {"id": 12, "name": "viewer", "label": "\u53ea\u8bfb\u89c2\u5bdf\u5458", "description": "\u53ea\u8bfb\u67e5\u770b\u5de5\u4f5c\u53f0\u3001\u770b\u677f\u548c\u57fa\u7840\u62a5\u8868\u3002", "permissions": [
        {"resource_type": "menu", "resource_key": "*", "action": "view"},
        {"resource_type": "report", "resource_key": "*", "action": "view"},
    ]},
]

_EXTRA_MOCK_USERS_ADMIN = [
    {"id": 4, "username": "pm_li", "display_name": "\u674e\u660e \u00b7 \u751f\u4ea7\u7ecf\u7406", "email": "pm.li@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 2, "name": "production_manager", "label": "\u751f\u4ea7\u7ecf\u7406"}, {"id": 11, "name": "approval_lead", "label": "\u5ba1\u6279\u8d1f\u8d23\u4eba"}]},
    {"id": 5, "username": "qe_wang", "display_name": "\u738b\u654f \u00b7 \u8d28\u91cf\u5de5\u7a0b\u5e08", "email": "qe.wang@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 4, "name": "quality_engineer", "label": "\u8d28\u91cf\u5de5\u7a0b\u5e08"}]},
    {"id": 6, "username": "mm_zhou", "display_name": "\u5468\u5f3a \u00b7 \u8bbe\u5907\u7ef4\u62a4\u7ecf\u7406", "email": "mm.zhou@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 5, "name": "maintenance_manager", "label": "\u8bbe\u5907\u7ef4\u62a4\u7ecf\u7406"}]},
    {"id": 7, "username": "me_sun", "display_name": "\u5b59\u6d69 \u00b7 \u7ef4\u4fee\u5de5\u7a0b\u5e08", "email": "me.sun@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 6, "name": "maintenance_engineer", "label": "\u7ef4\u4fee\u5de5\u7a0b\u5e08"}]},
    {"id": 8, "username": "pe_huang", "display_name": "\u9ec4\u5a77 \u00b7 \u5de5\u827a\u5de5\u7a0b\u5e08", "email": "pe.huang@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 7, "name": "process_engineer", "label": "\u5de5\u827a\u5de5\u7a0b\u5e08"}]},
    {"id": 9, "username": "scm_liu", "display_name": "\u5218\u6d0b \u00b7 \u4f9b\u5e94\u94fe\u7ecf\u7406", "email": "scm.liu@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 8, "name": "supply_chain_manager", "label": "\u4f9b\u5e94\u94fe\u7ecf\u7406"}]},
    {"id": 10, "username": "wh_feng", "display_name": "\u51af\u5b87 \u00b7 \u4ed3\u50a8\u64cd\u4f5c\u5458", "email": "wh.feng@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 9, "name": "warehouse_operator", "label": "\u4ed3\u50a8\u64cd\u4f5c\u5458"}]},
    {"id": 11, "username": "ds_he", "display_name": "\u4f55\u9759 \u00b7 \u6570\u636e\u4e13\u5458", "email": "ds.he@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 10, "name": "data_steward", "label": "\u6570\u636e\u4e13\u5458"}]},
    {"id": 12, "username": "auditor_gu", "display_name": "\u987e\u5b89 \u00b7 \u5ba1\u8ba1\u89c2\u5bdf\u5458", "email": "auditor.gu@manufoundry.local", "is_active": True, "is_admin": False, "roles": [{"id": 12, "name": "viewer", "label": "\u53ea\u8bfb\u89c2\u5bdf\u5458"}]},
]

_MOCK_ROLES = _MOCK_ROLES + _EXTRA_MOCK_ROLES
_MOCK_USERS_ADMIN = _MOCK_USERS_ADMIN + _EXTRA_MOCK_USERS_ADMIN


def _hash_password(password: str) -> str:
    """Delegate to core.security so admin & auth share the same algorithm."""
    from app.core.security import hash_password
    return hash_password(password)


# DB session helper — unified via core.db.safe_db_call
from app.core.db import safe_db_call as _try_db  # noqa: E402


def _admin_db_fallback(default):
    """Legacy fallback hook retained only as a single explicit failure point."""
    raise database_unavailable("Admin database is unavailable")


REFERENCE_DATA_SETTINGS_KEY = "reference_data_admin"


@router.get("/reference-data")
async def get_reference_data(user_ctx: dict = Depends(require_admin)):
    """Return tenant reference data stored in the database."""

    async def _query(db):
        from app.models.relational import SystemSetting

        tenant_id = current_tenant_id(user_ctx)
        key = f"{REFERENCE_DATA_SETTINGS_KEY}:{tenant_id}"
        row = await db.scalar(select(SystemSetting).where(SystemSetting.key == key))
        value = row.value if row and isinstance(row.value, dict) else {}
        return {
            "data": {
                "dictionaries": value.get("dictionaries") if isinstance(value.get("dictionaries"), list) else [],
                "masterData": value.get("masterData") if isinstance(value.get("masterData"), list) else [],
            },
            "source": "database",
        }

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({
        "data": {"dictionaries": [], "masterData": []},
        "source": "unavailable",
    })


@router.put("/reference-data")
async def save_reference_data(body: ReferenceDataSettings, user_ctx: dict = Depends(require_admin)):
    """Persist tenant reference data in the database."""

    async def _query(db):
        from app.models.relational import SystemSetting

        tenant_id = current_tenant_id(user_ctx)
        key = f"{REFERENCE_DATA_SETTINGS_KEY}:{tenant_id}"
        payload = {"dictionaries": body.dictionaries, "masterData": body.masterData}
        row = await db.scalar(select(SystemSetting).where(SystemSetting.key == key))
        if row is None:
            row = SystemSetting(
                key=key,
                value=payload,
                description="Tenant reference dictionaries and master-data configuration",
                updated_by=str(current_user_id(user_ctx) or user_ctx.get("sub") or "system"),
            )
            db.add(row)
        else:
            row.value = payload
            row.updated_by = str(current_user_id(user_ctx) or user_ctx.get("sub") or "system")
        await db.commit()
        await write_audit_log(
            action="save_reference_data",
            resource_type="reference_data",
            user_id=current_user_id(user_ctx),
            tenant_id=tenant_id,
            new_values=payload,
        )
        return {"data": payload, "source": "database"}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({
        "data": {"dictionaries": [], "masterData": []},
        "source": "unavailable",
    })


# ── User CRUD ────────────────────────────────────────────

@router.get("/users")
async def list_users(user_ctx: dict = Depends(require_admin)):
    """用户列表."""
    async def _query(db):
        from app.models.relational import OrgUnit, Role, User, UserOrgMembership, UserRole
        tenant_id = current_tenant_id(user_ctx)
        result = await db.execute(select(User).where(User.tenant_id == tenant_id).order_by(User.id))
        users = result.scalars().all()
        out = []
        for u in users:
            roles_res = await db.execute(
                select(Role.id, Role.name, Role.label)
                .join(UserRole, UserRole.role_id == Role.id)
                .where(UserRole.user_id == u.id, UserRole.tenant_id == tenant_id, Role.tenant_id == tenant_id)
                .order_by(Role.id)
            )
            orgs_res = await db.execute(
                select(
                    OrgUnit.id,
                    OrgUnit.code,
                    OrgUnit.name,
                    OrgUnit.org_type,
                    UserOrgMembership.position_title,
                    UserOrgMembership.is_primary,
                )
                .join(UserOrgMembership, UserOrgMembership.org_unit_id == OrgUnit.id)
                .where(
                    UserOrgMembership.user_id == u.id,
                    UserOrgMembership.tenant_id == tenant_id,
                    OrgUnit.tenant_id == tenant_id,
                )
                .order_by(UserOrgMembership.is_primary.desc(), OrgUnit.sort_order, OrgUnit.id)
            )
            out.append({
                "id": u.id, "username": u.username, "display_name": u.display_name,
                "email": u.email, "phone": u.phone, "avatar_url": getattr(u, "avatar_url", None),
                "is_active": u.is_active, "is_admin": u.is_admin,
                "login_failed_count": getattr(u, "login_failed_count", 0),
                "locked_until": u.locked_until.isoformat() if getattr(u, "locked_until", None) else None,
                "force_password_change": getattr(u, "force_password_change", False),
                "last_login_at": u.last_login_at.isoformat() if getattr(u, "last_login_at", None) else None,
                "last_login_ip": getattr(u, "last_login_ip", None),
                "mfa_enabled": getattr(u, "mfa_enabled", False),
                "sso_provider": getattr(u, "sso_provider", None),
                "sso_subject": getattr(u, "sso_subject", None),
                "roles": [{"id": r[0], "name": r[1], "label": r[2]} for r in roles_res.fetchall()],
                "org_units": [
                    {
                        "id": o[0],
                        "code": o[1],
                        "name": o[2],
                        "org_type": o[3],
                        "position_title": o[4],
                        "is_primary": o[5],
                    }
                    for o in orgs_res.fetchall()
                ],
            })
        return {"data": out}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"data": _MOCK_USERS_ADMIN})


@router.post("/users")
async def create_user(body: UserCreate, user_ctx: dict = Depends(require_admin)):
    """创建用户."""
    async def _query(db):
        from app.models.relational import OrgUnit, User, UserOrgMembership, UserRole
        tenant_id = current_tenant_id(user_ctx)
        await assert_tenant_quota(db, tenant_id, "users")
        existing = await db.scalar(select(User).where(User.tenant_id == tenant_id, User.username == body.username))
        if existing:
            raise HTTPException(400, "用户名已存在")
        if body.email:
            existing_email = await db.scalar(select(User).where(User.tenant_id == tenant_id, User.email == body.email.lower()))
            if existing_email:
                raise HTTPException(400, "Email already exists")
        user = User(
            tenant_id=tenant_id,
            username=body.username, display_name=body.display_name,
            email=body.email.lower() if body.email else None,
            phone=body.phone or None,
            avatar_url=body.avatar_url,
            hashed_password=_hash_password(body.password),
            is_admin=body.is_admin,
        )
        db.add(user)
        await db.flush()
        for rid in body.role_ids:
            db.add(UserRole(tenant_id=tenant_id, user_id=user.id, role_id=rid))
        org_unit_ids = list(dict.fromkeys(body.org_unit_ids))
        if body.primary_org_unit_id and body.primary_org_unit_id not in org_unit_ids:
            org_unit_ids.insert(0, body.primary_org_unit_id)
        if org_unit_ids:
            valid_org_ids = set((await db.execute(
                select(OrgUnit.id).where(OrgUnit.tenant_id == tenant_id, OrgUnit.id.in_(org_unit_ids))
            )).scalars().all())
            primary_id = body.primary_org_unit_id or org_unit_ids[0]
            for org_id in org_unit_ids:
                if org_id not in valid_org_ids:
                    continue
                db.add(UserOrgMembership(
                    tenant_id=tenant_id,
                    user_id=user.id,
                    org_unit_id=org_id,
                    position_title=body.position_title,
                    is_primary=org_id == primary_id,
                ))
        await db.commit()
        return {"id": user.id, "username": user.username}

    result = await _try_db(_query)
    if result is not None:
        return result
    return _admin_db_fallback({"id": len(_MOCK_USERS_ADMIN) + 10, "username": body.username})


@router.put("/users/{user_id}")
async def update_user(user_id: int, body: UserUpdate, user_ctx: dict = Depends(require_admin)):
    """更新用户."""
    async def _query(db):
        from app.models.relational import OrgUnit, User, UserOrgMembership, UserRole
        from app.services.records import change_audit

        tenant_id = current_tenant_id(user_ctx)
        user = await db.scalar(select(User).where(
            User.id == user_id, User.tenant_id == tenant_id,
        ).with_for_update())
        if user is None:
            return None
        old_access = {}
        new_access = {}
        if body.display_name is not None:
            user.display_name = body.display_name
        if body.email is not None:
            user.email = body.email
        if "phone" in body.model_fields_set:
            user.phone = body.phone or None
        if body.avatar_url is not None:
            user.avatar_url = body.avatar_url
        if body.is_active is not None and body.is_active != user.is_active:
            old_access["is_active"] = user.is_active
            new_access["is_active"] = body.is_active
            user.is_active = body.is_active
        if body.is_admin is not None and body.is_admin != user.is_admin:
            old_access["is_admin"] = user.is_admin
            new_access["is_admin"] = body.is_admin
            user.is_admin = body.is_admin
        if body.role_ids is not None:
            previous_roles = sorted(set((await db.scalars(select(UserRole.role_id).where(
                UserRole.user_id == user_id, UserRole.tenant_id == tenant_id,
            ))).all()))
            next_roles = sorted(set(body.role_ids))
            if previous_roles != next_roles:
                old_access["role_ids"] = previous_roles
                new_access["role_ids"] = next_roles
            await db.execute(
                UserRole.__table__.delete().where(UserRole.user_id == user_id, UserRole.tenant_id == tenant_id)
            )
            for rid in body.role_ids:
                db.add(UserRole(tenant_id=tenant_id, user_id=user_id, role_id=rid))
        if body.org_unit_ids is not None:
            await db.execute(
                UserOrgMembership.__table__.delete().where(
                    UserOrgMembership.user_id == user_id,
                    UserOrgMembership.tenant_id == tenant_id,
                )
            )
            org_unit_ids = list(dict.fromkeys(body.org_unit_ids))
            if body.primary_org_unit_id and body.primary_org_unit_id not in org_unit_ids:
                org_unit_ids.insert(0, body.primary_org_unit_id)
            if org_unit_ids:
                valid_org_ids = set((await db.execute(
                    select(OrgUnit.id).where(OrgUnit.tenant_id == tenant_id, OrgUnit.id.in_(org_unit_ids))
                )).scalars().all())
                primary_id = body.primary_org_unit_id or org_unit_ids[0]
                for org_id in org_unit_ids:
                    if org_id not in valid_org_ids:
                        continue
                    db.add(UserOrgMembership(
                        tenant_id=tenant_id,
                        user_id=user_id,
                        org_unit_id=org_id,
                        position_title=body.position_title,
                        is_primary=org_id == primary_id,
                    ))
        elif body.position_title is not None or body.primary_org_unit_id is not None:
            memberships = (await db.execute(select(UserOrgMembership).where(
                UserOrgMembership.user_id == user_id,
                UserOrgMembership.tenant_id == tenant_id,
            ))).scalars().all()
            for membership in memberships:
                if body.position_title is not None:
                    membership.position_title = body.position_title
                if body.primary_org_unit_id is not None:
                    membership.is_primary = membership.org_unit_id == body.primary_org_unit_id
        if new_access:
            await change_audit(
                db, action="update_user_access", resource_type="user", resource_id=user_id,
                user_id=current_user_id(user_ctx), tenant_id=tenant_id,
                old_values=old_access, new_values=new_access,
            )
        await db.commit()
        return {"id": user.id}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"id": user_id})


@router.delete("/users/{user_id}")
async def delete_user(user_id: int, user_ctx: dict = Depends(require_admin)):
    """删除用户."""
    async def _query(db):
        from app.models.relational import User, UserOrgMembership, UserRole
        from app.services.records import change_audit

        tenant_id = current_tenant_id(user_ctx)
        user = await db.scalar(select(User).where(
            User.id == user_id, User.tenant_id == tenant_id,
        ).with_for_update())
        if user is None:
            return None
        await db.execute(UserRole.__table__.delete().where(UserRole.user_id == user_id, UserRole.tenant_id == tenant_id))
        await db.execute(UserOrgMembership.__table__.delete().where(
            UserOrgMembership.user_id == user_id,
            UserOrgMembership.tenant_id == tenant_id,
        ))
        await db.delete(user)
        await change_audit(
            db, action="delete_user", resource_type="user", resource_id=user_id,
            user_id=current_user_id(user_ctx), tenant_id=tenant_id,
            old_values={"is_active": user.is_active, "is_admin": user.is_admin},
        )
        await db.commit()
        return {"ok": True}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"ok": True})


@router.put("/users/{user_id}/security")
async def update_user_security(user_id: int, body: UserSecurityAction, user_ctx: dict = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    """Update security-sensitive user settings and write an audit event."""
    from datetime import datetime, timedelta
    from app.models.relational import User

    tenant_id = current_tenant_id(user_ctx)
    user = await db.scalar(
        select(User).where(User.id == user_id, User.tenant_id == tenant_id).with_for_update()
    )
    if user is None:
        raise HTTPException(404, "User not found")
    changes = body.dict(exclude_unset=True)
    if body.password:
        validate_password_policy(body.password)
        user.hashed_password = hash_password(body.password)
        user.force_password_change = True if body.force_password_change is None else bool(body.force_password_change)
        changes["password"] = "***"
    if body.locked is not None:
        user.locked_until = datetime.utcnow() + timedelta(days=3650) if body.locked else None
        user.login_failed_count = 0 if not body.locked else user.login_failed_count
    if body.force_password_change is not None:
        user.force_password_change = body.force_password_change
    if body.is_active is not None:
        user.is_active = body.is_active
    if body.sso_provider is not None:
        user.sso_provider = body.sso_provider or None
    if body.sso_subject is not None:
        user.sso_subject = body.sso_subject or None
    await db.commit()
    await write_audit_log(
        action="update_user_security",
        resource_type="user",
        resource_id=user.id,
        user_id=current_user_id(user_ctx),
        tenant_id=tenant_id,
        new_values=changes,
    )
    return {"ok": True}


@router.get("/users/{user_id}/sessions")
async def list_user_sessions(user_id: int, user_ctx: dict = Depends(require_admin)):
    async def _query(db):
        from app.models.relational import UserSession
        tenant_id = current_tenant_id(user_ctx)
        rows = (await db.execute(
            select(UserSession)
            .where(UserSession.user_id == user_id, UserSession.tenant_id == tenant_id)
            .order_by(UserSession.created_at.desc())
        )).scalars().all()
        return {
            "data": [
                {
                    "id": row.id,
                    "session_id": row.session_id,
                    "login_method": row.login_method,
                    "ip_address": row.ip_address,
                    "user_agent": row.user_agent,
                    "expires_at": row.expires_at.isoformat() if row.expires_at else None,
                    "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
                for row in rows
            ]
        }

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"data": []})


@router.post("/sessions/{session_id}/revoke")
async def revoke_user_session(session_id: str, user_ctx: dict = Depends(require_admin)):
    async def _query(db):
        ok = await revoke_session(db, session_id, current_user_id(user_ctx))
        await db.commit()
        await write_audit_log(
            action="revoke_session",
            resource_type="user_session",
            user_id=current_user_id(user_ctx),
            tenant_id=current_tenant_id(user_ctx),
            new_values={"session_id": session_id},
        )
        return {"ok": ok}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"ok": False})


# ── Role CRUD ────────────────────────────────────────────

# -- Organization CRUD -----------------------------------------------------

def _org_audit_payload(org):
    return {
        "id": org.id,
        "tenant_id": org.tenant_id,
        "parent_id": org.parent_id,
        "code": org.code,
        "name": org.name,
        "org_type": org.org_type,
        "sort_order": org.sort_order,
        "status": org.status,
        "description": org.description,
    }


async def _lock_org_structure(db: AsyncSession, tenant_id: int) -> None:
    # Serialize edits to the hierarchy before reading it, including inserts into empty branches.
    if db.get_bind().dialect.name == "sqlite":
        await db.execute(text("BEGIN IMMEDIATE"))
    else:
        await db.execute(select(Tenant.id).where(Tenant.id == tenant_id).with_for_update())


def _validate_org_parent(org_id: int, parent_id: int | None, orgs_by_id: dict[int, OrgUnit]) -> None:
    visited = set()
    while parent_id is not None:
        if parent_id == org_id:
            raise HTTPException(400, "上级组织不能是自身或其下级组织")
        if parent_id in visited:
            raise HTTPException(409, "上级组织的层级存在循环")
        parent = orgs_by_id.get(parent_id)
        if parent is None:
            raise HTTPException(400, "父级组织不存在")
        visited.add(parent_id)
        parent_id = parent.parent_id


@router.get("/org-units")
async def list_org_units(user_ctx: dict = Depends(require_admin)):
    """List organization units used as the source of data-scope permissions."""
    async def _query(db):
        from app.models.relational import OrgUnit, UserOrgMembership
        from sqlalchemy import func as sa_func

        tenant_id = current_tenant_id(user_ctx)
        member_counts = dict((await db.execute(
            select(UserOrgMembership.org_unit_id, sa_func.count(UserOrgMembership.user_id))
            .where(UserOrgMembership.tenant_id == tenant_id)
            .group_by(UserOrgMembership.org_unit_id)
        )).all())
        orgs = (await db.execute(
            select(OrgUnit).where(OrgUnit.tenant_id == tenant_id).order_by(OrgUnit.sort_order, OrgUnit.id)
        )).scalars().all()
        return {
            "data": [
                {
                    "id": org.id,
                    "tenant_id": org.tenant_id,
                    "parent_id": org.parent_id,
                    "code": org.code,
                    "name": org.name,
                    "org_type": org.org_type,
                    "sort_order": org.sort_order,
                    "status": org.status,
                    "description": org.description,
                    "member_count": int(member_counts.get(org.id, 0)),
                    "created_at": org.created_at.isoformat() if getattr(org, "created_at", None) else None,
                    "updated_at": org.updated_at.isoformat() if getattr(org, "updated_at", None) else None,
                }
                for org in orgs
            ]
        }

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"data": []})


@router.post("/org-units")
async def create_org_unit(body: OrgUnitCreate, user_ctx: dict = Depends(require_admin)):
    """Create an organization unit."""
    async def _query(db):
        tenant_id = current_tenant_id(user_ctx)
        await _lock_org_structure(db, tenant_id)
        existing = await db.scalar(select(OrgUnit).where(OrgUnit.tenant_id == tenant_id, OrgUnit.code == body.code))
        if existing:
            raise HTTPException(400, "组织编码已存在")
        if body.parent_id is not None:
            parent = await db.get(OrgUnit, body.parent_id)
            if not parent or parent.tenant_id != tenant_id:
                raise HTTPException(400, "父级组织不存在")
        org = OrgUnit(tenant_id=tenant_id, **body.dict())
        db.add(org)
        await db.commit()
        await db.refresh(org)
        await write_audit_log(
            action="create_org_unit",
            resource_type="org_unit",
            resource_id=org.id,
            user_id=current_user_id(user_ctx),
            tenant_id=tenant_id,
            new_values=_org_audit_payload(org),
        )
        return {"id": org.id, "code": org.code}

    result = await _try_db(_query)
    if result is not None:
        return result
    return _admin_db_fallback({"id": 0, "code": body.code})


@router.put("/org-units/{org_id}")
async def update_org_unit(org_id: int, body: OrgUnitUpdate, user_ctx: dict = Depends(require_admin)):
    """Update an organization unit."""
    async def _query(db):
        tenant_id = current_tenant_id(user_ctx)
        updates = body.model_dump(exclude_unset=True)
        if "parent_id" in updates or "sort_order" in updates:
            await _lock_org_structure(db, tenant_id)
        org = await db.get(OrgUnit, org_id)
        if not org or org.tenant_id != tenant_id:
            return None
        old_values = _org_audit_payload(org)
        if not updates:
            return {"id": org.id}
        if "code" in updates and updates["code"] != org.code:
            existing = await db.scalar(select(OrgUnit).where(OrgUnit.tenant_id == tenant_id, OrgUnit.code == updates["code"]))
            if existing:
                raise HTTPException(400, "组织编码已存在")
        if "parent_id" in updates and updates["parent_id"] is not None:
            orgs = await db.scalars(select(OrgUnit).where(OrgUnit.tenant_id == tenant_id))
            _validate_org_parent(org_id, updates["parent_id"], {unit.id: unit for unit in orgs})
        for key, value in updates.items():
            setattr(org, key, value)
        await db.commit()
        await db.refresh(org)
        await write_audit_log(
            action="update_org_unit",
            resource_type="org_unit",
            resource_id=org.id,
            user_id=current_user_id(user_ctx),
            tenant_id=tenant_id,
            old_values=old_values,
            new_values=_org_audit_payload(org),
        )
        return {"id": org.id}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"id": org_id})


@router.post("/org-units/{org_id}/move")
async def move_org_unit(org_id: int, body: OrgUnitMove, user_ctx: dict = Depends(require_admin)):
    """Place an organization next to a sibling or inside a target organization."""
    from app.services.records import change_audit

    tenant_id = current_tenant_id(user_ctx)

    async def _query(db):
        await _lock_org_structure(db, tenant_id)
        orgs = (await db.scalars(
            select(OrgUnit).where(OrgUnit.tenant_id == tenant_id).order_by(OrgUnit.sort_order, OrgUnit.id)
        )).all()
        orgs_by_id = {unit.id: unit for unit in orgs}
        org = orgs_by_id.get(org_id)
        target = orgs_by_id.get(body.target_id)
        if org is None or target is None:
            raise HTTPException(404, "组织不存在")
        if org.id == target.id:
            raise HTTPException(400, "不能将组织移动到自身")

        parent_id = target.id if body.placement == "inside" else target.parent_id
        _validate_org_parent(org.id, parent_id, orgs_by_id)
        current_siblings = [unit for unit in orgs if unit.parent_id == parent_id]
        siblings = [unit for unit in current_siblings if unit.id != org_id]
        if body.placement == "inside":
            index = len(siblings)
        else:
            index = siblings.index(target)
            if body.placement == "after":
                index += 1
        siblings.insert(index, org)

        if org.parent_id == parent_id and siblings == current_siblings:
            return {"id": org.id, "parent_id": org.parent_id, "sort_order": org.sort_order}

        old_values = _org_audit_payload(org)
        org.parent_id = parent_id
        for sort_order, sibling in enumerate(siblings):
            sibling.sort_order = sort_order

        new_values = _org_audit_payload(org)
        await change_audit(
            db,
            action="update_org_unit",
            resource_type="org_unit",
            resource_id=org.id,
            user_id=current_user_id(user_ctx),
            tenant_id=tenant_id,
            old_values=old_values,
            new_values={
                **new_values,
                "target_id": target.id,
                "placement": body.placement,
            },
        )
        await db.commit()
        return {"id": org_id, "parent_id": parent_id, "sort_order": new_values["sort_order"]}

    return await _try_db(_query)


@router.delete("/org-units/{org_id}")
async def delete_org_unit(org_id: int, user_ctx: dict = Depends(require_admin)):
    """Delete an empty organization unit."""
    async def _query(db):
        from app.models.relational import UserOrgMembership

        tenant_id = current_tenant_id(user_ctx)
        await _lock_org_structure(db, tenant_id)
        org = await db.get(OrgUnit, org_id)
        if not org or org.tenant_id != tenant_id:
            return None
        child = await db.scalar(select(OrgUnit.id).where(OrgUnit.parent_id == org_id, OrgUnit.tenant_id == tenant_id).limit(1))
        if child:
            raise HTTPException(400, "请先删除子组织")
        member = await db.scalar(select(UserOrgMembership.id).where(
            UserOrgMembership.org_unit_id == org_id,
            UserOrgMembership.tenant_id == tenant_id,
        ).limit(1))
        if member:
            raise HTTPException(400, "该组织仍有成员，不能删除")
        old_values = _org_audit_payload(org)
        await db.delete(org)
        await db.commit()
        await write_audit_log(
            action="delete_org_unit",
            resource_type="org_unit",
            resource_id=org_id,
            user_id=current_user_id(user_ctx),
            tenant_id=tenant_id,
            old_values=old_values,
        )
        return {"ok": True}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"ok": True})


@router.get("/roles")
async def list_roles(user_ctx: dict = Depends(require_admin)):
    """角色列表."""
    async def _query(db):
        from app.models.relational import Role, RolePermission
        tenant_id = current_tenant_id(user_ctx)
        result = await db.execute(select(Role).where(Role.tenant_id == tenant_id).order_by(Role.id))
        roles = result.scalars().all()
        out = []
        for r in roles:
            perms_res = await db.execute(
                select(RolePermission).where(RolePermission.role_id == r.id, RolePermission.tenant_id == tenant_id)
            )
            perms = perms_res.scalars().all()
            out.append({
                "id": r.id, "name": r.name, "label": r.label, "description": r.description,
                "permissions": [
                    {
                        "id": p.id,
                        "resource_type": p.resource_type,
                        "resource_key": p.resource_key,
                        "action": p.action,
                        "effect": getattr(p, "effect", "allow"),
                        "data_scope": getattr(p, "data_scope", "all"),
                        "condition_json": getattr(p, "condition_json", None),
                        "field_rules_json": getattr(p, "field_rules_json", None),
                        "priority": getattr(p, "priority", 100),
                        "enabled": getattr(p, "enabled", True),
                    }
                    for p in perms
                ],
            })
        return {"data": out}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"data": _MOCK_ROLES})


@router.post("/roles")
async def create_role(body: RoleCreate, user_ctx: dict = Depends(require_admin)):
    """创建角色."""
    async def _query(db):
        role = await stage_role(db, current_tenant_id(user_ctx), **body.model_dump())
        await db.commit()
        await db.refresh(role)
        return {"id": role.id, "name": role.name}

    result = await _try_db(_query)
    if result is not None:
        return result
    return _admin_db_fallback({"id": len(_MOCK_ROLES) + 10, "name": body.name})


@router.put("/roles/{role_id}")
async def update_role(
    role_id: Annotated[int, Path(gt=0, le=2**31 - 1)],
    body: RoleUpdate,
    user_ctx: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """更新角色展示信息，保留角色编码和权限。"""
    from app.models.relational import Role

    tenant_id = current_tenant_id(user_ctx)
    role = await db.scalar(select(Role).where(Role.id == role_id, Role.tenant_id == tenant_id).with_for_update())
    if role is None:
        raise HTTPException(404, "Role not found")
    old_values = {"label": role.label, "description": role.description}
    new_values = {**old_values, **body.model_dump(exclude_unset=True)}
    result = {"id": role.id, "name": role.name, **new_values}
    if old_values != new_values:
        role.label = new_values["label"]
        role.description = new_values["description"]
        await db.commit()
        await write_audit_log(
            action="update_role",
            resource_type="role",
            resource_id=role_id,
            user_id=current_user_id(user_ctx),
            tenant_id=tenant_id,
            old_values=old_values,
            new_values=new_values,
        )
    return result


@router.put("/roles/{role_id}/permissions")
async def set_permissions(role_id: int, body: PermissionSet, user_ctx: dict = Depends(require_admin)):
    """设置角色权限."""
    async def _query(db):
        from app.models.relational import RolePermission
        tenant_id = current_tenant_id(user_ctx)
        target_role_id = body.role_id or role_id
        await db.execute(
            RolePermission.__table__.delete().where(RolePermission.role_id == target_role_id, RolePermission.tenant_id == tenant_id)
        )
        for p in body.permissions:
            db.add(RolePermission(
                tenant_id=tenant_id,
                role_id=target_role_id,
                resource_type=p.get("resource_type", "action"),
                resource_key=p.get("resource_key"),
                action=p.get("action", "view"),
                effect=p.get("effect", "allow"),
                data_scope=p.get("data_scope", "all"),
                condition_json=p.get("condition_json"),
                field_rules_json=p.get("field_rules_json"),
                priority=int(p.get("priority", 100) or 100),
                enabled=bool(p.get("enabled", True)),
            ))
        await db.commit()
        await write_audit_log(
            action="set_role_permissions",
            resource_type="role",
            resource_id=target_role_id,
            user_id=current_user_id(user_ctx),
            tenant_id=tenant_id,
            new_values={"permissions": body.permissions},
        )
        return {"ok": True}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"ok": True})


@router.delete("/roles/{role_id}")
async def delete_role(role_id: int, user_ctx: dict = Depends(require_admin)):
    """删除角色."""
    async def _query(db):
        from app.models.relational import Role
        from app.services.records import change_audit

        tenant_id = current_tenant_id(user_ctx)
        role = await db.get(Role, role_id)
        if not role or role.tenant_id != tenant_id:
            return None
        await db.delete(role)
        await change_audit(
            db, action="delete_role", resource_type="role", resource_id=role_id,
            user_id=current_user_id(user_ctx), tenant_id=tenant_id,
            old_values={"name": role.name},
        )
        await db.commit()
        return {"ok": True}

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({"ok": True})


@router.get("/role-templates")
async def list_role_templates(user_ctx: dict = Depends(require_admin)):
    return {"data": ROLE_TEMPLATES}


@router.get("/iam/settings")
async def get_iam_settings(user_ctx: dict = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    iam_settings = await load_iam_settings(db)
    oidc = get_oidc_config()
    oidc_public = {key: value for key, value in oidc.items() if key != "client_secret"}
    return {"data": {"security": iam_settings["security"], "oidc": oidc_public}}


@router.put("/iam/settings")
async def update_iam_settings(body: IamSettingsUpdate, user_ctx: dict = Depends(require_platform_admin), db: AsyncSession = Depends(get_db)):
    saved = await save_iam_settings(db, body.dict(), updated_by=str(current_user_id(user_ctx)))
    await db.commit()
    oidc = get_oidc_config()
    oidc_public = {key: value for key, value in oidc.items() if key != "client_secret"}
    await write_audit_log(
        action="update_iam_settings",
        resource_type="identity_access",
        user_id=current_user_id(user_ctx),
        tenant_id=current_tenant_id(user_ctx),
        new_values={"security": saved["security"], "oidc": oidc_public},
    )
    return {"data": {"security": saved["security"], "oidc": oidc_public}}


@router.post("/permissions/simulate")
async def simulate_permission(
    body: PermissionSimulateRequest,
    user_ctx: dict = Depends(require_admin),
    db = Depends(get_db),
):
    from app.models.relational import User
    tenant_id = current_tenant_id(user_ctx)
    target = await db.get(User, body.user_id)
    if not target or target.tenant_id != tenant_id:
        raise HTTPException(404, "User not found")
    principal = {"uid": target.id, "sub": target.username, "is_admin": target.is_admin, "tenant_id": tenant_id}
    if body.form_id is not None:
        decision = await evaluate_form_permission(
            principal,
            body.form_id,
            body.action,
            db,
            field_name=body.field_name,
            record_data=body.record,
        )
    else:
        allowed = await has_permission(principal, body.resource_type, body.resource_key, body.action, db)
        decision = {
            "allowed": allowed,
            "source": "role_permission",
            "reason": "generic RBAC evaluation",
            "matched": [],
        }
    await write_audit_log(
        action="simulate_permission",
        resource_type="permission",
        user_id=current_user_id(user_ctx),
        tenant_id=tenant_id,
        new_values=body.dict(),
    )
    return {"data": decision}


# ── Audit Logs ──────────────────────────────────────────

def _audit_positive_form_id(value: object) -> int | None:
    if isinstance(value, str) and len(value) <= 10 and value.isascii() and value.isdecimal():
        value = int(value)
    # Form.id is a signed SQL Integer.
    return value if type(value) is int and 0 < value <= 2_147_483_647 else None


def _audit_json_object(value: str | None) -> dict:
    if not value:
        return {}
    try:
        payload = json.loads(value)
    except (ValueError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _audit_form_reference(event: AuditLog) -> tuple[int | None, str | None]:
    family, separator, suffix = event.resource_type.partition(":")
    if separator and family in {"form_application", "alert", "material"}:
        form_id = _audit_positive_form_id(suffix)
        if form_id is None:
            return None, None
    elif event.resource_type in {"form", "platform_form"}:
        form_id = _audit_positive_form_id(event.resource_id)
    elif event.resource_type in {"physical_record", "dynamic_record", "workflow_def", "workflow_binding", "workflow_instance"}:
        form_id = None
    else:
        return None, None

    changes = [_audit_json_object(event.new_values), _audit_json_object(event.old_values)]
    if form_id is None:
        for change in changes:
            form_id = _audit_positive_form_id(change.get("form_id"))
            if form_id is not None:
                break
    for change in changes:
        name = change.get("form_name")
        source_id = _audit_positive_form_id(change.get("form_id"))
        if isinstance(name, str) and name.strip() and (source_id is None or source_id == form_id):
            return form_id, name.strip()
    return form_id, None


async def _audit_form_context(
    db: AsyncSession, tenant_id: int, events: list[AuditLog],
) -> dict[int, tuple[int | None, str | None]]:
    from app.models.relational import Form

    references = {event.id: _audit_form_reference(event) for event in events}
    form_ids = {form_id for form_id, name in references.values() if form_id is not None and name is None}
    names = {}
    if form_ids:
        rows = await db.execute(
            select(Form.id, Form.name).where(Form.tenant_id == tenant_id, Form.id.in_(form_ids))
        )
        names = {form_id: name for form_id, name in rows}
    return {
        event_id: (form_id, name or names.get(form_id))
        for event_id, (form_id, name) in references.items()
    }


def _audit_payload(event: AuditLog, form_context: dict[int, tuple[int | None, str | None]]) -> dict:
    form_id, form_name = form_context[event.id]
    return {
        "id": event.id,
        "tenant_id": event.tenant_id,
        "user_id": event.user_id,
        "ip_address": event.ip_address,
        "operation_source": event.operation_source,
        "ai_run_id": event.ai_run_id,
        "action": event.action,
        "resource_type": event.resource_type,
        "resource_id": event.resource_id,
        "form_id": form_id,
        "form_name": form_name,
        "old_values": event.old_values,
        "new_values": event.new_values,
        "timestamp": event.timestamp.isoformat() if event.timestamp else None,
    }


@router.get("/audit-logs")
async def list_audit_logs(
    resource_type: Optional[str] = None,
    action: Optional[str] = None,
    user_id: Optional[int] = None,
    keyword: Optional[str] = None,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    category: Literal["auth", "access", "configuration", "business", "data", "ai", "other"] | None = None,
    risk: Literal["normal", "high"] | None = None,
    operation_source: Literal["human", "ai", "system", "import", "sync", "unrecorded"] | None = None,
    group_batches: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    cursor: Annotated[str | None, Query(max_length=128)] = None,
    include_summary: bool = True,
    user: dict = Depends(require_admin),
):
    """游标优先于页码。汇总涵盖所有符合筛选条件的事件，可在续页时关闭。"""
    tenant_id = current_tenant_id(user)
    keyword = (keyword or "").strip()
    cursors = AuditCursor(
        tenant_id, resource_type=resource_type or None, action=action or None, user_id=user_id,
        keyword=keyword, start_time=start_time, end_time=end_time, category=category, risk=risk,
        operation_source=operation_source, group_batches=group_batches,
    )
    position = cursors.decode(cursor) if cursor is not None else None

    async def _query(db):
        filters = [AuditLog.tenant_id == tenant_id]
        timestamp = audit_timestamp(db)
        event_category = category_expression()
        event_risk = risk_expression()
        detail = aliased(AuditLog)
        related = select(detail.id).where(
            detail.tenant_id == AuditLog.tenant_id,
            detail.parent_event_id == AuditLog.id,
        ).correlate(AuditLog)
        if group_batches:
            filters.append(AuditLog.parent_event_id.is_(None))
        if operation_source == "unrecorded":
            filters.append(AuditLog.operation_source.is_(None))
        elif operation_source:
            filters.append(AuditLog.operation_source == operation_source)
        if resource_type:
            filters.append(AuditLog.resource_type == resource_type)
        if action:
            filters.append(AuditLog.action == action)
        if user_id is not None:
            filters.append(AuditLog.user_id == user_id)
        if start_time:
            filters.append(timestamp >= start_time)
        if end_time:
            filters.append(timestamp <= end_time)
        if keyword:
            pattern = f"%{keyword}%"
            matches = [
                AuditLog.action.ilike(pattern),
                AuditLog.resource_type.ilike(pattern),
                AuditLog.ai_run_id.ilike(pattern),
                AuditLog.old_values.ilike(pattern),
                AuditLog.new_values.ilike(pattern),
            ]
            if group_batches:
                matches.append(related.where(or_(detail.old_values.ilike(pattern), detail.new_values.ilike(pattern))).exists())
            filters.append(or_(*matches))

        total, summary = await exact_summary(db, filters, category, risk) if include_summary else (None, None)
        if category:
            filters.append(event_category == category)
        if risk:
            filters.append(event_risk == risk)
        query = select(AuditLog, event_category, event_risk, related.exists()).where(*filters)
        rows = await fetch_page(db, query, timestamp, position, page, page_size)
        next_cursor = None
        if len(rows) > page_size:
            rows = rows[:page_size]
            last = rows[-1][0]
            next_cursor = cursors.encode(last.timestamp, last.id)
        form_context = await _audit_form_context(db, tenant_id, [row[0] for row in rows])
        return {
            "data": [
                {**_audit_payload(event, form_context), "category": kind, "risk": level, "has_details": has_details}
                for event, kind, level, has_details in rows
            ],
            "total": total, "page": page, "page_size": page_size,
            "summary": summary, "next_cursor": next_cursor,
        }

    result = await _try_db(_query)
    return result if result is not None else _admin_db_fallback({
        "data": [],
        "total": 0 if include_summary else None,
        "page": page,
        "page_size": page_size,
        "summary": {"resource_counts": {}, "action_counts": {}, "category_counts": {}, "risk_counts": {}} if include_summary else None,
        "next_cursor": None,
    })


@router.get("/audit-logs/{event_id}/details")
async def list_audit_details(
    event_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    tenant_id = current_tenant_id(user)
    event = await db.scalar(select(AuditLog.id).where(
        AuditLog.id == event_id, AuditLog.tenant_id == tenant_id, AuditLog.parent_event_id.is_(None),
    ))
    if event is None:
        raise HTTPException(404, "Audit event not found")
    filters = (AuditLog.tenant_id == tenant_id, AuditLog.parent_event_id == event_id)
    total = await db.scalar(select(func.count()).select_from(AuditLog).where(*filters))
    result = await db.scalars(
        select(AuditLog).where(*filters).order_by(AuditLog.id).offset((page - 1) * page_size).limit(page_size)
    )
    details = list(result.all())
    form_context = await _audit_form_context(db, tenant_id, details)
    return {
        "data": [_audit_payload(detail, form_context) for detail in details],
        "total": total, "page": page, "page_size": page_size,
    }
