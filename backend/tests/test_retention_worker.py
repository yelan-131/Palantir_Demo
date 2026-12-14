"""Managed archive watcher with a private channel and temporary signed catalogue."""
import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.operations_channel import ChannelError, channel, worker_lease
from scripts import audit_retention as job, retention_worker as worker
from scripts.retention_store import locked

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(os.name != "posix", reason="POSIX channel")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    root, cold = tmp_path.resolve() / "ops", tmp_path.resolve() / "cold"
    directory = root / "tenant-1"
    directory.mkdir(mode=0o700, parents=True)
    cold.mkdir(mode=0o700)
    monkeypatch.setenv("AUDIT_OPERATIONS_DIR", str(root))
    monkeypatch.setenv("AUDIT_ARCHIVE_KEY", os.urandom(32).hex())
    args = job.parse_args(["--action", "watch", "--apply", "--tenant-id", "1",
                           "--root", str(cold), "--policy", str(directory / "policy.json")])

    def configure(**updates):
        policy = dict(version=1, tenant_id=1, enabled=True, batch_months=2,
                      hot_months=1, review_after_months=12, hold_months=["2024-01"])
        with channel(root, 1) as link:
            link.write("policy.json", {**policy, **updates})

    def request(**updates):
        with channel(root, 1) as link:
            body = dict(id="a" * 32, revision=link.revision(), requested_at=worker._now())
            link.write("request.json", {**body, **updates})

    def read(name="report.json"):
        with channel(root, 1) as link:
            return link.read(name)

    configure()
    return SimpleNamespace(root=root, cold=cold, args=args, configure=configure, request=request, read=read)


async def test_claim_revision_snapshot_and_new_request_with_safe_month_totals(env, capsys):
    env.request()
    digest = "b" * 64

    async def run(args, *, policy):
        assert policy.hold_months == ("2024-01",)
        assert env.read()["status"] == "running" and env.read()["request_id"] == "a" * 32
        env.configure(hot_months=4)
        env.request(id="c" * 32)
        with locked(env.cold, 1, write=True) as store:
            store.data["months"] = {"2023-12": dict(
                copies={digest: 123}, current=digest, outcome="created", checked_at=worker._now(),
            )}
            store.save()
        return dict(status="ok", sensitive="no-export", results={"2023-12": "created"})

    client = worker.Worker(env.args, env.root, run)
    await client.poll()
    report = env.read()
    assert report["status"] == "ok" and report["results"] == {"2023-12": "created"}
    assert report["request_id"] == "a" * 32 and env.read("request.json")["id"] == "c" * 32
    month = report["months"]["2023-12"]
    assert month == dict(copies=1, bytes=123, outcome="created", checked_at=month["checked_at"], invalid=0)
    for text in (capsys.readouterr().out, json.dumps(report)):
        for secret in (digest, "no-export", str(env.cold), os.environ["AUDIT_ARCHIVE_KEY"]):
            assert secret not in text


@pytest.mark.parametrize("change, expected", [
    ({"enabled": False}, "disabled"), ({"tenant_id": 2}, "failed"), ({"batch_months": 3}, "failed"),
])
async def test_disabled_or_different_policy_will_not_execute(env, change, expected):
    run = AsyncMock()
    if change.get("enabled") is False:
        env.configure(**change)
    env.request()
    if "enabled" not in change:
        env.configure(**change)
    await worker.Worker(env.args, env.root, run).poll()
    run.assert_not_called()
    assert env.read("request.json") is None
    assert env.read()["status"] == expected
    assert not list(env.cold.iterdir())


async def test_waiting_heartbeats_keep_failures_and_manual_runs_keep_schedule(env, monkeypatch, capsys):
    clock = SimpleNamespace(monotonic=lambda: 100)
    monkeypatch.setattr(worker, "time", clock)
    run = AsyncMock(side_effect=[RuntimeError("private message"), {"status": "attention"}, {"status": "ok"}])
    client = worker.Worker(env.args, env.root, run)
    await client.poll()
    initial = env.read()
    assert initial["status"] == "failed"
    assert "private message" not in capsys.readouterr().out
    clock.monotonic = lambda: 130
    monkeypatch.setattr(worker, "_now", lambda: "2026-01-02T10:00:00+00:00")
    await client.poll()
    assert env.read() == dict(initial, heartbeat_at=worker._now())
    env.request()
    await client.poll()
    assert env.read()["status"] == "attention"
    assert run.await_count == 2 and client.due == 100 + 86400
    clock.monotonic = lambda: 100 + 86400
    await client.poll()
    assert run.await_count == 3 and env.read()["status"] == "ok"


async def test_failed_ack_and_restart_do_not_reexecute_a_claim(env, monkeypatch):
    env.request()
    run = AsyncMock(return_value=dict(status="ok", results={"2024-02": "verified"}))
    client = worker.Worker(env.args, env.root, run)
    with channel(env.root, 1) as link:
        exchange = type(link)
    with monkeypatch.context() as change:
        def fail(*_):
            raise ChannelError("busy")

        change.setattr(exchange, "remove", fail)
        with pytest.raises(ChannelError):
            await client.poll()
        assert env.read()["status"] == "ok"
    await worker.Worker(env.args, env.root, run).poll()
    assert env.read("request.json") is None
    assert env.read()["results"] == {"2024-02": "verified"}
    env.request(id="b" * 32)
    with channel(env.root, 1) as link:
        previous = link.read("report.json")
        link.write("report.json", dict(previous, status="running", request_id="b" * 32, finished_at=None))
    await worker.Worker(env.args, env.root, run).poll()
    assert env.read()["status"] == "failed" and env.read("request.json") is None
    assert run.await_count == 1


async def test_managed_watch_requires_matching_directory_and_single_watcher(env, monkeypatch):
    run = AsyncMock(return_value={"status": "ok"})
    monkeypatch.setattr(job, "execute", run)
    env.args.policy = env.root / "tenant-2" / "policy.json"
    assert await job.main(env.args) == 1
    env.args.policy = env.root / "tenant-1" / "policy.json"
    with worker_lease(env.root, 1):
        assert await job.main(env.args) == 1
    assert env.read() is None and not run.called

    async def sleep(seconds):
        assert seconds == 30
        raise asyncio.CancelledError

    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    env.request()
    with pytest.raises(asyncio.CancelledError):
        await job.main(env.args)
    assert env.read()["status"] == "ok" and env.read("request.json") is None
    run.assert_awaited_once()


async def test_slow_job_heartbeats_use_web_reader_and_do_not_repeat_work(env, monkeypatch):
    from threading import Event

    from app.services.database_operations import read_control

    started = Event()
    finish = Event()
    observed = []

    async def run(args, *, policy):
        started.set()
        assert finish.wait(timeout=3)
        return {"status": "blocked"}

    client = worker.Worker(env.args, env.root, run)
    write = client._write

    def record(link):
        write(link)
        observed.append(read_control(link, 1))
        if started.is_set() and observed[-1]["worker"]["status"] == "running":
            finish.set()

    monkeypatch.setattr(worker, "_POLL", 0.02)
    monkeypatch.setattr(client, "_write", record)
    env.request()
    await client.poll()
    assert all(item["online"] for item in observed)
    assert len(observed) >= 3 and observed[-1]["worker"]["status"] == "blocked"
    assert all(item["worker"]["status"] == "running" for item in observed[:-1])
    assert env.read("request.json") is None


async def test_transient_receipt_failure_republishes_without_resubmitting(env, monkeypatch):
    env.request()
    run = AsyncMock(return_value={"status": "ok"})
    client = worker.Worker(env.args, env.root, run)
    write = client._write

    def interrupt(link):
        if client.report["status"] == "ok":
            raise ChannelError("busy")
        write(link)

    with monkeypatch.context() as change:
        change.setattr(client, "_write", interrupt)
        with pytest.raises(ChannelError):
            await client.poll()
    assert env.read()["status"] == "running" and env.read("request.json") is not None
    await client.poll()
    assert env.read()["status"] == "ok" and env.read("request.json") is None
    assert run.await_count == 1
