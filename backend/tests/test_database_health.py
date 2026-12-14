"""Platform-only health and backup controls. No live connection or client programs."""
from datetime import timedelta
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import admin, database_health
from app.api.deps import get_current_user, get_db
from app.config import settings
from app.services.operations_channel import channel, worker_lease
from app.services import monitor_runner
from scripts import backup_worker as worker, database_disk as disk


pytestmark = pytest.mark.asyncio
CREATE = dict(action="create", revision="a" * 32)
COPY = "b" * 32
DATABASE = "recovery_" + "c" * 32


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(admin.router, prefix="/admin")
    user = dict(tenant_id=1, uid=71, is_admin=True)
    db = SimpleNamespace(add=Mock(), commit=AsyncMock(), rollback=AsyncMock())
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.exec_driver_sql("CREATE TABLE probe (id INTEGER)")
    pool = Mock()
    pool.checkedin.return_value, pool.checkedout.return_value, pool.overflow.return_value = 1, 3, -1
    database = SimpleNamespace(DB_TYPE="postgresql", _engine=SimpleNamespace(pool=pool),
                               POOL_SIZE=5, POOL_OVERFLOW=5, AsyncSessionLocal=async_sessionmaker(engine))
    monkeypatch.setattr(database_health, "database", database)
    probe = AsyncMock(return_value={"locks": None})
    monkeypatch.setattr(database_health, "collect_postgres_health", probe)
    root = tmp_path.resolve()
    control, metrics, vault = root / "control", root / "metrics", root / "private"
    for directory in (control, metrics, vault, control / "tenant-1", metrics / "tenant-1"):
        directory.mkdir(mode=0o700)
    monkeypatch.setattr(settings, "DATABASE_MONITOR_DIR", str(root / "monitor"))
    monkeypatch.setattr(settings, "DATABASE_BACKUP_DIR", str(control))
    monkeypatch.setattr(settings, "DATABASE_DISK_DIR", str(metrics))
    monkeypatch.setattr(settings, "AUDIT_OPERATIONS_DIR", "")
    monkeypatch.setattr(settings, "DATABASE_SLOW_MS", 321)
    url = "http://test/admin/database-operations/"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=url) as client:
            yield SimpleNamespace(app=app, user=user, db=db, client=client, database=database,
                                  probe=probe, control=control, metrics=metrics, vault=vault)
    finally:
        await engine.dispose()


@pytest.fixture
def queue(api, monkeypatch):
    if os.name != "posix":
        pytest.skip("Local backup controls require POSIX locks")
    io = SimpleNamespace(create=Mock(return_value=None), verify=Mock(return_value=None),
                         restore=Mock(return_value=dict(database=DATABASE, tables=17)))
    monkeypatch.setattr(worker, "database_backup", io)
    with worker_lease(api.control, 1):
        worker.cycle(api.control, api.vault)
        yield io


def store(directory, data, name="report.json"):
    with channel(directory, 1) as link:
        link.write(name, data)


async def state(api):
    response = await api.client.get("backups")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return response.json()


async def test_platform_admin_required_for_all_diagnostics(api):
    for identity in (dict(tenant_id=2, is_admin=True), dict(tenant_id=1, is_admin=False),
                     dict(is_admin=True), None):
        if identity:
            api.user.clear()
            api.user.update(uid=71, **identity)
        else:
            del api.app.dependency_overrides[get_current_user]
        for method, path, body in (("GET", "health", None), ("GET", "diagnostics", None), ("GET", "backups", None),
                                   ("GET", "monitor", None), ("PUT", "backups/plan", PLAN),
                                   ("POST", "backups", CREATE)):
            response = await api.client.request(method, path + "?tenant_id=1", json=body)
            assert response.status_code == (403 if identity else 401)
    api.probe.assert_not_called()
    api.db.add.assert_not_called()


async def test_sqlite_reports_main_file_only_and_disables_backup(api):
    api.database.DB_TYPE = "sqlite"
    response = await api.client.get("health")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["engine"] == "sqlite" and data["storage"]["database_bytes"] > 0
    assert all(data[k] is None for k in ("disk", "pool", "slow", "locks", "connections", "statements", "indexes"))
    assert (await state(api))["mode"] == "disabled"
    assert (await api.client.post("backups", json=CREATE)).status_code == 409
    api.probe.assert_not_called()
    api.db.add.assert_not_called()


@pytest.mark.skipif(os.name != "posix", reason="Local samples require POSIX locks")
async def test_pool_and_fresh_disk_only(api, monkeypatch):
    with pytest.raises(RuntimeError):
        disk.sample(api.vault, api.metrics)
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "ismount", lambda path: path == api.vault)
        fs = SimpleNamespace(f_blocks=100, f_bfree=20, f_bavail=17, f_frsize=4096)
        patch.setattr(os, "statvfs", lambda path: fs)
        disk.sample(api.vault, api.metrics)
    response = await api.client.get("health")
    data = response.json()
    assert data["pool"] == dict(size=5, capacity=10, checked_out=3, idle=1, overflow=0)
    assert data["slow_ms"] == api.probe.await_args.args[1] == 321
    fresh = data["disk"]
    assert [fresh[k] for k in ("total_bytes", "used_bytes", "available_bytes")] == [409600, 327680, 69632]
    for delta in (-600, 600):
        store(api.metrics, dict(fresh, sampled_at=(worker.now() + timedelta(seconds=delta)).isoformat()))
        assert (await api.client.get("health")).json()["disk"] is None
    for changes in ({"used_bytes": 409600}, {"path": "private"}):
        store(api.metrics, {**fresh, **changes})
        assert disk.read_disk(api.metrics) is None
    api.probe.side_effect = RuntimeError("private connection")
    response = await api.client.get("health")
    assert response.status_code == 503 and "private connection" not in response.text


async def test_invalid_commands_and_untrusted_reports(api, queue, monkeypatch):
    report = (await state(api))["report"]
    body = dict(CREATE, revision=report["revision"])
    for change in (dict(action="delete"), dict(action="drill"), dict(backup_id=COPY),
                   dict(action="restore", backup_id="../db"), dict(tenant_id=1),
                   dict(action="restore", backup_id=COPY, target="postgres"), dict(path="/tmp")):
        assert (await api.client.post("backups", json={**body, **change})).status_code == 422
    for change in (dict(revision="d" * 32), dict(action="verify", backup_id=COPY)):
        assert (await api.client.post("backups", json={**body, **change})).status_code == 409
    with channel(api.control, 1):
        assert (await api.client.post("backups", json=body)).status_code == 409
    for delta in (-600, 600):
        store(api.control, dict(report, heartbeat_at=(worker.now() + timedelta(seconds=delta)).isoformat()))
        assert not (await state(api))["online"]
        assert (await api.client.post("backups", json=body)).status_code == 409
    store(api.control, dict(report, secret="private data"))
    assert (await state(api))["mode"] == "unavailable"
    rejected = await api.client.post("backups", json=body)
    assert rejected.status_code == 503 and "private data" not in rejected.text
    monkeypatch.setattr(settings, "AUDIT_OPERATIONS_DIR", str(api.control))
    store(api.control, report)
    assert (await state(api))["mode"] == "unavailable"
    api.db.add.assert_not_called()


async def test_audit_commit_required_before_publication(api, queue):
    body = dict(CREATE, revision=(await state(api))["report"]["revision"])
    api.db.commit.side_effect = RuntimeError("private connection")
    failure = await api.client.post("backups", json=body)
    assert failure.status_code == 503 and "private connection" not in failure.text
    api.db.rollback.assert_awaited_once()
    assert (await state(api))["pending"] is None


@pytest.mark.parametrize("action", ["create", "verify", "drill", "restore"])
async def test_job_receipt_audit_and_duplicate_rejection(api, queue, action):
    path = api.vault / f"{COPY}.dump.enc"
    path.write_bytes(b"dummy")
    path.chmod(0o600)
    worker.cycle(api.control, api.vault)
    report = (await state(api))["report"]
    assert report["total"] == 1 and report["total_bytes"] == 5
    body = dict(action=action, revision=report["revision"])
    if action != "create":
        body["backup_id"] = COPY
    result = await api.client.post("backups", json=body)
    assert result.status_code == 202 and result.headers["cache-control"] == "no-store"
    request_id = result.json()["pending"]["id"]
    assert (await api.client.post("backups", json=body)).status_code == 409
    worker.cycle(api.control, api.vault)
    updated = await state(api)
    job = updated["report"]["history"][0]
    assert updated["pending"] is None and job["id"] == request_id and job["status"] == "ok"
    assert job["finished_at"] and job["backup_id"] == body.get("backup_id", request_id)
    if action == "create":
        queue.create.assert_called_once_with(api.vault, request_id)
    elif action == "verify":
        queue.verify.assert_called_once_with(api.vault, COPY)
    else:
        queue.restore.assert_called_once_with(api.vault, COPY, drill=action == "drill")
        assert job["tables"] == 17 and job["database"] == (DATABASE if action == "restore" else None)
    assert (await api.client.post("backups", json=body)).status_code == 409
    api.db.commit.assert_awaited_once()
    audit = api.db.add.call_args.args[0]
    assert (audit.tenant_id, audit.user_id, audit.resource_type, audit.action) == (1, 71, "database_backup", "backup_" + action)
    assert json.loads(audit.new_values) == dict(request_id=request_id, backup_id=job["backup_id"])


@pytest.mark.parametrize("outcome", ["expired", "interrupted", "failed"])
async def test_worker_never_replays_expired_claimed_or_failed_requests(api, queue, outcome):
    body = dict(CREATE, revision=(await state(api))["report"]["revision"])
    pending = (await api.client.post("backups", json=body)).json()["pending"]
    if outcome == "expired":
        pending["requested_at"] = (worker.now() - timedelta(minutes=10)).isoformat()
        store(api.control, pending, "request.json")
    elif outcome == "interrupted":
        claimed = worker.claim(api.control, api.vault)
        assert claimed.running
        assert (await api.client.post("backups", json=dict(body, revision=claimed.revision))).status_code == 409
        # Simulate a crash between persisting the claim and unlinking the request.
        store(api.control, pending, "request.json")
    else:
        queue.create.side_effect = RuntimeError("private path")
    worker.cycle(api.control, api.vault)
    store(api.control, pending, "request.json")
    worker.cycle(api.control, api.vault)
    data = await state(api)
    assert "private path" not in json.dumps(data) and data["pending"] is None
    jobs = data["report"]["history"]
    assert len(jobs) == 1 and jobs[0]["status"] == outcome and jobs[0]["finished_at"]
    assert queue.create.call_count == (1 if outcome == "failed" else 0)


async def test_older_copy_is_addressable_by_exact_id_and_worker_checks_presence(api, queue):
    for n in range(101):
        path = api.vault / f"{n:032x}.dump.enc"
        path.write_bytes(b"test")
        path.chmod(0o600)
        os.utime(path, (1_700_000_000 + n,) * 2)
    worker.cycle(api.control, api.vault)
    report = (await state(api))["report"]
    oldest = "0" * 32
    assert report["total"] == 101 and len(report["copies"]) == 100
    assert oldest not in {c["id"] for c in report["copies"]}
    for action, target in [("verify", oldest), ("restore", oldest), ("restore", "f" * 32)]:
        body = dict(action=action, backup_id=target, revision=report["revision"])
        assert (await api.client.post("backups", json=body)).status_code == 202
        worker.cycle(api.control, api.vault)
        report = (await state(api))["report"]
        assert report["history"][0]["status"] == ("ok" if target == oldest else "expired")
    queue.verify.assert_called_once_with(api.vault, oldest)
    queue.restore.assert_called_once_with(api.vault, oldest, drill=False)


PLAN = dict(enabled=True, time="02:00", retention_days=30, keep_latest=7, replicate=False,
            prune=False, revision="0" * 32)


async def test_new_plan_guard_audit_and_queue_lock(api, queue):
    report = (await state(api))["report"]
    assert report["automation"] and not report["plan"]["enabled"] and not report["remote_enabled"]
    body = dict(PLAN, revision=report["revision"])
    for patch in ({"prune": True}, {"time": "25:00"}, {"time": "3:00"}, {"enabled": 1},
                  {"keep_latest": 1}, {"retention_days": 0}, {"path": "/other"}, {"updated_at": None}):
        assert (await api.client.put("backups/plan", json={**body, **patch})).status_code == 422
    assert (await api.client.put("backups/plan", json=dict(body, replicate=True))).status_code == 409
    assert (await api.client.post("backups", json=dict(action="catalog", revision=body["revision"]))).status_code == 409
    api.db.add.assert_not_called()
    api.db.commit.side_effect = RuntimeError("private")
    assert (await api.client.put("backups/plan", json=body)).status_code == 503
    assert (await state(api))["report"] == report
    api.db.commit.side_effect = None
    updated = await api.client.put("backups/plan", json=body)
    assert updated.status_code == 200
    report = updated.json()["report"]
    assert report["plan"]["enabled"] and report["next_at"] and report["revision"] != body["revision"]
    audit = api.db.add.call_args.args[0]
    assert audit.action == "backup_plan" and json.loads(audit.old_values)["enabled"] is False
    assert (await api.client.put("backups/plan", json=body)).status_code == 409
    assert (await api.client.post("backups", json=dict(CREATE, revision=report["revision"]))).status_code == 202
    assert (await api.client.put("backups/plan", json=dict(body, revision=report["revision"]))).status_code == 409


@pytest.mark.parametrize("failure", [False, True])
async def test_schedule_watermark_remote_failure_and_no_replay(api, queue, monkeypatch, failure):
    report = (await state(api))["report"]
    stamp = worker.now()
    local = stamp + timedelta(hours=8)
    report["plan"] = dict(PLAN, enabled=True, time=local.strftime("%H:%M"), replicate=True, prune=True)
    del report["plan"]["revision"]
    report["plan"]["updated_at"] = (stamp - timedelta(days=1)).isoformat()
    store(api.control, report)
    mark, prune = Mock(), Mock(return_value=2)
    monkeypatch.setattr(worker.backup_rules, "mark_automatic", mark)
    monkeypatch.setattr(worker.backup_rules, "prune", prune)
    monkeypatch.setattr(worker, "now", lambda: stamp)
    remote = Mock()
    remote.configured.return_value = True
    remote.catalog.return_value = []
    if failure:
        remote.replicate.side_effect = RuntimeError("private")
    monkeypatch.setattr(worker, "backup_remote", remote)
    worker.cycle(api.control, api.vault)
    worker.cycle(api.control, api.vault)
    received = (await state(api))["report"]
    job = received["history"][0]
    assert job["scheduled"] and job["local_ready"] and received["last_slot"] == local.date().isoformat()
    assert job["status"] == ("partial" if failure else "ok")
    assert job["replicated"] is not failure and received["remote_error"] is failure
    assert job["pruned"] == (0 if failure else 2)
    assert "private" not in json.dumps(received)
    assert prune.call_count == (0 if failure else 1)
    queue.create.assert_called_once()
    mark.assert_called_once()
    remote.replicate.assert_called_once()


async def test_catalog_and_repatriation_require_configured_worker(api, queue, monkeypatch):
    remote = Mock()
    remote.configured.return_value = True
    remote.catalog.return_value = [dict(id=COPY, created_at=worker.now(), size=16)]
    monkeypatch.setattr(worker, "backup_remote", remote)
    worker.cycle(api.control, api.vault)
    for action in ("catalog", "fetch"):
        body = dict(action=action, revision=(await state(api))["report"]["revision"])
        if action == "fetch":
            body["backup_id"] = COPY
        assert (await api.client.post("backups", json=body)).status_code == 202
        worker.cycle(api.control, api.vault)
        report = (await state(api))["report"]
        assert report["remote_copies"][0]["id"] == COPY and report["history"][0]["status"] == "ok"
    remote.fetch.assert_called_once_with(api.vault, COPY)
    queue.restore.assert_not_called()


@pytest.mark.skipif(os.name != "posix", reason="Monitor lease uses POSIX locks")
async def test_monitor_leader_sample_error_and_private_fallback(api, monkeypatch):
    assert (await api.client.get("monitor?hours=12")).status_code == 422
    root = monitor_runner.monitor_dir()
    with monitor_runner._leader(root), pytest.raises(BlockingIOError):
        with monitor_runner._leader(root):
            pass
    monkeypatch.setattr(monitor_runner, "snapshot", AsyncMock(side_effect=RuntimeError("private query")))
    await monitor_runner.tick(root)
    response = await api.client.get("monitor?hours=1")
    data = response.json()
    assert data["online"] and data["sample_count"] == 1 and len(data["points"]) == 60
    assert response.headers["cache-control"] == "no-store" and "private query" not in response.text
    monkeypatch.setattr(settings, "DATABASE_MONITOR_DIR", str(api.control))
    assert (await api.client.get("monitor")).status_code == 503
    monkeypatch.setattr(settings, "DATABASE_MONITOR_DIR", "")
    assert (await api.client.get("monitor")).json() == {"mode": "disabled"}


@pytest.mark.parametrize("before", [0, 10])
async def test_busy_manual_job_crosses_china_midnight_without_losing_slot(api, queue, monkeypatch, before):
    due = worker.now().replace(hour=15, minute=59, second=0, microsecond=0)
    start = due - timedelta(seconds=before)
    clock = [start]
    monkeypatch.setattr(worker, "now", lambda: clock[0])
    (api.vault / f"{COPY}.dump.enc").write_bytes(b"test")
    (api.vault / f"{COPY}.dump.enc").chmod(0o600)
    worker.cycle(api.control, api.vault)
    report = (await state(api))["report"]
    report["plan"].update(enabled=True, time="23:59", updated_at=(due - timedelta(days=1)).isoformat())
    store(api.control, report)
    store(api.control, dict(action="verify", requested_at=start.isoformat(), id="e" * 32, backup_id=COPY,
                            revision=report["revision"]), "request.json")
    queue.verify.side_effect = lambda *_: clock.__setitem__(0, due + timedelta(seconds=70))
    worker.cycle(api.control, api.vault)
    assert (await state(api))["report"]["deferred_slot"] == due.date().isoformat()
    claimed = worker.claim(api.control, api.vault)
    assert claimed.history[0].scheduled and claimed.last_slot == due.date().isoformat()
    assert claimed.deferred_slot is None
    worker.cycle(api.control, api.vault)
    receipt = (await state(api))["report"]
    assert len(receipt["history"]) == 2 and receipt["history"][0]["status"] == "interrupted"
    assert receipt["last_slot"] == due.date().isoformat()
    queue.verify.assert_called_once()
    queue.create.assert_not_called()


async def test_catalog_and_preview_recover_independently_without_scheduled_job(api, queue, monkeypatch):
    from app.services.database_monitor import record, overview
    from app.services.backup_control import Report

    root = monitor_runner.monitor_dir()
    remote = Mock()
    remote.configured.return_value = True
    remote.catalog.side_effect = RuntimeError("private")
    monkeypatch.setattr(worker, "backup_remote", remote)
    preview = Mock(side_effect=RuntimeError("private"))
    monkeypatch.setattr(worker.backup_rules, "candidates", preview)

    async def catalog():
        report = (await state(api))["report"]
        request = dict(action="catalog", revision=report["revision"])
        assert (await api.client.post("backups", json=request)).status_code == 202
        worker.cycle(api.control, api.vault)
        return await state(api)

    worker.cycle(api.control, api.vault)
    failed = await catalog()
    assert failed["report"]["remote_error"] and failed["report"]["prune_error"]
    stamp = worker.now()
    record(root, {"backup": failed, "pool": {"checked_out": 1, "capacity": 5}}, stamp)
    remote.catalog.side_effect = None
    remote.catalog.return_value = []
    preview.side_effect = None
    preview.return_value = []
    healthy = await catalog()
    assert not healthy["report"]["remote_error"] and not healthy["report"]["prune_error"]
    for step in (1, 2):
        end = stamp + timedelta(minutes=step)
        record(root, {"backup": healthy, "pool": {"checked_out": 1, "capacity": 5}}, end)
    data = overview(root, 1, end)
    assert not data["active"] and {item["code"] for item in data["history"]} == {"job", "prune", "remote"}
    result = Report.model_validate(healthy["report"])
    for code in ("replicate", "catalog", "preview", "prune"):
        worker._fault(result, code, True)
    worker._fault(result, "catalog", False)
    worker.preview(api.vault, result)
    assert result.remote_error and result.prune_error and result.faults == ["prune", "replicate"]


async def test_crash_before_first_heartbeat_keeps_previous_deadline(api, queue, monkeypatch):
    due = worker.now().replace(hour=15, minute=59, second=0, microsecond=0)
    clock = [due - timedelta(seconds=1)]
    monkeypatch.setattr(worker, "now", lambda: clock[0])
    report = (await state(api))["report"]
    report["plan"].update(enabled=True, time="23:59", updated_at=(due - timedelta(hours=2)).isoformat())
    store(api.control, report)
    store(api.control, dict(action="create", requested_at=clock[0].isoformat(), id="d" * 32,
                            revision=report["revision"]), "request.json")
    manual = worker.claim(api.control, api.vault)
    assert manual.next_at == due and not manual.history[0].scheduled and not manual.deferred_slot
    # Simulate the worker dying before the first heartbeat after the deadline.
    clock[0] = due + timedelta(seconds=65)
    scheduled = worker.claim(api.control, api.vault)
    assert scheduled.last_slot == due.date().isoformat() and scheduled.history[0].scheduled
    assert scheduled.history[1].status == "interrupted" and scheduled.next_at == due + timedelta(days=1)
    assert worker.claim(api.control, api.vault) is None
    assert len((await state(api))["report"]["history"]) == 2

async def test_diagnostics_and_delivery_are_private(api, monkeypatch):
    monkeypatch.setenv("DATABASE_WECOM_KEY", "private-key")
    monkeypatch.setattr(settings, "DATABASE_EXPECTED_STANDBYS", 2)
    handler = AsyncMock(return_value=dict(replication=None, statements=None, indexes=None))
    monkeypatch.setattr(database_health.sql_diagnostics, "diagnose", handler)
    result = await api.client.get("diagnostics")
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert result.json()["expected_standbys"] == 2 and result.json()["statements"] is None
    handler.side_effect = RuntimeError("private-key")
    result = await api.client.get("diagnostics")
    assert result.status_code == 503 and "private-key" not in result.text
    result = await api.client.get("monitor")
    assert result.json()["forecast"]["disk"]["status"] == "insufficient"
    assert result.json()["delivery"]["wecom"]["enabled"] and "private-key" not in result.text
    api.database.DB_TYPE = "sqlite"
    assert (await api.client.get("diagnostics")).json() == {"mode": "disabled"}


async def test_replication_counts_only_replaying_streams(api, monkeypatch):
    flags = monitor_runner.replication_flags
    state = dict(role="primary", read_only=False, full_visibility=True, streaming=2, replicas=[
        dict(state="streaming", lag_bytes=1), dict(state="streaming", lag_bytes=2**21)])
    assert not flags(None, 0, 1)
    assert flags(None, 1, 1) == {"visibility": True}
    assert flags(dict(state, read_only=True), 1, 1)["replication"]
    assert flags(dict(state, role="standby"), 1, 1)["replication"]
    assert flags(dict(state, full_visibility=False), 1, 1) == {"visibility": True}
    assert not flags(state, 1, 1)["replication"] and flags(state, 2, 1)["replication"]
    state["replicas"][1]["lag_bytes"] = None
    assert flags(state, 2, 1) == {"visibility": True}
    monkeypatch.setattr(settings, "DATABASE_EXPECTED_STANDBYS", 3)
    monkeypatch.setattr(monitor_runner, "database", api.database)
    monkeypatch.setattr(monitor_runner, "snapshot", AsyncMock(return_value={"slow": {"count": 2}}))
    monkeypatch.setattr(monitor_runner.sql_diagnostics, "replication", AsyncMock(return_value=state))
    save = Mock()
    monkeypatch.setattr(monitor_runner.database_monitor, "record", save)
    await monitor_runner.tick(monitor_runner.monitor_dir())
    assert save.call_args.args[1]["replication"] is True

async def test_replication_alert_checks_all_senders_even_when_display_is_capped(api, monkeypatch):
    from app.services import sql_diagnostics as diag, database_monitor as monitor

    root = monitor_runner.monitor_dir()
    now = worker.now()
    replicas = [dict(state="streaming", lag_bytes=128 << 20) for _ in range(17)]
    state = dict(role="primary", full_visibility=True, read_only=False, streaming=17, replicas=replicas)
    monkeypatch.setattr(diag, "_sample", AsyncMock(side_effect=lambda *args: {"replication": dict(state)}))
    assert len((await diag.diagnose(None))["replication"]["replicas"]) == 16
    for offset in range(4):
        if offset == 2:
            replicas[-1]["lag_bytes"] = 0
        flags = monitor_runner.replication_flags(await diag.replication(None), 1, 64)
        stamp = now + timedelta(minutes=offset)
        monitor.record(root, dict(flags, slow={"count": 0}), stamp)
        if offset == 1:
            assert [event["code"] for event in monitor.overview(root, 1, stamp)["active"]] == ["replication"]
    assert not monitor.overview(root, 1, stamp)["active"]
