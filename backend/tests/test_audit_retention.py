"""Full lifecycle on a disposable SQLite source and a private POSIX cold tier."""
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from datetime import date
from types import SimpleNamespace

import pytest

from app.config import settings
from scripts import audit_archive, audit_retention as job
from scripts.retention_store import Catalogue, StoreError, locked

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(os.name != "posix", reason="POSIX storage")]
TODAY = date(2026, 12, 13)


def _sql(db_path, statement):
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript(statement)
        db.commit()


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "cold"
    root.mkdir(mode=0o700)
    policy = tmp_path / "policy.json"
    database = tmp_path / "source.sqlite"
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(database))
    monkeypatch.setenv("AUDIT_ARCHIVE_KEY", os.urandom(32).hex())
    _sql(database, audit_archive._RECOVERY_TABLE + """;
        CREATE TABLE tenants(id INTEGER PRIMARY KEY);
        INSERT INTO tenants VALUES(1),(2);
        INSERT INTO audit_logs(id,tenant_id,parent_event_id,timestamp,action,resource_type,new_values) VALUES
          (1,1,NULL,'2022-01-31 23:59:59.999999','import','form','secret-one'),
          (2,1,1,'2022-02-05','create','form','secret-detail'),
          (3,1,NULL,'2026-08-18','create','form',NULL),
          (4,1,NULL,'2026-09-01','create','form',NULL),
          (5,1,NULL,'2026-07-02','create','form',NULL),
          (6,2,NULL,'2020-01-01','create','form','other-tenant'),
          (7,1,NULL,'2027-01-01','create','form',NULL);
        CREATE TABLE workflow_defs(id INTEGER,tenant_id INTEGER,version INTEGER);
        CREATE TABLE workflow_def_versions(tenant_id INTEGER,workflow_id INTEGER,version INTEGER,
            config TEXT,form_config TEXT,created_at TEXT,published_at TEXT);
        CREATE TABLE workflow_instances(tenant_id INTEGER,workflow_id INTEGER,workflow_version INTEGER);
        CREATE TABLE forms(id INTEGER,tenant_id INTEGER);
        CREATE TABLE form_versions(tenant_id INTEGER,form_id INTEGER,version INTEGER,
            status TEXT,snapshot TEXT,published_at TEXT,created_at TEXT);
        CREATE TABLE component_pages(id INTEGER,tenant_id INTEGER,published_version INTEGER);
        INSERT INTO component_pages VALUES (1,1,2);
        CREATE TABLE component_page_versions(tenant_id INTEGER,page_id INTEGER,version INTEGER,
            definition TEXT,created_at TEXT);
        INSERT INTO component_page_versions VALUES
            (1,1,1,'old','2021-01-01'),(1,1,2,'current','2021-01-02'),(1,1,3,'held','2026-07-01');
    """)

    def configure(**overrides):
        cfg = dict(version=1, tenant_id=1, enabled=True, hot_months=3, review_after_months=36,
                   batch_months=1, hold_months=["2026-07"])
        policy.write_text(json.dumps({**cfg, **overrides}))

    def args(*extra):
        return job.parse_args(["--policy", str(policy), "--tenant-id", "1", "--root", str(root), *extra])

    async def call(action="run"):
        values = ["--action", action]
        if action == "run":
            values.append("--apply")
        return await job.execute(args(*values), today=TODAY)

    configure()
    return SimpleNamespace(root=root, directory=root / "tenant-1", database=database,
                           configure=configure, args=args, call=call)


async def test_preview_retention_rotation_and_late_detail(env):
    original = env.database.read_bytes()
    preview = await env.call("plan")
    assert list(env.root.iterdir()) == []
    assert preview["audit"]["batch"] == ["2022-01"]
    assert preview["audit"]["review_months"] == ["2022-01"]
    assert preview["audit"]["never_archived"] == 2
    assert {m: x["tier"] for m, x in preview["audit"]["months"].items()} == {
        "2022-01": "review", "2026-07": "held", "2026-08": "cold", "2026-09": "hot", "2027-01": "future",
    }
    page = preview["history"]["totals"]["page"]
    assert (page["protected_versions"], page["review_versions"], page["review_bytes"]) == (2, 1, 3)
    assert (await env.call())["results"] == {"2022-01": "created"}
    first = next(env.directory.glob("*.mfa"))
    data = first.read_bytes()
    assert b"secret-one" not in data
    assert (await env.call())["results"] == {"2026-08": "created"}
    assert (await env.call())["results"] == {"2022-01": "verified"}
    assert len(list(env.directory.glob("*.mfa"))) == 2
    assert env.database.read_bytes() == original
    _sql(env.database, """INSERT INTO audit_logs(id,tenant_id,parent_event_id,action,resource_type)
         VALUES(8,1,1,'create','form')""")
    env.configure(batch_months=2)
    assert (await env.call())["results"] == {"2026-08": "verified", "2022-01": "created"}
    assert first.read_bytes() == data
    state = await env.call("status")
    entry = state["months"]["2022-01"]
    assert len(entry["copies"]) == 2
    second = env.directory / f"2022-01-{entry['current']}.mfa"
    assert audit_archive.read_archive(first, 1, "2022-01")["details"] == 1
    assert audit_archive.restore(second, 1, "2022-01", env.root / "recovery.db")["details"] == 2
    assert not any(path.stat().st_mode & 0o077 for path in env.directory.iterdir())
    assert "secret" not in (env.directory / "catalogue.json").read_text()
    assert "secret" not in json.dumps(state)
    first.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    assert (await env.call())["results"]["2022-01"] == "failed"
    first.write_bytes(data)
    _sql(env.database, "DELETE FROM audit_logs WHERE id=8")
    assert (await env.call())["results"]["2022-01"] == "reused"
    assert len(list(env.directory.glob("2022-01-*.mfa"))) == 2


async def test_invalid_invocation_disabled_tenant_lock_and_permissions(env, monkeypatch):
    for invalid in (["--action", "run"], ["--apply"], ["--tenant-id", "2"],
                    ["--interval-hours", "5"], ["--action", "watch", "--apply", "--interval-hours", "0"]):
        with pytest.raises(SystemExit):
            env.args(*invalid)
    env.configure(tenant_id=2)
    with pytest.raises(StoreError, match="tenant_mismatch"):
        await env.call()
    env.configure(enabled=False)
    assert (await env.call())["status"] == "disabled"
    assert not env.directory.exists()
    env.configure()
    env.root.chmod(0o755)
    with pytest.raises(StoreError, match="unsafe_permissions"):
        await env.call()
    env.root.chmod(0o700)
    env.directory.symlink_to(env.root, target_is_directory=True)
    with pytest.raises(StoreError):
        await env.call()
    env.directory.unlink()
    with locked(env.root, 1, write=True):
        with pytest.raises(StoreError, match="busy"):
            await env.call()
    await env.call()
    first = next(env.directory.glob("*.mfa"))
    original = first.read_bytes()
    with monkeypatch.context() as change:
        change.setattr(settings, "SQLITE_DB_PATH", "/absent/source.sqlite")
        with pytest.raises(StoreError, match="source_mismatch"):
            await env.call()
    status = await env.call("status")
    assert status["status"] == "attention" and status["last_run"]["status"] == "source_mismatch"
    assert first.read_bytes() == original
    assert (await env.call())["status"] == "ok"


async def test_missing_file_tampered_catalog_and_key_fail_closed(env, monkeypatch, capsys):
    await env.call()
    saved = env.directory / "catalogue.json"
    original = saved.read_bytes()
    with monkeypatch.context() as change:
        change.setenv("AUDIT_ARCHIVE_KEY", os.urandom(32).hex())
        with pytest.raises(StoreError, match="catalogue_or_key_mismatch"):
            await env.call()
    assert saved.read_bytes() == original
    saved.write_bytes(original.replace(b'"tenant_id": 1', b'"tenant_id": 2'))
    assert await job.main(env.args("--action", "run", "--apply")) == 1
    output = capsys.readouterr().out
    assert "catalogue_or_key_mismatch" in output
    assert str(env.root) not in output and os.environ["AUDIT_ARCHIVE_KEY"] not in output
    saved.unlink()
    with pytest.raises(StoreError, match="missing_catalogue"):
        await env.call()
    saved.write_bytes(original)
    saved.chmod(0o600)
    next(env.directory.glob("*.mfa")).unlink()
    result = await env.call()
    assert result["status"] == "blocked" and result["damaged_or_missing"] == ["2022-01"]
    assert result["results"] == {"2022-01": "failed"}


async def test_interrupted_publish_and_changed_data_are_never_overwritten(env, monkeypatch):
    publish = Catalogue.publish

    class Shutdown(BaseException):
        pass

    def interrupt(*args):
        publish(*args)
        raise Shutdown

    with monkeypatch.context() as change:
        change.setattr(Catalogue, "publish", interrupt)
        with pytest.raises(Shutdown):
            await env.call()
    assert (await env.call("status"))["status"] == "attention"
    interrupted = next(env.directory.glob("*.mfa"))
    before = interrupted.read_bytes()
    assert (await env.call())["results"] == {"2026-08": "created"}
    assert (await env.call())["results"] == {"2022-01": "reused"}
    assert before == interrupted.read_bytes()
    interrupted.write_bytes(before[:-1] + bytes([before[-1] ^ 1]))
    env.configure(batch_months=2)
    bad = await env.call()
    assert bad["status"] == "attention" and bad["results"]["2022-01"] == "failed"
    assert interrupted.read_bytes() != before
    interrupted.write_bytes(before)
    assert (await env.call())["status"] == "ok"


async def test_inconsistent_sources_prevent_silent_success(env):
    await env.call()
    _sql(env.database, "INSERT INTO audit_logs(id,tenant_id,action,resource_type) VALUES (8,1,'new','form')")
    assert (await env.call())["status"] == "attention"
    _sql(env.database, """INSERT INTO audit_logs(id,tenant_id,parent_event_id,action,resource_type)
                          VALUES(9,2,3,'bad','form')""")
    result = await env.call()
    assert result["status"] == "blocked" and result["audit"]["unresolved_details"] == 1
    _sql(env.database, "DELETE FROM audit_logs WHERE id IN (1,2,8,9)")
    assert (await env.call())["audit"]["absent_source"] == ["2022-01"]
    _sql(env.database, "DROP TABLE audit_logs")
    with pytest.raises(StoreError, match="inventory_failed"):
        await env.call()
    assert (await env.call("status"))["last_run"]["status"] == "inventory_failed"


async def test_watch_reloads_policy_and_stops_publishing_when_disabled(env, monkeypatch, capsys):
    calls = []

    async def sleep(seconds):
        calls.append(seconds)
        if len(calls) == 1:
            env.configure(enabled=False)
        else:
            raise asyncio.CancelledError

    class Clock:
        @staticmethod
        def today():
            return TODAY

    monkeypatch.setattr(job, "date", Clock)
    monkeypatch.setattr(job.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await job.main(env.args("--action", "watch", "--apply", "--interval-hours", "3"))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert calls == [10800, 10800]
    assert [line["status"] for line in lines] == ["ok", "disabled"]
    assert len(list(env.directory.glob("*.mfa"))) == 1


async def test_crash_before_checkpoint_followed_by_new_write_keeps_both_copies(env, monkeypatch):
    publish = Catalogue.publish

    def fail_after_link(*args):
        publish(*args)
        raise OSError("sensitive filesystem error")

    env.configure(batch_months=2)
    with monkeypatch.context() as change:
        change.setattr(Catalogue, "publish", fail_after_link)
        assert (await env.call())["status"] == "attention"
    _sql(env.database, "UPDATE audit_logs SET new_values='later' WHERE id=1")
    result = await env.call()
    assert result["results"] == {"2022-01": "created", "2026-08": "reused"}
    entry = (await env.call("status"))["months"]["2022-01"]
    assert "pending" not in entry and len(entry["copies"]) == 2
    assert set(entry["copies"]) == {file.stem[8:] for file in env.directory.glob("2022-01-*.mfa")}


async def test_old_copy_checks_cannot_starve_when_current_digest_changes(env):
    env.configure(hold_months=["2026-07", "2026-08"])
    versions = {}

    def write(value):
        _sql(env.database, f"UPDATE audit_logs SET new_values='{value}' WHERE id=1")

    for value in ("first", "second", "third"):
        write(value)
        digest = (await audit_archive.live_report(1, "2022-01"))["sha256"]
        versions[digest] = value
    a, b, c = sorted(versions)
    for digest in (c, b, a):
        write(versions[digest])
        assert (await env.call())["results"]["2022-01"] == "created"
    path = env.directory / f"2022-01-{b}.mfa"
    original = path.read_bytes()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    for digest in (c, a, c, a):
        write(versions[digest])
        result = await env.call()
        if result["failed_verification"]:
            break
    assert result["failed_verification"] == ["2022-01"]
    entry = (await env.call("status"))["months"]["2022-01"]
    assert entry["invalid_copies"] == [b]
    other = next(k for k in (a, c) if k != entry["current"])
    assert (await env.call())["status"] == "attention"
    after = (await env.call("status"))["months"]["2022-01"]
    assert after["last_checks"][other] > entry["last_checks"][other]
    assert after["invalid_copies"] == [b]
    path.write_bytes(original)
    assert (await env.call())["status"] == "ok"


async def test_reuse_failure_stays_visible_until_that_copy_is_rechecked(env):
    env.configure(hold_months=["2026-07", "2026-08"])
    versions = {}

    def write(value):
        _sql(env.database, f"UPDATE audit_logs SET new_values='{value}' WHERE id=1")

    for value in ("first", "second", "third", "fourth"):
        write(value)
        versions[(await audit_archive.live_report(1, "2022-01"))["sha256"]] = value
    a, b, c, d = sorted(versions)
    for digest in (a, b, c, d):
        write(versions[digest])
        await env.call()
    target = env.directory / f"2022-01-{c}.mfa"
    good = target.read_bytes()
    target.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
    for digest in (c, d):
        write(versions[digest])
        result = await env.call()
        assert result["status"] == "attention" and result["failed_verification"] == ["2022-01"]
        entry = (await env.call("status"))["months"]["2022-01"]
        assert entry["current"] == d and entry["invalid_copies"] == [c]
    target.write_bytes(good)
    for _ in range(3):
        result = await env.call()
    assert result["status"] == "ok"


async def test_bad_pending_file_does_not_stop_older_checks(env, monkeypatch):
    env.configure(hold_months=["2026-07", "2026-08"])
    await env.call()
    _sql(env.database, "UPDATE audit_logs SET new_values='revision' WHERE id=1")
    await env.call()
    _sql(env.database, "UPDATE audit_logs SET new_values='changed' WHERE id=1")
    publish = Catalogue.publish

    def interrupt(*args):
        publish(*args)
        raise OSError

    with monkeypatch.context() as change:
        change.setattr(Catalogue, "publish", interrupt)
        await env.call()
    before = (await env.call("status"))["months"]["2022-01"]
    path = env.directory / f"2022-01-{before['pending']}.mfa"
    good = path.read_bytes()
    path.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
    for _ in range(2):
        assert (await env.call())["status"] == "attention"
    after = (await env.call("status"))["months"]["2022-01"]
    assert after["invalid_copies"] == [before["pending"]]
    assert all(after["last_checks"][key] > before["attempt"] for key in before["copies"])
    path.write_bytes(good)
    assert (await env.call())["status"] == "ok"


async def test_truncated_copy_blocks_publication_but_other_months_keep_rotating(env):
    await env.call()
    await env.call()
    env.configure(hold_months=[])
    damaged = next(env.directory.glob("2022-01-*.mfa"))
    good = damaged.read_bytes()
    damaged.write_bytes(good[:10])
    _sql(env.database, "UPDATE audit_logs SET new_values='changed' WHERE id=3")
    assert (await env.call())["results"] == {"2022-01": "failed"}
    second = await env.call()
    assert second["status"] == "blocked" and second["results"] == {"2026-08": "checked_only"}
    assert len(list(env.directory.glob("*.mfa"))) == 2
    damaged.write_bytes(good)
    assert (await env.call())["results"] == {"2026-07": "created"}


@pytest.mark.parametrize("multiple", [False, True])
async def test_size_fault_outside_rotation_needs_full_authentication_before_publishing(env, multiple):
    env.configure(hold_months=["2026-07", "2026-08"])
    versions = {}

    def write(value):
        _sql(env.database, f"UPDATE audit_logs SET new_values='{value}' WHERE id=1")

    for value in ("first", "second", "third", "fourth"):
        write(value)
        versions[(await audit_archive.live_report(1, "2022-01"))["sha256"]] = value
    a, b, c, d = sorted(versions)
    for digest in (a, b, c, d):
        write(versions[digest])
        await env.call()
    target = env.directory / f"2022-01-{c}.mfa"
    good = target.read_bytes()
    other = env.directory / f"2022-01-{a}.mfa"
    intact = other.read_bytes()
    if multiple:
        other.write_bytes(intact[:10])
    target.write_bytes(good[:10])
    catalogue = env.directory / "catalogue.json"
    before = catalogue.read_bytes()
    assert (await env.call("plan"))["status"] == "blocked"
    assert (await env.call("status"))["status"] == "attention"
    assert catalogue.read_bytes() == before
    assert (await env.call())["status"] == "blocked"
    target.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
    if multiple:
        other.write_bytes(intact)
    entry = (await env.call("status"))["months"]["2022-01"]
    assert entry["last_checks"][c] < entry["attempt"]
    assert entry["invalid_copies"] == ([a, c] if multiple else [c])
    write("fifth")
    for _ in range(3):
        assert (await env.call())["status"] == "attention"
    assert len(list(env.directory.glob("*.mfa"))) == 4
    assert (await env.call("status"))["months"]["2022-01"]["invalid_copies"] == [c]
    target.write_bytes(good)
    for _ in range(3):
        if (await env.call())["results"]["2022-01"] == "created":
            break
    final = (await env.call("status"))["months"]["2022-01"]
    assert not final["invalid_copies"] and len(final["copies"]) == 5
