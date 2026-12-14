"""Tenant/month boundaries and offline recovery on disposable synthetic data."""
import json
import os
import sqlite3
import stat
from contextlib import closing

import pytest
from sqlalchemy import text

from app.config import settings
from scripts import audit_archive as tool
from scripts.audit_bundle import ArchiveError, publish_new
from scripts.history_snapshot import source_engine


def _insert(db, event_id, tenant=1, parent=None, stamp="2026-10-31 23:59:59.999998", content="sample"):
    db.execute("INSERT INTO audit_logs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        event_id, tenant, parent, stamp, 4, "create" if parent else "import", "form",
        100, "malformed original {", content, "192.0.2.8", "import", None,
    ))


@pytest.fixture
def source(tmp_path, monkeypatch):
    path = tmp_path / "private-db.sqlite"
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(path))
    monkeypatch.setenv("AUDIT_ARCHIVE_KEY", os.urandom(32).hex())
    with closing(sqlite3.connect(path)) as db:
        db.executescript(tool._RECOVERY_TABLE + """;
            CREATE TABLE tenants(id INTEGER PRIMARY KEY);
            INSERT INTO tenants VALUES (1),(2),(3);
        """)
        _insert(db, 1, stamp="2026-09-30 23:59:59")
        _insert(db, 2, parent=1)  # October detail counted in September
        _insert(db, 3, stamp="2026-10-01 00:00:00", content="合成记录\nprivate-marker")
        _insert(db, 4, parent=3, stamp="2026-11-01 00:00:00")
        _insert(db, 5, parent=3, stamp=None)
        _insert(db, 6, tenant=2, content="another-tenant")
        _insert(db, 7, tenant=2, parent=6)
        _insert(db, 8, stamp=None)
        _insert(db, 9, stamp="2026-11-01 00:00:00")
        _insert(db, 10)
        db.commit()
    return path


def options(source, action="scan", *, month="2026-10", tenant=1, apply=False):
    argv = ["--tenant-id", str(tenant), "--month", month, "--action", action]
    if action != "scan":
        argv += ["--file", str(source.with_suffix(".archive"))]
    if action == "restore":
        argv += ["--target", str(source.with_suffix(".restored"))]
    return tool.parse_args(argv + (["--apply"] if apply else []))


@pytest.mark.asyncio
async def test_preview_and_recover_without_a_source_connection(source, monkeypatch, capsys):
    original = source.read_bytes()
    archive = options(source, "archive")
    assert await tool.main(archive) == 0
    output = capsys.readouterr().out
    assert "private-marker" not in output and "192.0.2" not in output and str(source) not in output
    assert not archive.file.exists()
    report = json.loads(output)
    assert report["roots"] == report["details"] == 2
    assert report["cross_month"] == report["undated_details"] == report["undated_roots"] == 1
    assert report["max_event_id"] == 10
    assert (await tool.execute(options(source, month="2026-09")))["details"] == 1
    assert (await tool.execute(options(source, month="2026-11")))["details"] == 0
    archive.apply = True
    written = await tool.execute(archive)
    assert report["sha256"] == written["sha256"] and original == source.read_bytes()
    assert stat.S_IMODE(archive.file.stat().st_mode) == 0o600
    assert b"private-marker" not in archive.file.read_bytes()
    assert (await tool.execute(options(source, "compare")))["matches_current"]
    with pytest.raises(ArchiveError):
        await tool.execute(archive)
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(source) + ".gone")
    assert (await tool.execute(options(source, "verify")))["sha256"] == report["sha256"]
    recover = options(source, "restore")
    assert (await tool.execute(recover))["details"] == 2 and not recover.target.exists()
    recover.apply = True
    assert (await tool.execute(recover))["sha256"] == written["sha256"]
    assert stat.S_IMODE(recover.target.stat().st_mode) == 0o600
    with closing(sqlite3.connect(recover.target)) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT id,parent_event_id FROM audit_logs ORDER BY id").fetchall() == [
            (3, None), (4, 3), (5, 3), (10, None)
        ]
        assert db.execute("SELECT old_values,new_values FROM audit_logs WHERE id=3").fetchone() == (
            "malformed original {", "合成记录\nprivate-marker"
        )
    for target in (source, recover.target, archive.file):
        recover.target = target
        with pytest.raises(ArchiveError):
            await tool.execute(recover)
    assert source.read_bytes() == original


@pytest.mark.asyncio
async def test_late_batch_detail_detected_and_unrelated_tenant_ignored(source, capsys):
    await tool.execute(options(source, "archive", apply=True))
    with closing(sqlite3.connect(source)) as db:
        _insert(db, 11, tenant=2)
        db.commit()
        assert await tool.main(options(source, "compare")) == 0
        _insert(db, 12, parent=3, stamp="2026-12-01 00:00:00")
        db.commit()
    assert await tool.main(options(source, "compare")) == 1
    assert not json.loads(capsys.readouterr().out.splitlines()[-1])["matches_current"]
    assert (await tool.execute(options(source, "verify")))["details"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["tamper", "truncated", "wrong-key", "other-month", "other-tenant", "missing-key"])
async def test_invalid_archive_never_publishes_a_target(source, monkeypatch, failure):
    await tool.execute(options(source, "archive", apply=True))
    recover = options(source, "restore", apply=True)
    data = bytearray(recover.file.read_bytes())
    if failure == "tamper":
        data[len(data) // 2] ^= 1
        recover.file.write_bytes(data)
    elif failure == "truncated":
        recover.file.write_bytes(data[:-16])
    elif failure == "wrong-key":
        monkeypatch.setenv("AUDIT_ARCHIVE_KEY", os.urandom(32).hex())
    elif failure == "missing-key":
        monkeypatch.delenv("AUDIT_ARCHIVE_KEY")
    elif failure == "other-month":
        recover.month = "2026-11"
    else:
        recover.tenant_id = 2
    with pytest.raises(ArchiveError):
        await tool.execute(recover)
    assert not recover.target.exists() and not list(source.parent.glob(".audit-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant,parent", [(1, 99), (1, 6), (2, 3), (1, 4), (1, 8), (None, 3)])
async def test_ambiguous_parent_blocks_archive(source, tenant, parent):
    with closing(sqlite3.connect(source)) as db:
        # Simulate the nullable historical tenant column.
        if tenant is None:
            db.execute("CREATE TABLE old AS SELECT * FROM audit_logs")
            db.execute("DROP TABLE audit_logs")
            db.execute("ALTER TABLE old RENAME TO audit_logs")
        _insert(db, 11, tenant=tenant, parent=parent)
        db.commit()
    options_ = options(source, "archive", apply=True)
    with pytest.raises(ArchiveError, match="batch"):
        await tool.execute(options_)
    assert not options_.file.exists() and not list(source.parent.glob(".audit-*"))


@pytest.mark.asyncio
async def test_unknown_empty_and_read_only_safety(source, monkeypatch):
    with pytest.raises(ValueError):
        await tool.execute(options(source, tenant=77))
    with pytest.raises(ArchiveError, match="empty"):
        await tool.execute(options(source, "archive", tenant=3, apply=True))
    engine = source_engine()
    try:
        async with engine.connect() as conn:
            with pytest.raises(Exception, match="readonly"):
                await conn.execute(text("DELETE FROM audit_logs"))
            with pytest.raises(ValueError, match="fresh"):
                await tool.read_source(conn, 1, "2026-10")
    finally:
        await engine.dispose()
    missing = source.with_suffix(".missing")
    monkeypatch.setattr(settings, "SQLITE_DB_PATH", str(missing))
    with pytest.raises(SystemExit) as error:
        await tool.main(options(source))
    assert str(missing) not in str(error.value) and not missing.exists()


@pytest.mark.asyncio
async def test_streaming_multi_page_batch_and_atomic_publication(source):
    with closing(sqlite3.connect(source)) as db:
        for i in range(20, 280):
            _insert(db, i, parent=3, content=os.urandom(4096).hex())
        db.commit()
    report = await tool.execute(options(source, "archive", apply=True))
    assert report["archive_bytes"] > 1024 * 1024
    assert (await tool.execute(options(source, "restore", apply=True)))["details"] == 262
    concurrent = source.with_suffix(".other")
    with pytest.raises(FileExistsError):
        with publish_new(concurrent) as scratch:
            scratch.write_bytes(b"one")
            concurrent.write_bytes(b"two")
    assert concurrent.read_bytes() == b"two" and not scratch.exists()


@pytest.mark.parametrize("suffix", [
    "--tenant-id 2", "--month 2026-11", "--apply", "--action restore --file sample",
    "--action archive", "--action compare --file x --apply", "--file x", "--action scan --action scan",
])
def test_reject_ambiguous_actions(suffix):
    with pytest.raises(SystemExit):
        tool.parse_args(("--tenant-id 1 --month 2026-10 " + suffix).split())


@pytest.mark.asyncio
async def test_undated_missing_parent_is_not_silently_excluded(source):
    with closing(sqlite3.connect(source)) as db:
        _insert(db, 11, parent=144, stamp=None)
        db.commit()
    for action in ("scan", "archive"):
        args = options(source, action, apply=action == "archive")
        with pytest.raises(ArchiveError, match="batch"):
            await tool.execute(args)
    assert not args.file.exists()


@pytest.mark.asyncio
async def test_authenticated_archive_with_repeated_detail_fails_verification_and_restore(source):
    args = options(source, "verify")
    with tool.encrypted_output(args.file) as stream:
        stream.write(tool._header(1, "2026-10"))
        for event, parent in ((1, None), (3, 1), (2, None), (3, 2)):
            row = [event, 1, parent, "2026-10-01 00:00:00.000000", None, "create", "form"] + [None] * 6
            stream.write(tool._line(row))
    for action in ("verify", "restore"):
        args = options(source, action, apply=action == "restore")
        with pytest.raises(ArchiveError, match="Duplicate"):
            await tool.execute(args)
    assert not args.target.exists() and not list(source.parent.glob(".audit-*"))


@pytest.mark.asyncio
async def test_decryption_stays_in_archive_directory(source, monkeypatch):
    import tempfile
    actual = tempfile.TemporaryFile
    directories = []

    def checked(*args, **kwargs):
        directories.append(kwargs.get("dir"))
        return actual(*args, **kwargs)

    monkeypatch.setattr(tempfile, "TemporaryFile", checked)
    await tool.execute(options(source, "archive", apply=True))
    await tool.execute(options(source, "verify"))
    recovery = options(source, "restore", apply=True)
    recovery.target = source.parent / "separate" / "recovery.sqlite"
    recovery.target.parent.mkdir(mode=0o700)
    await tool.execute(recovery)
    assert recovery.target.is_file()
    assert directories == [source.parent] * 3
    for directory in (source.parent, recovery.target.parent):
        assert not list(directory.glob(".audit-*"))
