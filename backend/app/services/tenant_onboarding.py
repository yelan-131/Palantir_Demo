"""Tenant onboarding, tenant resolution, quotas, and email helpers."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import smtplib
from datetime import datetime, timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select

from app.config import settings
from app.core.logging import get_logger
from app.core.production_errors import coded_error

logger = get_logger(__name__)

DEFAULT_TENANT_CONFIG = {"brandName": "ManuFoundry", "defaultLanguage": "zh-CN"}
DEFAULT_TENANT_LIMITS = {"users": 50, "applications": 20, "dynamicRecords": 100000}


def effective_tenant_limits(configured_limits: dict | None) -> dict[str, int | None]:
    """Resolve inherited quotas and represent unlimited resources as None."""
    configured_limits = configured_limits or {}
    effective_limits: dict[str, int | None] = {}
    for key, default in DEFAULT_TENANT_LIMITS.items():
        limit = configured_limits.get(key, default)
        effective_limits[key] = int(limit) if isinstance(limit, int) and limit > 0 else None
    return effective_limits


def normalize_domain(domain: str) -> str:
    value = (domain or "").strip().lower()
    if value.startswith("@"):
        value = value[1:]
    if not value or "." not in value:
        raise HTTPException(422, "Invalid tenant email domain")
    return value


def email_domain(email: str) -> str:
    value = (email or "").strip().lower()
    if "@" not in value:
        raise HTTPException(400, "Email login is required for tenant resolution")
    return normalize_domain(value.rsplit("@", 1)[1])


def normalize_invite_email(email: str) -> str:
    value = email.strip().lower()
    try:
        address = Address(addr_spec=value)
    except (ValueError, HeaderParseError):
        raise HTTPException(422, "Enter a valid invite email address") from None
    try:
        domain = address.domain.encode("idna").decode("ascii")
    except UnicodeError:
        raise HTTPException(422, "Enter a valid invite email address") from None
    labels = domain.split(".")
    if (
        not address.username
        or len(value) > 254
        or len(labels) < 2
        or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
    ):
        raise HTTPException(422, "Enter a valid invite email address")
    return value


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _url(path: str, token: str) -> str:
    base = settings.APP_PUBLIC_URL.rstrip("/")
    return f"{base}{path}?token={token}"


def invite_url(token: str) -> str:
    return _url("/invite/accept", token)


def password_reset_url(token: str) -> str:
    return _url("/password-reset", token)


def _send_email(to_email: str, subject: str, body: str) -> bool:
    if not settings.SMTP_HOST:
        logger.info("Email delivery disabled for %s: %s", to_email, subject)
        return False
    try:
        msg = EmailMessage()
        msg["From"] = settings.SMTP_FROM
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as smtp:
            if settings.SMTP_TLS:
                smtp.starttls()
            if settings.SMTP_USER:
                smtp.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            smtp.send_message(msg)
        return True
    except (OSError, ValueError) as exc:
        logger.warning("Email delivery failed for %s via %s:%s: %s", to_email, settings.SMTP_HOST, settings.SMTP_PORT, exc)
        return False


async def resolve_tenant_by_email(db, login: str):
    from app.models.relational import Tenant, TenantDomain

    domain = email_domain(login)
    rows = (await db.execute(
        select(Tenant, TenantDomain)
        .join(TenantDomain, TenantDomain.tenant_id == Tenant.id)
        .where(TenantDomain.domain == domain, TenantDomain.status == "active")
    )).all()
    active = [(tenant, mapping) for tenant, mapping in rows if tenant.status == "active"]
    if not active:
        suspended = [tenant for tenant, _mapping in rows if tenant.status != "active"]
        if suspended:
            raise HTTPException(403, "Tenant is not active")
        raise HTTPException(404, "Tenant domain is not registered")
    if len(active) > 1:
        raise HTTPException(409, "Tenant domain is ambiguous")
    return active[0][0]


async def ensure_tenant_active(db, tenant_id: int):
    from app.models.relational import Tenant

    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    if tenant.status != "active":
        raise HTTPException(403, "Tenant is not active")
    return tenant


async def assert_tenant_quota(db, tenant_id: int, quota_key: str, *, extra_count: int = 0) -> None:
    """Enforce a tenant resource quota.

    ``extra_count`` lets callers add usage that lives outside the counted ORM
    model — e.g. physical-table form records, which share the
    ``dynamicRecords`` quota but are stored in per-form tables.
    """
    from app.models.relational import Application, DynamicRecord, Tenant, User

    tenant = await ensure_tenant_active(db, tenant_id)
    limit = effective_tenant_limits(tenant.limits).get(quota_key)
    if limit is None:
        return
    model_by_key: dict[str, Any] = {
        "users": User,
        "applications": Application,
        "dynamicRecords": DynamicRecord,
    }
    model = model_by_key.get(quota_key)
    if model is None:
        return
    count = await db.scalar(select(func.count(model.id)).where(model.tenant_id == tenant_id))
    if (count or 0) + max(0, int(extra_count)) >= limit:
        raise coded_error(403, "TENANT_RESOURCE_QUOTA_EXCEEDED", f"Tenant quota exceeded: {quota_key}")


async def create_invite(db, *, tenant_id: int, email: str, role: str, invited_by: int | None):
    from app.models.relational import TenantInvite

    token = secrets.token_urlsafe(32)
    invite = TenantInvite(
        tenant_id=tenant_id,
        email=email,
        role=role,
        token_hash=hash_token(token),
        expires_at=datetime.utcnow() + timedelta(days=7),
        invited_by=invited_by,
    )
    db.add(invite)
    await db.flush()
    return invite, invite_url(token)


async def deliver_invite(db, invite, link: str, tenant_name: str) -> dict[str, Any]:
    delivered = await asyncio.to_thread(
        _send_email,
        invite.email,
        "ManuFoundry 工作区邀请",
        f"您已受邀加入「{tenant_name}」。请打开以下链接设置密码并激活账号：\n\n{link}\n\n邀请有效期为 7 天。",
    )
    invite.email_delivered = delivered
    await db.commit()
    payload = {"id": invite.id, "email": invite.email, "role": invite.role, "emailDelivered": delivered}
    if not settings.IS_PRODUCTION:
        payload["inviteUrl"] = link
    return payload


async def create_password_reset(db, *, tenant_id: int, user_id: int, email: str) -> dict[str, Any]:
    from app.models.relational import PasswordResetToken

    token = secrets.token_urlsafe(32)
    row = PasswordResetToken(
        tenant_id=tenant_id,
        user_id=user_id,
        token_hash=hash_token(token),
        expires_at=datetime.utcnow() + timedelta(hours=2),
    )
    db.add(row)
    await db.flush()
    link = password_reset_url(token)
    delivered = _send_email(
        email,
        "Reset your ManuFoundry password",
        f"Use this link to reset your password:\n\n{link}\n\nThis link expires in 2 hours.",
    )
    return {"resetUrl": link, "emailDelivered": delivered}
