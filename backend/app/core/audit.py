"""Audit logging helper — best-effort write of change events."""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger

logger = get_logger(__name__)
_audit_session: ContextVar[AsyncSession | None] = ContextVar("audit_session", default=None)


@contextmanager
def bind_audit_session(session: AsyncSession):
    """Stage legacy audit entries in the enclosing business transaction."""
    token = _audit_session.set(session)
    try:
        yield
    finally:
        _audit_session.reset(token)


async def write_audit_log(
    *,
    action: str,
    resource_type: str,
    resource_id: Optional[int] = None,
    old_values: Optional[dict] = None,
    new_values: Optional[dict] = None,
    user_id: Optional[int] = None,
    tenant_id: Optional[int] = None,
) -> None:
    enclosing_session = _audit_session.get()
    try:
        from app.core.db import db_session
        from app.models.relational import AuditLog

        entry = AuditLog(
            tenant_id=tenant_id,
            user_id=user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            old_values=json.dumps(old_values, ensure_ascii=False, default=str) if old_values else None,
            new_values=json.dumps(new_values, ensure_ascii=False, default=str) if new_values else None,
        )
        if enclosing_session is not None:
            enclosing_session.add(entry)
            return
        async with db_session() as session:
            session.add(entry)
            await session.commit()
    except Exception as exc:
        if enclosing_session is not None:
            raise
        logger.warning("Audit log write failed: %s", exc)
