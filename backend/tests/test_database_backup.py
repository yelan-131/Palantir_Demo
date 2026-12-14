"""Synthetic PostgreSQL client responses with real encryption and file controls."""
import os
import re
import stat
import subprocess

import pytest

from scripts import database_backup as backup


_ID = "a" * 32
_PLAINTEXT = b"PGDMPprivate-record-" * 10


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "vault"
    root.mkdir(mode=0o700)
    key = root.parent / "key"
    key.write_bytes(os.urandom(32))
    config = dict(PGHOST="source", PGPORT="5432", PGDATABASE="app", PGUSER="reader", PGPASSWORD="source-secret",
                  RESTORE_HOST="recovery", RESTORE_PORT="5433", RESTORE_USER="operator",
                  RESTORE_PASSWORD="restore-secret", BACKUP_KEY_FILE=str(key), PGHOSTADDR="ignored",
                  PGOPTIONS="-c manufoundry.recovery_target=on", PGSERVICE="ignored")
    for name, value in config.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(backup, "_CHUNK", 64)
    calls = []

    def run(command, *, env, stderr, stdout, check, timeout, stdin=None, input=None):
        assert stderr == subprocess.DEVNULL and check and 0 < timeout <= 3600
        assert "PGHOSTADDR" not in env and "PGSERVICE" not in env
        assert "secret" not in str(command) and "secret" not in str(input)
        result = b""
        if command[0] == "pg_dump":
            event = "dump"
            assert env["PGHOST"] == "source" and env["PGPASSWORD"] == "source-secret"
            assert "--format=custom" in command and "--no-password" in command
            stdout.write(_PLAINTEXT)
        elif "--list" in command:
            event = "list"
            assert command[0] == "pg_restore" and stdin.read() == _PLAINTEXT
            assert set(env) == {"PATH"}
        else:
            assert env["PGHOST"] == "recovery" and env["PGPORT"] == "5433" and env["PGUSER"] == "operator"
            assert env["PGPASSWORD"] == "restore-secret" and "PGOPTIONS" not in env
            if command[0] == "pg_restore":
                event = "restore"
                assert stdin.read() == _PLAINTEXT
                assert {"--single-transaction", "--exit-on-error", "--no-owner", "--no-privileges"} <= set(command)
                assert command[-1] == env["PGDATABASE"] and "--clean" not in command and "--create" not in command
            elif b"pg_stat_user_tables" in input:
                event, result = "count", b"18"
            else:
                assert env["PGDATABASE"] == "postgres" and "ON_ERROR_STOP=1" in command and "-X" in command
                assert b"manufoundry.recovery_target" in input and b"\\gset" in input
                assert b"\\if :permitted" in input and b"\\endif" in input
                if b"CREATE DATABASE" in input:
                    event, result = "create", b"1234"
                else:
                    event = "drop"
                    assert b"DROP DATABASE" in input and b"oid=1234" in input
        calls.append((event, env.get("PGDATABASE"), input))
        if run.fail == event:
            raise subprocess.TimeoutExpired("private connection details", timeout)
        if run.fail == "unmarked" and event == "create":
            result = b"denied"
        return subprocess.CompletedProcess(command, 0, result)

    run.fail = None
    monkeypatch.setattr(subprocess, "run", run)
    return root, root / f"{_ID}.dump.enc", calls, run


@pytest.mark.parametrize("drill", [True, False])
def test_private_backup_and_recovery(vault, drill):
    root, path, calls, _ = vault
    backup.create(root, _ID)
    original = path.read_bytes()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and b"private-record" not in original
    with pytest.raises(backup.BackupError):
        backup.create(root, _ID)
    assert path.read_bytes() == original and list(root.iterdir()) == [path]
    backup.verify(root, _ID)
    recovered = backup.restore(root, _ID, drill=drill)
    database = recovered["database"]
    assert re.fullmatch(r"recovery_[0-9a-f]{32}", database) and recovered["tables"] == 18
    assert [event for event, _, _ in calls] == [
        "dump", "list", "list", "list", "create", "restore", "count"
    ] + (["drop"] if drill else [])
    assert database.encode() in calls[4][2] and calls[5][1] == calls[6][1] == database
    if drill:
        assert database.encode() in calls[7][2]


@pytest.mark.parametrize("case", ["tag", "truncated", "appended", "wrong-key", "rename", "symlink", "public"])
def test_no_client_invoked_on_invalid_backup(vault, case):
    root, path, calls, _ = vault
    backup.create(root, _ID)
    data = bytearray(path.read_bytes())
    backup_id = _ID
    if case == "tag":
        data[60] ^= 1
        path.write_bytes(data)
    elif case == "truncated":
        path.write_bytes(data[:-20])  # exact end of the final data record
    elif case == "appended":
        path.write_bytes(data + b"junk")
    elif case == "wrong-key":
        (root.parent / "key").write_bytes(os.urandom(32))
    elif case == "rename":
        backup_id = "b" * 32
        path.rename(root / f"{backup_id}.dump.enc")
    elif case == "symlink":
        path.symlink_to(path.rename(root / "elsewhere"))
    else:
        path.chmod(0o644)
    calls.clear()
    with pytest.raises(backup.BackupError):
        backup.restore(root, backup_id, drill=False)
    assert not calls


@pytest.mark.parametrize("event", ["dump", "list", "create", "restore", "count", "drop"])
def test_timeout_suppresses_details_and_only_cleans_up_own_drill(vault, event):
    root, path, calls, run = vault
    run.fail = event
    with pytest.raises(backup.BackupError) as error:
        backup.create(root, _ID)
        backup.restore(root, _ID, drill=True)
    assert "private" not in str(error.value)
    assert path.exists() == (event not in {"dump", "list"})
    assert (calls[-1][0] == "drop") == (event in {"restore", "count", "drop"})


def test_location_key_and_target_checks(vault, monkeypatch):
    root, _, calls, _ = vault
    for bad_id in ("../" + _ID, "a" * 31, "a" * 33, "A" * 32):
        with pytest.raises(backup.BackupError):
            backup.create(root, bad_id)
    root.chmod(0o750)
    with pytest.raises(backup.BackupError):
        backup.create(root, _ID)
    root.chmod(0o700)
    (root.parent / "key").write_bytes(b"short")
    with pytest.raises(backup.BackupError):
        backup.create(root, _ID)
    assert not calls
    (root.parent / "key").write_bytes(os.urandom(32))
    backup.create(root, _ID)
    for host in ("", "SoUrCe.", "source,recovery", "/var/run/postgresql"):
        monkeypatch.setenv("RESTORE_HOST", host)
        with pytest.raises(backup.BackupError):
            backup.restore(root, _ID, drill=False)
    assert not any(call[0] == "create" for call in calls)


def test_no_restore_or_drop_on_unmarked_target(vault):
    root, _, calls, run = vault
    backup.create(root, _ID)
    run.fail = "unmarked"
    with pytest.raises(backup.BackupError, match="invalid_recovery_target"):
        backup.restore(root, _ID, drill=True)
    assert calls[-1][0] == "create"
