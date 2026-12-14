"""Plan, run, supervise or inspect a single tenant's audit lifecycle.

Run from backend with --tenant-id N --policy FILE --root /private/archive.
Default plan reads only. Both run and watch require --apply and an enabled policy.
No command modifies the source database, removes copies or expires versions.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from scripts import audit_archive, history_profile
from scripts.audit_inventory import inventory
from scripts.history_snapshot import source_engine, valid_id
from scripts.retention_policy import load_policy
from scripts.retention_store import StoreError, locked


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _source_id():
    from app.config import settings

    backend = settings.DATABASE_BACKEND.lower()
    if backend == "postgresql":
        source = [backend, settings.POSTGRES_HOST, settings.POSTGRES_PORT, settings.POSTGRES_DB]
    elif backend == "sqlite" and settings.SQLITE_DB_PATH:
        source = [backend, str(Path(settings.SQLITE_DB_PATH).resolve())]
    else:
        raise StoreError("explicit_database_required")
    return hashlib.sha256(json.dumps(source).encode()).hexdigest()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", type=int, required=True, action="append")
    parser.add_argument("--policy", type=Path, required=True, action="append")
    parser.add_argument("--root", type=Path, required=True, action="append")
    parser.add_argument("--action", choices=["plan", "status", "run", "watch"], action="append")
    parser.add_argument("--interval-hours", type=int, action="append")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    for name, values in vars(args).items():
        if isinstance(values, list):
            if len(values) != 1:
                parser.error("Specify each option once")
            setattr(args, name, values[0])
    args.action = args.action or "plan"
    if not valid_id(args.tenant_id):
        parser.error("Specify a positive 32-bit tenant ID")
    if args.apply != (args.action in ("run", "watch")):
        parser.error("Only run and watch require and accept --apply")
    if args.interval_hours is not None and (args.action != "watch" or not 1 <= args.interval_hours <= 168):
        parser.error("Use --interval-hours 1..168 for watch only")
    return args


def _plan(policy, today, audit, entries):
    months = {}
    eligible = []
    for month in sorted(audit["months"].keys() | entries.keys()):
        tier = policy.tier(month, today)
        counts = audit["months"].get(month)
        previous = entries.get(month, {})
        months[month] = dict(tier=tier, source=counts, copies=len(previous.get("copies", {})))
        if counts and tier in ("cold", "review"):
            # Never attempted months first, then oldest attempt (including failures).
            eligible.append((previous.get("attempt", 0), month))
    batch = [m for _, m in sorted(eligible)[:policy.batch_months]]
    return dict(months=months, batch=batch,
                review_months=[m for m, item in months.items() if item["tier"] == "review"],
                never_archived=sum(not entries.get(m, {}).get("current") for _, m in eligible),
                absent_source=[m for m, item in months.items() if not item["source"]],
                undated_roots=audit["undated_roots"], unresolved_details=audit["unresolved_details"])


async def _inspect(policy, today, entries):
    engine = source_engine()
    try:
        async with engine.connect() as conn:
            audit = await inventory(conn, policy.tenant_id)
            history = await history_profile.profile(conn, tenant_id=policy.tenant_id)
    finally:
        await engine.dispose()
    return dict(layout=audit["layout"], audit=_plan(policy, today, audit, entries),
                history=policy.history(history, today))


def _check_copy(store, tenant, month, entry, digest):
    """Account for every readback, including reuse after rollback or interrupted publish."""
    entry.setdefault("last_checks", {})[digest] = entry["attempt"]
    failed = entry.setdefault("invalid_copies", [])
    try:
        size = store.size(month, digest)
        if entry["copies"].get(digest, size) != size:
            raise StoreError("copy_size_mismatch")
        path = store.file(month, digest)
        if audit_archive.read_archive(path, tenant, month)["sha256"] != digest:
            raise StoreError("copy_digest_mismatch")
    except Exception:
        if digest not in failed:
            failed.append(digest)
        return None
    if digest in failed:
        failed.remove(digest)
    return size


def _check_generations(store, tenant, month, entry):
    """Check known generations even while a pending copy or other month is damaged."""
    current = entry.get("current")
    if current:
        checked = entry.get("last_checks", {})
        older = entry["copies"].keys() - {current}
        _check_copy(store, tenant, month, entry, current)
        if older:
            digest = min(older, key=lambda key: (checked.get(key, 0), key))
            _check_copy(store, tenant, month, entry, digest)

    pending = entry.get("pending")
    if pending:
        # A crash can leave a verified file linked before its catalogue entry was saved.
        path = store.file(month, pending)
        if path.exists() or path.is_symlink() or pending in entry.get("invalid_copies", []):
            size = _check_copy(store, tenant, month, entry, pending)
            if size is not None:
                entry["copies"][pending] = size
                entry["current"] = pending
                del entry["pending"]
        else:
            del entry["pending"]  # stopped before publication
        store.save()
    if entry.get("invalid_copies"):
        raise StoreError("copy_integrity_failed")
    return pending


async def _process(store, tenant, month, entry, *, check_only):
    """Reconcile late writes by content, keeping every previous generation."""
    pending = _check_generations(store, tenant, month, entry)
    if check_only:
        return "checked_only"
    if entry.get("current"):
        digest = entry["current"]
        current = await audit_archive.live_report(tenant, month)
        if current["sha256"] == digest:
            return "reused" if pending == digest else "verified"

    with tempfile.TemporaryDirectory(dir=store.directory, prefix=".building-") as tmp:
        scratch = Path(tmp) / "verified.mfa"
        result = await audit_archive.create_archive(scratch, tenant, month)
        digest = result["sha256"]
        if digest in entry["copies"]:
            # Existing content is never a new publication. Require a successful readback.
            if _check_copy(store, tenant, month, entry, digest) is None:
                raise StoreError("copy_integrity_failed")
            entry["current"] = digest
            return "reused"
        entry["pending"] = digest
        store.save()
        try:
            size = store.publish(scratch, month, digest)
            action = "created"
        except FileExistsError:
            # A matching file can be adopted only after scope and content verification.
            size = _check_copy(store, tenant, month, entry, digest)
            if size is None:
                raise StoreError("copy_integrity_failed")
            action = "reused"
        entry["copies"][digest] = size
        entry["current"] = digest
        del entry["pending"]
        return action


async def _batch(store, policy, report):
    state = store.data
    results = {}
    report["results"] = results
    for month in report["audit"]["batch"]:
        entry = state["months"].setdefault(month, {"copies": {}})
        state["sequence"] += 1
        entry.update(attempt=state["sequence"], checked_at=_now(), outcome="interrupted")
        store.save()
        try:
            outcome = await _process(store, policy.tenant_id, month, entry,
                                     check_only=report["status"] == "blocked")
        except Exception:
            # Do not include exception text. A driver may disclose SQL, paths or values.
            outcome = "failed"
        entry.update(outcome=outcome, checked_at=_now())
        results[month] = outcome
        store.save()


async def execute(args, *, today=None, policy=None):
    # A managed watcher has already pinned its policy under the request lock.
    if policy is None:
        policy = load_policy(args.policy)
    if policy.tenant_id != args.tenant_id:
        raise StoreError("tenant_mismatch")
    today = today or date.today()
    report = dict(tenant_id=policy.tenant_id, as_of=today.isoformat(), action=args.action,
                  enabled=policy.enabled, status="ok")
    if args.apply and not policy.enabled:
        return dict(report, status="disabled")
    with locked(args.root, policy.tenant_id, write=args.apply) as store:
        state = store.data if store else {}
        entries = state.get("months", {})
        faults = store.faults() if store else {}
        report["damaged_or_missing"] = sorted(faults)
        # Record every failed stat, even if the monthly budget excludes this digest.
        # Restoring the length alone must never lift an integrity failure.
        for month, digests in faults.items():
            entry = entries[month]
            entry["invalid_copies"] = sorted(set(entry.get("invalid_copies", [])) | set(digests))
        unfinished = [m for m, e in entries.items()
                      if e["outcome"] in ("failed", "interrupted") or e.get("invalid_copies")]
        if args.action == "status":
            last = state.get("last_run")
            if faults or unfinished or (last and last["status"] != "ok"):
                report["status"] = "attention"
            return dict(report, last_run=last, months=entries)
        started = _now()
        try:
            source = _source_id()
            if state.get("source_id", source) != source:
                raise StoreError("source_mismatch")
            report.update(await _inspect(policy, today, entries))
        except Exception as exc:
            reason = str(exc) if isinstance(exc, StoreError) else "inventory_failed"
            if args.apply:
                state["last_run"] = dict(started_at=started, finished_at=_now(), status=reason)
                store.save()
            raise StoreError(reason) from None
        plan = report["audit"]
        if faults or plan["unresolved_details"] or plan["absent_source"]:
            report["status"] = "blocked"
            # Stop new publications, but keep inspecting existing copies on a fair rotation.
            candidates = sorted(
                (entry["attempt"], month) for month, entry in entries.items()
                if (entry["copies"] or entry.get("pending"))
                and plan["months"][month]["tier"] in ("cold", "review")
            )
            plan["batch"] = [m for _, m in candidates[:policy.batch_months]]
        if args.apply:
            state["source_id"] = source
            state["last_run"] = dict(started_at=started, status="running")
            store.save()
            await _batch(store, policy, report)
        report["failed_verification"] = sorted(m for m, e in entries.items() if e.get("invalid_copies"))
        if report["status"] == "ok" and (
            plan["undated_roots"] or report["failed_verification"]
            or any(e["outcome"] in ("failed", "interrupted") for e in entries.values())
        ):
            report["status"] = "attention"
        if args.apply:
            state["last_run"].update(status=report["status"], finished_at=_now(),
                                     results=report["results"])
            store.save()
        return report


async def main(args):
    if args.action == "watch" and args.apply and "AUDIT_OPERATIONS_DIR" in os.environ:
        from scripts.retention_worker import watch
        return await watch(args, Path(os.environ["AUDIT_OPERATIONS_DIR"]), execute)
    while True:
        try:
            result = await execute(args)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, StoreError) else "check_policy_key_storage_and_source"
            result = dict(tenant_id=args.tenant_id, status="failed", reason=reason)
        print(json.dumps(result, sort_keys=True), flush=True)
        if args.action != "watch":
            return int(result["status"] not in ("ok", "disabled"))
        await asyncio.sleep((args.interval_hours or 24) * 3600)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(parse_args())))
