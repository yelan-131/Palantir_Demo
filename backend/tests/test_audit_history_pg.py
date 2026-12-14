"""Run only on a disposable PostgreSQL copy. Uses generated data and leaves it there."""
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from uuid import uuid4

import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(os.getenv("AUDIT_HISTORY_TEST") != "1", reason="Requires a disposable history database"),
]


async def test_admin_feed_monthly_recovery_and_protected_versions(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import text

    from app.api import admin
    from app.api.deps import get_current_user
    from app.config import settings
    from app.database import AsyncSessionLocal, _engine
    from app.models.relational import (
        AuditLog, ComponentPage, ComponentPageVersion, Form, FormVersion, Tenant,
        WorkflowDef, WorkflowDefVersion, WorkflowInstance,
    )
    from scripts import audit_archive, history_profile

    assert settings.DATABASE_BACKEND == "postgresql"
    assert re.fullmatch("baseline_verify_history_[a-z0-9_]+", settings.POSTGRES_DB)
    async with AsyncSessionLocal.begin() as session:
        assert await session.scalar(text("SELECT current_database()")) == settings.POSTGRES_DB
        token = uuid4().hex
        tenant = Tenant(name="synthetic", slug=token)
        other = Tenant(name="other", slug=uuid4().hex)
        session.add_all([tenant, other])
        await session.flush()
        tid = tenant.id
        flow = WorkflowDef(tenant_id=tid, name="sample", version=2)
        form = Form(tenant_id=tid, code=token, name="sample")
        page = ComponentPage(tenant_id=tid, code=token, published_version=1)
        stamp = datetime(2026, 10, 31, 23, 59, 59, 999999)
        root = AuditLog(tenant_id=tid, action="import", resource_type="form", timestamp=stamp)
        session.add_all([flow, form, page, root])
        await session.flush()
        session.add_all([
            WorkflowDefVersion(tenant_id=tid, workflow_id=flow.id, version=1, config='{"old":1}'),
            WorkflowDefVersion(tenant_id=tid, workflow_id=flow.id, version=2, config='{"new":2}'),
            WorkflowInstance(tenant_id=tid, workflow_id=flow.id, workflow_version=1, title="pinned"),
            FormVersion(tenant_id=tid, form_id=form.id, version=1, snapshot={"test": 1}),
            ComponentPageVersion(tenant_id=tid, page_id=page.id, version=1, definition={"test": 2}),
            AuditLog(tenant_id=tid, action="create", resource_type="physical_record",
                     parent_event_id=root.id, new_values="synthetic-keyword", timestamp=datetime(2026, 11, 1)),
            AuditLog(tenant_id=tid, action="login_success", resource_type="auth", timestamp=stamp),
            AuditLog(tenant_id=other.id, action="login_success", resource_type="auth", timestamp=stamp),
        ])
    async with _engine.connect() as conn:
        report = await history_profile.profile(conn, tenant_id=tid)
        assert not conn.in_transaction()
    assert report["layout"] == settings.DATABASE_SCHEMA_MODE
    assert report["workflow_instances"]["with_snapshot"] == 1
    assert report["totals"]["workflow"]["referenced_versions"] == 1
    assert report["totals"]["workflow"]["flagged_versions"] == 2
    assert all(entry["current_versions"] == 1 for entry in report["totals"].values())

    app = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[get_current_user] = lambda: {"uid": 10, "tenant_id": tid, "is_admin": True}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        params = {"group_batches": True, "page_size": 1}
        response = await client.get("/audit-logs", params=params)
        assert response.status_code == 200, response.text
        first = response.json()
        assert first["total"] == 2 and first["summary"]["risk_counts"]["high"] == 1
        assert first["data"][0]["action"] == "login_success"
        second = (await client.get("/audit-logs", params=dict(
            params, page=2, cursor=first["next_cursor"], include_summary=False,
        ))).json()
        assert second["total"] is None and second["data"][0]["id"] == root.id
        assert second["data"][0]["has_details"] and not second["next_cursor"]
        result = (await client.get("/audit-logs", params=dict(params, keyword="synthetic-keyword"))).json()
        assert result["total"] == 1 and result["data"][0]["id"] == root.id
        details = (await client.get(f"/audit-logs/{root.id}/details")).json()
        assert details["total"] == 1

    monkeypatch.setenv("AUDIT_ARCHIVE_KEY", os.urandom(32).hex())
    archive, target = tmp_path / "batch.mfa", tmp_path / "offline.db"
    command = ["--tenant-id", str(tid), "--month", "2026-10", "--file", str(archive), "--action"]
    export = await audit_archive.execute(audit_archive.parse_args(command + ["archive", "--apply"]))
    assert export["roots"] == 2 and export["cross_month"] == export["details"] == 1
    restore = await audit_archive.execute(audit_archive.parse_args(
        command + ["restore", "--target", str(target), "--apply"],
    ))
    assert restore["sha256"] == export["sha256"]
    with closing(sqlite3.connect(target)) as recovered:
        assert recovered.execute("SELECT count(*) FROM audit_logs WHERE tenant_id=?", (tid,)).fetchone() == (3,)
    assert (await audit_archive.execute(audit_archive.parse_args(command + ["compare"])))["matches_current"]

    # Run the same opt-in job on both real layouts and reuse its monthly encrypted copy.
    import json
    from datetime import date
    from scripts import audit_retention

    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps(dict(version=1, tenant_id=tid, enabled=True, hold_months=[],
                                      hot_months=1, review_after_months=36, batch_months=1)))
    root_dir = tmp_path / "cold"
    root_dir.mkdir(mode=0o700)
    scope = ["--tenant-id", str(tid), "--policy", str(policy), "--root", str(root_dir)]
    args = audit_retention.parse_args([*scope, "--action", "run", "--apply"])
    as_of = date(2026, 12, 1)
    run = await audit_retention.execute(args, today=as_of)
    assert run["status"] == "ok"
    assert run["audit"]["months"] == {
        "2026-10": {"source": {"roots": 2, "details": 1}, "tier": "cold", "copies": 0},
    }
    assert run["history"]["totals"]["workflow"]["protected_versions"] == 2
    assert run["results"] == {"2026-10": "created"}
    assert (await audit_retention.execute(args, today=as_of))["results"] == {"2026-10": "verified"}
    status = await audit_retention.execute(audit_retention.parse_args([*scope, "--action", "status"]))
    assert status["months"]["2026-10"]["current"] == export["sha256"]

    # Management reads live tenant totals, then the worker consumes exactly one queued request.
    from scripts.retention_worker import Worker
    from app.services.operations_channel import channel
    ops = tmp_path / "operations"
    directory = ops / f"tenant-{tid}"
    directory.mkdir(parents=True, mode=0o700)
    with channel(ops, tid) as link:
        link.write("policy.json", json.loads(policy.read_text()))
    monkeypatch.setattr(settings, "AUDIT_OPERATIONS_DIR", str(ops))
    args.policy = directory / "policy.json"

    async def run_job(args, *, policy):
        return await audit_retention.execute(args, today=as_of, policy=policy)

    watcher = Worker(args, ops, run_job)
    await watcher.poll()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        prefix = "/database-operations"
        res = await client.get(prefix)
        assert res.status_code == 200, res.text
        overview = res.json()
        data = overview["inventory"]
        assert data["audit_count"] == 3 and data["audit_bytes"] == len("synthetic-keyword".encode())
        assert data["months"][0]["details"] == 1
        assert data["history"]["totals"]["workflow"]["protected_versions"] == 2
        assert "synthetic-keyword" not in res.text and export["sha256"] not in res.text
        control = overview["control"]
        assert control["online"] and control["worker"]["months"]["2026-10"]["copies"] == 1
        request = await client.post(prefix + "/requests", json={"revision": control["revision"]})
        assert request.status_code == 202, request.text
        receipt = request.json()["pending"]["id"]
        await watcher.poll()
        result = (await client.get(prefix + "/status")).json()
        assert result["pending"] is None and result["worker"]["request_id"] == receipt
        assert result["worker"]["status"] == "ok"
        assert result["worker"]["results"]["2026-10"] == "verified"
        rule = dict(enabled=False, hot_months=3, review_after_months=36, batch_months=1,
                    hold_months=["2026-10"], revision=control["revision"])
        updated = await client.put(prefix + "/policy", json=rule)
        assert updated.status_code == 200 and updated.json()["revision"] != control["revision"]
        assert (await client.put(prefix + "/policy", json=rule)).status_code == 409
        assert (await client.get(prefix)).json()["inventory"]["months"][-1]["tier"] == "held"
