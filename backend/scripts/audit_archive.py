"""Tenant-specific monthly audit snapshots, with offline verification and recovery.

From backend/: python -m scripts.audit_archive --tenant-id 3 --month 2026-10
The month belongs to the root event. Never delete, update or restore into the source.
The archive key must be supplied separately via AUDIT_ARCHIVE_KEY, never CLI arguments.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from tempfile import TemporaryDirectory
from datetime import datetime
from pathlib import Path

from sqlalchemy import text

from scripts.audit_bundle import ArchiveError, authenticated_input, encrypted_output, publish_new
from scripts.history_snapshot import snapshot, source_engine, table_sql, valid_id

COLUMNS = (
    "id", "tenant_id", "parent_event_id", "timestamp", "user_id", "action", "resource_type",
    "resource_id", "old_values", "new_values", "ip_address", "operation_source", "ai_run_id",
)
_RECOVERY_TABLE = """
CREATE TABLE audit_logs (
    id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL,
    parent_event_id INTEGER REFERENCES audit_logs(id), timestamp TEXT, user_id INTEGER,
    action TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id INTEGER,
    old_values TEXT, new_values TEXT, ip_address TEXT, operation_source TEXT, ai_run_id TEXT
)
"""


def _bounds(month):
    if not re.fullmatch("[0-9]{4}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("Expected YYYY-MM")
    start = datetime.fromisoformat(month + "-01")
    end = datetime(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return start, end


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", type=int, required=True, action="append")
    parser.add_argument("--month", required=True, action="append", help="YYYY-MM of the root event")
    parser.add_argument("--action", choices=("scan", "archive", "verify", "compare", "restore"), action="append")
    parser.add_argument("--file", type=Path, action="append", help="Encrypted archive")
    parser.add_argument("--target", type=Path, action="append", help="New, offline SQLite file for recovery")
    parser.add_argument("--apply", action="store_true", help="Actually create a new archive or recovery file")
    args = parser.parse_args(argv)
    for key, value in vars(args).items():
        if isinstance(value, list):
            if len(value) != 1:
                parser.error("Specify each option only once")
            setattr(args, key, value[0])
    args.action = args.action or "scan"
    if not valid_id(args.tenant_id):
        parser.error("Specify one positive 32-bit tenant ID")
    try:
        _bounds(args.month)
    except ValueError:
        parser.error("Invalid month")
    if (args.action != "scan") != bool(args.file):
        parser.error("All actions except scan require --file")
    if (args.action == "restore") != bool(args.target):
        parser.error("Only restore requires --target")
    if args.apply and args.action not in {"archive", "restore"}:
        parser.error("Only archive and restore accept --apply")
    return args


def _line(value):
    return (json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n").encode()


def _header(tenant_id, month):
    if not valid_id(tenant_id):
        raise ArchiveError("Invalid tenant")
    _bounds(month)
    return _line({"version": 1, "tenant_id": tenant_id, "month": month, "columns": COLUMNS})


class Events:
    """Validate root/detail order and build a digest without accumulating the batch."""

    def __init__(self, tenant_id, month):
        self.tenant_id, self.month = tenant_id, month
        self.digest = hashlib.sha256(_header(tenant_id, month))
        self.root = self.last_child = self.high_id = self.byte_count = 0
        self.roots = self.details = self.cross_month = self.undated_details = 0

    def accept(self, row):
        if len(row) != len(COLUMNS):
            raise ArchiveError("Unexpected audit columns")
        event_id, tenant, parent, stamp = row[:4]
        if not valid_id(event_id) or not valid_id(tenant) or tenant != self.tenant_id:
            raise ArchiveError("Invalid event ownership")
        if (not all(isinstance(row[i], str) for i in (5, 6))
                or any(row[i] is not None and not isinstance(row[i], str) for i in (8, 9, 10, 11, 12))
                or any(row[i] is not None and (type(row[i]) is not int or not -(2**31) <= row[i] < 2**31)
                       for i in (4, 7))):
            raise ArchiveError("Unexpected audit field type")
        if stamp is not None:
            dt = stamp if isinstance(stamp, datetime) else datetime.fromisoformat(stamp)
            if dt.tzinfo is not None:
                raise ArchiveError("Expected database-local event time")
            row[3] = dt.isoformat(" ", timespec="microseconds")
        if parent is None:
            if event_id <= self.root or stamp is None or row[3][:7] != self.month:
                raise ArchiveError("Unexpected root order or month")
            self.root, self.last_child = event_id, 0
            self.roots += 1
        else:
            if (not valid_id(parent) or parent != self.root or event_id == parent
                    or event_id <= self.last_child):
                raise ArchiveError("Invalid batch relationship")
            self.last_child = event_id
            self.details += 1
            self.undated_details += int(stamp is None)
            self.cross_month += int(stamp is not None and row[3][:7] != self.month)
        self.high_id = max(self.high_id, event_id)
        data = _line(row)
        self.digest.update(data)
        self.byte_count += len(data)
        return data

    def report(self):
        return dict(tenant_id=self.tenant_id, month=self.month, roots=self.roots, details=self.details,
                    cross_month=self.cross_month, undated_details=self.undated_details, max_event_id=self.high_id,
                    event_bytes=self.byte_count, sha256=self.digest.hexdigest())


async def read_source(conn, tenant_id, month, stream=None):
    """Read a single consistent snapshot. Never split a batch at a date or page boundary."""
    start, end = _bounds(month)
    events = Events(tenant_id, month)
    async with snapshot(conn, tenant_id) as layout:
        logs = table_sql("audit_logs", layout)
        if layout == "sqlite":
            start, end = start.date().isoformat(), end.date().isoformat()
        params = {"tenant": tenant_id, "start": start, "end": end}
        in_month = 'e."timestamp" >= :start AND e."timestamp" < :end'
        roots = f"""SELECT e.id FROM {logs} e WHERE e.tenant_id=:tenant
                    AND e.parent_event_id IS NULL AND {in_month}"""
        # Look at IDs and tenancy only for integrity checks. Do not transfer foreign payloads.
        broken = await conn.scalar(text(f"""
            WITH roots AS ({roots}), children AS (
                SELECT c.id, c.tenant_id FROM {logs} c JOIN roots r ON r.id=c.parent_event_id
            )
            SELECT EXISTS (
                SELECT 1 FROM {logs} e LEFT JOIN {logs} p ON p.id=e.parent_event_id
                WHERE e.tenant_id=:tenant AND ({in_month} OR e."timestamp" IS NULL)
                  AND e.parent_event_id IS NOT NULL
                  AND (p.tenant_id IS NULL OR p.tenant_id<>:tenant OR p.parent_event_id IS NOT NULL
                       OR p."timestamp" IS NULL)
            ) OR EXISTS (
                SELECT 1 FROM children WHERE tenant_id IS NULL OR tenant_id<>:tenant
            ) OR EXISTS (
                SELECT 1 FROM {logs} g JOIN children c ON c.id=g.parent_event_id
            )
        """), params)
        if broken:
            raise ArchiveError("Unresolved, cross-tenant or nested batch. Check audit relationships first")
        undated = await conn.scalar(text(f"""
            SELECT count(*) FROM {logs} WHERE tenant_id=:tenant
                AND parent_event_id IS NULL AND "timestamp" IS NULL
        """), params)
        columns = ", ".join(f'e."{name}"' for name in COLUMNS)
        statement = text(f"""
            WITH roots AS ({roots})
            SELECT {columns} FROM {logs} e
            JOIN roots r ON r.id=coalesce(e.parent_event_id, e.id)
            WHERE e.tenant_id=:tenant
            ORDER BY r.id, (e.parent_event_id IS NOT NULL), e.id
        """)
        if stream is not None:
            stream.write(_header(tenant_id, month))
        async with conn.stream(statement, params, execution_options={"yield_per": 128}) as rows:
            async for row in rows:
                data = events.accept(list(row))
                if stream is not None:
                    stream.write(data)
    return dict(layout=layout, undated_roots=undated, **events.report())


@contextmanager
def _validation_sink(directory, recovery):
    """Check global ID uniqueness on disk without holding all event IDs in memory."""
    if recovery is not None:
        insert = f"INSERT INTO audit_logs VALUES ({','.join('?' for _ in COLUMNS)})"
        yield lambda row: recovery.execute(insert, row)
        return
    with TemporaryDirectory(dir=directory, prefix=".audit-ids-") as work:
        with closing(sqlite3.connect(Path(work) / "ids.db")) as ids:
            ids.execute("CREATE TABLE seen (id INTEGER PRIMARY KEY)")
            yield lambda row: ids.execute("INSERT INTO seen VALUES (?)", (row[0],))


def read_archive(path, tenant_id, month, recovery=None):
    """Authenticate first. Only a caller-owned empty scratch DB may receive plaintext."""
    events = Events(tenant_id, month)
    with authenticated_input(path) as stream:
        if stream.readline() != _header(tenant_id, month):
            raise ArchiveError("Unexpected tenant, month or archive format")
        with _validation_sink(path.parent, recovery) as store:
            for line in stream:
                row = json.loads(line)
                if not isinstance(row, list) or events.accept(row) != line:
                    raise ArchiveError("Inconsistent archived event")
                try:
                    store(row)
                except sqlite3.IntegrityError:
                    raise ArchiveError("Duplicate event ID or invalid event relationship") from None
    if not events.roots:
        raise ArchiveError("No monthly audit events to verify")
    return events.report()


def restore(path, tenant_id, month, target):
    # Only create a new offline database. No live database connection or SQL from the archive.
    with publish_new(target) as temp:
        with closing(sqlite3.connect(temp)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(_RECOVERY_TABLE)
            report = read_archive(path, tenant_id, month, db)
            db.execute("CREATE INDEX audit_time ON audit_logs(tenant_id, timestamp DESC, id DESC)")
            db.execute("CREATE INDEX audit_batch ON audit_logs(tenant_id, parent_event_id, id)")
            db.execute("CREATE INDEX audit_object ON audit_logs(tenant_id, resource_type, resource_id, id)")
            db.commit()
            check = Events(tenant_id, month)
            for row in db.execute("""SELECT * FROM audit_logs
                    ORDER BY coalesce(parent_event_id,id), (parent_event_id IS NOT NULL), id"""):
                check.accept(list(row))
            if (check.report() != report or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or db.execute("PRAGMA foreign_key_check").fetchone()):
                raise ArchiveError("Could not verify the recovered database")
    return report


async def live_report(tenant_id, month, stream=None):
    engine = source_engine()
    try:
        async with engine.connect() as conn:
            return await read_source(conn, tenant_id, month, stream)
    finally:
        await engine.dispose()


async def create_archive(path, tenant, month):
    """Publish a new file only after verifying its source digest."""
    with publish_new(path) as temp:
        with encrypted_output(temp) as stream:
            source = await live_report(tenant, month, stream)
        if not source["roots"]:
            raise ArchiveError("Refusing to create an empty archive")
        report = read_archive(temp, tenant, month)
        if report["sha256"] != source["sha256"]:
            raise ArchiveError("Archive readback does not match source")
        return dict(**source, archive_bytes=temp.stat().st_size)


async def execute(args):
    tenant, month = args.tenant_id, args.month
    if args.action == "archive" and args.apply:
        return await create_archive(args.file, tenant, month)
    if args.action in {"scan", "archive"}:
        return await live_report(tenant, month)
    if args.action == "restore" and args.apply:
        return restore(args.file, tenant, month, args.target)
    report = read_archive(args.file, tenant, month)
    if args.action == "compare":
        current = await live_report(tenant, month)
        report["matches_current"] = current["sha256"] == report["sha256"]
    return report


async def main(args):
    try:
        report = await execute(args)
    except ArchiveError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        # SQL, driver errors, archive paths and row values must not be in operator logs.
        raise SystemExit("Audit operation failed. Check source layout, permissions and file integrity") from None
    print(json.dumps(dict(action=args.action, applied=args.apply, **report), sort_keys=True))
    return int(report.get("matches_current") is False)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(parse_args())))
