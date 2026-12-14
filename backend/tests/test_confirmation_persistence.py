"""Exercise the persistent confirmation store across isolated SQLite sessions."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core import db
from app.models.relational import AIConfirmationToken
from app.services.ai.confirmation_store import DatabaseConfirmationStore


OWNER = "tenant:1:alice"


@pytest_asyncio.fixture
async def sessions(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'confirmations.sqlite'}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(AIConfirmationToken.__table__.create)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(db, "AsyncSessionLocal", factory)
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_confirmation_commits_across_sessions(sessions):
    actions = [{"type": "save", "name": "物料"}]
    created = await DatabaseConfirmationStore().create(
        {"user_key": OWNER, "actions": actions, "risk_level": "high"}
    )
    token = created["token"]
    reader = DatabaseConfirmationStore()
    denied = await reader.consume(token, user_key="tenant:2:alice")
    assert denied == {"valid": False, "reason": "User mismatch"}
    verified = await reader.verify(token, user_key=OWNER)
    assert verified["valid"] is True
    assert verified["payload"]["risk_level"] == "high"
    assert verified["payload"]["actions"] == actions

    consumed = await reader.consume(token, user_key=OWNER)
    assert consumed["valid"] is True
    assert consumed["payload"]["status"] == "confirmed"
    async with sessions() as session:
        row = await session.scalar(
            select(AIConfirmationToken).where(AIConfirmationToken.token == token)
        )
        assert row.status == "confirmed"
        assert row.confirmed_at is not None
        assert row.expires_at.replace(tzinfo=timezone.utc).timestamp() == created["expires_at"]
    assert not (await DatabaseConfirmationStore().consume(token, user_key=OWNER))["valid"]


@pytest.mark.asyncio
@pytest.mark.parametrize("naive_utc", [False, True])
async def test_expired_tokens_are_rejected(sessions, naive_utc):
    store = DatabaseConfirmationStore()
    token = (await store.create({"user_key": OWNER, "ttl": -60}))["token"]
    if naive_utc:
        # SQLAlchemy's SQLite DateTime serializer drops the UTC offset.
        expired = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
        async with sessions.begin() as session:
            await session.execute(
                update(AIConfirmationToken)
                .where(AIConfirmationToken.token == token)
                .values(expires_at=expired)
            )
    assert await store.consume(token, user_key=OWNER) == {"valid": False, "reason": "Token expired"}


@pytest.mark.asyncio
async def test_expiry_between_verification_and_consumption(sessions, monkeypatch):
    store = DatabaseConfirmationStore()
    token = (await store.create({"user_key": OWNER}))["token"]
    verify = store.verify

    async def expire_after_verify(token, user_key=None):
        result = await verify(token, user_key)
        assert result["valid"] is True
        async with sessions.begin() as session:
            await session.execute(
                update(AIConfirmationToken)
                .where(AIConfirmationToken.token == token)
                .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
            )
        return result

    monkeypatch.setattr(store, "verify", expire_after_verify)
    assert not (await store.consume(token, user_key=OWNER))["valid"]
    async with sessions() as session:
        assert await session.scalar(select(AIConfirmationToken.status)) == "pending"


@pytest.mark.asyncio
async def test_only_one_concurrent_consumer_can_commit(sessions, monkeypatch):
    token = (await DatabaseConfirmationStore().create({"user_key": OWNER}))["token"]
    both_verified = asyncio.Barrier(2)
    verify = DatabaseConfirmationStore.verify

    async def verify_together(self, token, user_key=None):
        result = await verify(self, token, user_key)
        assert result["valid"] is True
        # Ensure both preflight reads see pending before either UPDATE runs.
        await asyncio.wait_for(both_verified.wait(), timeout=5)
        return result

    monkeypatch.setattr(DatabaseConfirmationStore, "verify", verify_together)
    results = await asyncio.gather(
        DatabaseConfirmationStore().consume(token, user_key=OWNER),
        DatabaseConfirmationStore().consume(token, user_key=OWNER),
    )
    assert sorted(result["valid"] for result in results) == [False, True]
    async with sessions() as session:
        assert await session.scalar(select(AIConfirmationToken.status)) == "confirmed"
