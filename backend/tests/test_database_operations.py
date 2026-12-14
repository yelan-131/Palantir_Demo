"""Exercise the admin API with a private temporary exchange and a mock audit transaction."""
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api import admin, database_operations
from app.api.deps import get_current_user, get_db
from app.config import settings
from app.services.operations_channel import channel

pytestmark = pytest.mark.asyncio
posix = pytest.mark.skipif(os.name != "posix", reason="Managed exchange requires POSIX locks")
BASE = "/admin/database-operations"
POLICY = dict(enabled=True, hot_months=3, review_after_months=36, batch_months=2, hold_months=[])
GUARD = {"revision": "0" * 64}


def _write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)


def _receipt(**changes):
    now = datetime.now(timezone.utc).isoformat()
    report = dict(tenant_id=3, heartbeat_at=now, interval_hours=24, status="ok", started_at=now,
                  finished_at=now, request_id=None, results={"2023-01": "created"},
                  months={"2023-01": dict(copies=1, bytes=340, invalid=0, checked_at=now, outcome="created")})
    return {**report, **changes}


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    root.chmod(0o700)
    directory = root / "tenant-3"
    directory.mkdir(mode=0o700)
    policy, report, request = (directory / name for name in ("policy.json", "report.json", "request.json"))
    _write(policy, dict(POLICY, version=1, tenant_id=3))
    _write(report, _receipt())
    monkeypatch.setattr(settings, "AUDIT_OPERATIONS_DIR", str(root))
    app = FastAPI()
    app.include_router(admin.router, prefix="/admin")
    user = {"tenant_id": 3, "uid": 71, "is_admin": True}
    db = SimpleNamespace(add=Mock(), commit=AsyncMock(), rollback=AsyncMock())
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def state():
            response = await client.get(BASE + "/status")
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            return response.json()

        yield SimpleNamespace(client=client, app=app, user=user, db=db, policy=policy, request=request,
                              report=report, root=root, directory=directory, state=state)


async def test_admin_and_tenant_context_required_for_every_operation(api):
    calls = [("GET", "", None), ("GET", "/status", None), ("PUT", "/policy", {**POLICY, **GUARD}),
             ("POST", "/requests", GUARD), ("POST", "/requests/cancel", dict(GUARD, request_id="0" * 32))]
    for identity in ({"uid": 71, "tenant_id": 3, "is_admin": False}, {"uid": 71, "is_admin": True}):
        api.user.clear()
        api.user.update(identity)
        for method, suffix, payload in calls:
            response = await api.client.request(method, BASE + suffix, json=payload)
            assert response.status_code == 403
    api.user.update(tenant_id=3, uid=None)
    assert (await api.client.post(BASE + "/requests", json=GUARD)).status_code == 403
    del api.app.dependency_overrides[get_current_user]
    assert (await api.client.get(BASE + "/status")).status_code == 401
    api.db.add.assert_not_called()


async def test_preview_uses_authenticated_tenant_and_refuses_mutation(api, monkeypatch):
    monkeypatch.setattr(settings, "AUDIT_OPERATIONS_DIR", "")
    context = AsyncMock()
    engine = SimpleNamespace(connect=Mock(return_value=context))
    monkeypatch.setattr(database_operations, "database", SimpleNamespace(_engine=engine))
    collect = AsyncMock(return_value={"audit_count": 7})
    monkeypatch.setattr(database_operations, "collect_inventory", collect)
    response = await api.client.get(BASE + "?tenant_id=1")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    data = response.json()
    state = data["control"]
    assert data["tenant_id"] == state["policy"]["tenant_id"] == 3
    assert data["inventory"]["audit_count"] == 7
    assert collect.await_args.args[1] == collect.await_args.args[2].tenant_id == 3
    assert state["mode"] == "preview" and not state["policy"]["enabled"]
    assert state["worker"] is None and state["revision"] is None
    assert (await api.client.put(BASE + "/policy", json={**GUARD, **POLICY})).status_code == 409
    assert (await api.client.post(BASE + "/requests", json=GUARD)).status_code == 409
    api.db.add.assert_not_called()
    collect.side_effect = RuntimeError("private-error")
    failed = await api.client.get(BASE)
    assert failed.status_code == 503 and "private-error" not in failed.text


@posix
async def test_policy_strict_validation_optimistic_revision_and_audit(api):
    state = await api.state()
    assert state["mode"] == "managed" and state["online"]
    body = dict(POLICY, revision=state["revision"], hot_months=4, hold_months=["2024-12"])
    for invalid in ({"tenant_id": 2}, {"version": 1}, {"hot_months": True}, {"enabled": "false"},
                    {"hot_months": 0}, {"review_after_months": 4}, {"batch_months": 25},
                    {"hold_months": ["2023-13"]}, {"hold_months": ["2024-03"] * 2}):
        assert (await api.client.put(BASE + "/policy", json={**body, **invalid})).status_code == 422
    api.db.add.assert_not_called()
    with channel(api.root, 3):
        assert (await api.client.put(BASE + "/policy", json=body)).status_code == 409
    saved = await api.client.put(BASE + "/policy", json=body)
    assert saved.status_code == 200 and saved.json()["revision"] != state["revision"]
    expected = dict(POLICY, version=1, tenant_id=3, hot_months=4, hold_months=["2024-12"])
    assert saved.json()["policy"] == json.loads(api.policy.read_text()) == expected
    assert not api.policy.stat().st_mode & 0o077
    stale = await api.client.put(BASE + "/policy", json=dict(body, hot_months=5))
    assert stale.status_code == 409 and (await api.state())["policy"] == expected
    assert (await api.client.post(BASE + "/requests", json={"revision": state["revision"]})).status_code == 409
    api.db.commit.assert_awaited_once()
    log = api.db.add.call_args.args[0]
    assert (log.tenant_id, log.user_id, log.action, log.resource_type) == (3, 71, "request_policy_change", "audit_retention")
    assert json.loads(log.old_values) == state["policy"] and json.loads(log.new_values) == expected


@posix
async def test_offline_running_and_disabled_workers_cannot_accept_runs(api):
    guard = {"revision": (await api.state())["revision"]}
    api.report.unlink()
    assert not (await api.state())["online"]
    assert (await api.client.post(BASE + "/requests", json=guard)).status_code == 409
    for age in (-600, 600):
        stamp = datetime.now(timezone.utc) - timedelta(seconds=age)
        _write(api.report, _receipt(heartbeat_at=stamp.isoformat()))
        assert not (await api.state())["online"]
        assert (await api.client.post(BASE + "/requests", json=guard)).status_code == 409
    _write(api.report, _receipt(status="running", finished_at=None))
    assert (await api.client.put(BASE + "/policy", json={**POLICY, **guard})).status_code == 409
    assert (await api.client.post(BASE + "/requests", json=guard)).status_code == 409
    _write(api.report, _receipt(status="disabled"))
    _write(api.policy, dict(POLICY, version=1, tenant_id=3, enabled=False))
    guard = {"revision": (await api.state())["revision"]}
    assert (await api.client.post(BASE + "/requests", json=guard)).status_code == 409
    assert not api.request.exists()
    api.db.add.assert_not_called()


@posix
async def test_enqueue_and_cancel_only_matching_unprocessed_request(api):
    guard = {"revision": (await api.state())["revision"]}
    response = await api.client.post(BASE + "/requests", json=guard)
    assert response.status_code == 202
    pending = response.json()["pending"]
    assert set(pending) == {"id", "requested_at"}
    request = json.loads(api.request.read_text())
    assert request["revision"] == guard["revision"] and request["id"] == pending["id"]
    assert not api.request.stat().st_mode & 0o077
    assert (await api.client.post(BASE + "/requests", json=guard)).status_code == 409
    assert (await api.client.put(BASE + "/policy", json={**POLICY, **guard})).status_code == 409
    cancel = BASE + "/requests/cancel"
    assert (await api.client.post(cancel, json=dict(guard, request_id="0" * 32))).status_code == 409
    assert (await api.state())["pending"] == pending
    body = dict(guard, request_id=pending["id"])
    response = await api.client.post(cancel, json=body)
    assert response.status_code == 200 and response.json()["pending"] is None
    assert not api.request.exists()
    assert (await api.client.post(cancel, json=body)).status_code == 409
    logs = [call.args[0] for call in api.db.add.call_args_list]
    assert [log.action for log in logs] == ["request_archive", "cancel_archive"]
    assert all(json.loads(log.new_values) == {"request_id": pending["id"]} for log in logs)


@posix
async def test_untrusted_exchange_contents_and_wrong_tenant_are_not_exposed(api):
    guard = {"revision": (await api.state())["revision"]}
    for invalid in (_receipt(tenant_id=2), _receipt(secret="private-value"),
                    _receipt(results={"2023-01": "private-value"}),
                    _receipt(months={"2023-01": {"copies": 1, "path": "private-value"}})):
        _write(api.report, invalid)
        state = await api.state()
        assert state["mode"] == "unavailable" and state["worker"] is None
        assert "private-value" not in json.dumps(state)
        refused = await api.client.post(BASE + "/requests", json=guard)
        assert refused.status_code == 503
        assert "private-value" not in refused.text and str(api.root) not in refused.text
    _write(api.report, _receipt())
    _write(api.policy, dict(POLICY, version=1, tenant_id=2, hot_months=5))
    state = await api.state()
    assert state["mode"] == "unavailable" and state["policy"]["tenant_id"] == 3
    assert state["policy"]["hot_months"] != 5
    assert (await api.client.put(BASE + "/policy", json={**POLICY, **guard})).status_code == 503
    api.db.add.assert_not_called()


@posix
async def test_unsafe_directory_regular_file_and_symlink_are_rejected(api):
    guard = {"revision": (await api.state())["revision"]}
    api.directory.chmod(0o755)
    assert (await api.state())["mode"] == "unavailable"
    api.directory.chmod(0o700)
    api.policy.chmod(0o644)
    assert (await api.state())["mode"] == "unavailable"
    api.policy.chmod(0o600)
    target = api.root / "separate.json"
    api.policy.rename(target)
    original = target.read_bytes()
    api.policy.symlink_to(target)
    assert (await api.state())["mode"] == "unavailable"
    assert (await api.client.put(BASE + "/policy", json={**guard, **POLICY})).status_code == 503
    assert target.read_bytes() == original
    api.db.add.assert_not_called()


@posix
async def test_failed_audit_transaction_never_publishes_or_cancels(api):
    guard = {"revision": (await api.state())["revision"]}
    original = api.policy.read_bytes()
    api.db.commit.side_effect = RuntimeError("private-audit-error")
    change = await api.client.put(BASE + "/policy", json=dict(POLICY, **guard, hot_months=7))
    assert change.status_code == 503 and "private-audit-error" not in change.text
    assert api.policy.read_bytes() == original
    assert (await api.client.post(BASE + "/requests", json=guard)).status_code == 503
    assert not api.request.exists()
    _write(api.request, dict(guard, id="a" * 32, requested_at=datetime.now(timezone.utc).isoformat()))
    before = api.request.read_bytes()
    cancel = await api.client.post(BASE + "/requests/cancel", json=dict(guard, request_id="a" * 32))
    assert cancel.status_code == 503 and api.request.read_bytes() == before
    assert api.db.rollback.await_count == 3


@posix
async def test_receipt_before_acknowledgement_cannot_be_cancelled(api):
    guard = {"revision": (await api.state())["revision"]}
    rid = "7" * 32
    _write(api.request, dict(guard, id=rid, requested_at=datetime.now(timezone.utc).isoformat()))
    _write(api.report, _receipt(request_id=rid))
    state = await api.state()
    assert not state["pending"] and state["worker"]["status"] == "ok"
    response = await api.client.post(BASE + "/requests/cancel", json=dict(guard, request_id=rid))
    assert response.status_code == 409 and api.request.exists()
    api.db.add.assert_not_called()


@posix
async def test_exchange_never_accepts_a_nested_cold_tree_and_bootstrap_preserves_policy(api):
    from scripts.init_operations import initialise
    from app.services.operations_channel import ChannelError

    original = api.policy.read_bytes()
    initialise(api.root, 3)
    assert api.policy.read_bytes() == original
    (api.directory / "cold").mkdir()
    assert (await api.state())["mode"] == "unavailable"
    with pytest.raises(ChannelError):
        initialise(api.root, 3)
    initialise(api.root, 4)
    with channel(api.root, 4) as link:
        assert link.read("policy.json") == dict(POLICY, version=1, enabled=False, tenant_id=4)


@posix
async def test_empty_bootstrap_resumes_but_hidden_subdirectories_and_aliases_are_rejected(api):
    from scripts.init_operations import initialise, initialise_volumes
    from app.services.operations_channel import ChannelError

    folder = api.root / "tenant-8"
    folder.mkdir(mode=0o700)
    initialise(api.root, 8)
    with channel(api.root, 8) as link:
        assert link.read("policy.json")["enabled"] is False
    (folder / ".channel-cold").mkdir()
    with pytest.raises(ChannelError):
        initialise(api.root, 8)
    with pytest.raises(ValueError):
        initialise_volumes(api.root, api.root, 3, 65534)


@posix
async def test_bootstrap_requires_recovery_when_any_previous_state_remains(api, monkeypatch):
    from scripts import init_operations

    for tenant, name in ((11, ".channel-old"), (12, ".watch.lock")):
        folder = api.root / f"tenant-{tenant}"
        folder.mkdir(mode=0o700)
        (folder / name).touch()
        with pytest.raises(ValueError, match="Restore"):
            init_operations.initialise(api.root, tenant)
        assert not (folder / "policy.json").exists()

    cold = api.root / "cold"
    private = cold / "private"
    private.mkdir(mode=0o700, parents=True)
    (private / "old.mfa").write_bytes(b"synthetic")
    # Simulate a provisioned non-root worker UID on root and unprivileged test hosts.
    uid = os.geteuid() or 65534
    original = type(private).lstat

    def owned(path):
        info = original(path)
        return SimpleNamespace(st_mode=info.st_mode, st_uid=uid) if path == private else info

    monkeypatch.setattr(type(private), "lstat", owned)
    monkeypatch.setattr(init_operations.os, "getegid", lambda: 65534)
    control = api.root / "exchange"
    control.mkdir()
    with pytest.raises(ValueError, match="Restore"):
        init_operations.initialise_volumes(control, cold, 13, uid)
    assert not (control / "tenant-13" / "policy.json").exists()
    assert (private / "old.mfa").read_bytes() == b"synthetic"


@posix
async def test_bootstrap_rejects_old_control_volume_before_creating_any_files(api, monkeypatch):
    from scripts.init_operations import initialise_volumes

    root, cold = api.root / "exchange", api.root / "cold"
    cold.mkdir()
    old = root / "tenant-13.old"
    old.mkdir(parents=True)
    (old / "policy.json").write_bytes(b"old-policy")
    monkeypatch.setattr(os, "getegid", lambda: 65534)
    with pytest.raises(ValueError, match="Unexpected contents"):
        initialise_volumes(root, cold, 13, 65534)
    assert not (root / "tenant-13").exists() and not list(cold.iterdir())
    assert (old / "policy.json").read_bytes() == b"old-policy"
