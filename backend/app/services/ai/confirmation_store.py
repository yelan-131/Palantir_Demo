"""Pluggable confirmation token storage.

Provides a protocol with two implementations:
- InMemoryConfirmationStore: the current behavior (dict-based)
- DatabaseConfirmationStore: persists to the ai_confirmation_tokens table

The store is selected via the `persistConfirmations` safety policy flag.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Protocol, runtime_checkable

from app.core.database_domains import fixed_table_sql


@runtime_checkable
class ConfirmationStore(Protocol):
    """Protocol for confirmation token storage backends."""

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]: ...
    async def verify(self, token: str, user_key: str | None = None) -> dict[str, Any]: ...
    async def consume(self, token: str, user_key: str | None = None) -> dict[str, Any]: ...


class InMemoryConfirmationStore:
    """In-memory confirmation store — the current default behavior."""

    def __init__(self) -> None:
        self._store: dict[str, dict[str, Any]] = {}

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        token = payload.get("token") or f"confirm-{uuid.uuid4().hex[:12]}"
        payload["token"] = token
        payload.setdefault("status", "pending")
        payload.setdefault("created_at", time.time())
        ttl = payload.pop("ttl", 1800)  # 30 min default
        payload["expires_at"] = time.time() + ttl
        self._store[token] = payload
        return payload

    async def verify(self, token: str, user_key: str | None = None) -> dict[str, Any]:
        entry = self._store.get(token)
        if entry is None:
            return {"valid": False, "reason": "Token not found"}
        if entry.get("status") != "pending":
            return {"valid": False, "reason": f"Token is {entry.get('status')}"}
        if time.time() > entry.get("expires_at", 0):
            return {"valid": False, "reason": "Token expired"}
        if user_key and entry.get("user_key") and entry["user_key"] != user_key:
            return {"valid": False, "reason": "User mismatch"}
        return {"valid": True, "payload": entry}

    async def consume(self, token: str, user_key: str | None = None) -> dict[str, Any]:
        verification = await self.verify(token, user_key)
        if not verification.get("valid"):
            return verification
        entry = self._store[token]
        entry["status"] = "confirmed"
        entry["confirmed_at"] = time.time()
        return {"valid": True, "payload": entry}


class DatabaseConfirmationStore:
    """Database-backed confirmation store — persists across restarts."""

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        token = payload.get("token") or f"confirm-{uuid.uuid4().hex[:12]}"
        payload["token"] = token
        payload.setdefault("status", "pending")

        from sqlalchemy import text

        from app.core.db import db_session

        ttl = payload.pop("ttl", 1800)
        expires_at = datetime.fromtimestamp(time.time() + ttl, tz=timezone.utc)

        async with db_session() as session:
            await session.execute(
                text(
                    f"""
                    INSERT INTO {fixed_table_sql("ai_confirmation_tokens")}
                        (token, status, user_key, risk_level, actions_json, expires_at)
                    VALUES
                        (:token, 'pending', :user_key, :risk_level, :actions_json, :expires_at)
                """
                ),
                {
                    "token": token,
                    "user_key": payload.get("user_key", ""),
                    "risk_level": payload.get("risk_level", "low"),
                    "actions_json": json.dumps(payload.get("actions", []), ensure_ascii=False),
                    "expires_at": expires_at,
                },
            )
            await session.commit()

        payload["expires_at"] = expires_at.timestamp()
        return payload

    async def verify(self, token: str, user_key: str | None = None) -> dict[str, Any]:
        from sqlalchemy import text

        from app.core.db import db_session

        async with db_session() as session:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT token, status, user_key, risk_level, actions_json, expires_at "
                            f"FROM {fixed_table_sql('ai_confirmation_tokens')} WHERE token = :token"
                        ),
                        {"token": token},
                    )
                )
                .mappings()
                .first()
            )

        if row is None:
            return {"valid": False, "reason": "Token not found"}
        if row["status"] != "pending":
            return {"valid": False, "reason": f"Token is {row['status']}"}
        expires = row["expires_at"]
        if expires is not None:
            # SQLite returns ISO text for raw SQL and may omit the UTC offset.
            if isinstance(expires, str):
                expires = datetime.fromisoformat(expires)
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) >= expires:
                return {"valid": False, "reason": "Token expired"}
        if user_key and row["user_key"] and row["user_key"] != user_key:
            return {"valid": False, "reason": "User mismatch"}

        return {
            "valid": True,
            "payload": {
                "token": token,
                "status": row["status"],
                "user_key": row["user_key"],
                "actions": json.loads(row["actions_json"]) if row["actions_json"] else [],
                "risk_level": row["risk_level"],
            },
        }

    async def consume(self, token: str, user_key: str | None = None) -> dict[str, Any]:
        verification = await self.verify(token, user_key)
        if not verification.get("valid"):
            return verification

        from sqlalchemy import text

        from app.core.db import db_session

        async with db_session() as session:
            # Atomic single-use guard: the WHERE status='pending' clause makes
            # concurrent consumers race on the row update instead of both
            # passing the earlier verify() read.
            result = await session.execute(
                text(
                    f"UPDATE {fixed_table_sql('ai_confirmation_tokens')} "
                    "SET status = 'confirmed', confirmed_at = :now "
                    "WHERE token = :token AND status = 'pending' AND user_key = :user_key "
                    "AND (expires_at IS NULL OR expires_at > :now)"
                ),
                {
                    "now": datetime.now(timezone.utc),
                    "token": token,
                    "user_key": verification["payload"]["user_key"],
                },
            )
            if result.rowcount != 1:
                return {"valid": False, "reason": "Token has already been used"}
            await session.commit()

        verification["payload"]["status"] = "confirmed"
        return verification
