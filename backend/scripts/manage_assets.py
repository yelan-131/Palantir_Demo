"""Tenant-scoped inventory, verified mirror and recovery of private originals.

Never change business rows or delete originals. Example from backend/:
python -m scripts.manage_assets --tenant-id 3 --kind forms --form-id 17
python -m scripts.manage_assets --tenant-id 3 --kind knowledge --action mirror --apply
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.core.database_domains import domains_enabled, fixed_table_sql
from app.services import asset_remote, asset_storage as storage, form_files


def _scope(tenant_id, kind, form_id, action, apply):
    if (kind not in {"forms", "knowledge"} or (kind == "forms") != (form_id is not None)
            or type(tenant_id) is not int or not 1 <= tenant_id <= 2**31 - 1
            or (form_id is not None and (type(form_id) is not int or not 1 <= form_id <= 2**31 - 1))
            or action not in {"scan", "mirror", "verify", "restore"}
            or (apply and action not in {"mirror", "restore"})):
        raise ValueError("Select one tenant and kind. Only forms require --form-id. Only mirror and restore can apply.")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", type=int, action="append", required=True)
    parser.add_argument("--kind", choices=["forms", "knowledge"], action="append", required=True)
    parser.add_argument("--form-id", type=int, action="append")
    parser.add_argument("--action", choices=["scan", "mirror", "verify", "restore"], action="append")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    for key in ("tenant_id", "kind", "form_id", "action"):
        values = getattr(args, key)
        if values:
            if len(values) != 1:
                parser.error("Specify each option only once")
            setattr(args, key, values[0])
    args.action = args.action or "scan"
    try:
        _scope(**vars(args))
    except ValueError as exc:
        parser.error(str(exc))
    return args


async def _catalog(sessions, tenant_id, kind, form_id):
    """Take a DB-only snapshot. Do not hold a transaction during filesystem/S3 I/O."""
    async with sessions.begin() as db:
        pg = db.get_bind().dialect.name == "postgresql"
        if pg:
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            await db.execute(text("SET LOCAL row_security = off"))

        def table(name):
            if pg and domains_enabled():
                return fixed_table_sql(name)
            return f'"{"public" if pg else "main"}"."{name}"'

        params = {"tenant": tenant_id, "form": form_id}
        if not await db.scalar(text(f"SELECT 1 FROM {table('tenants')} WHERE id=:tenant"), params):
            raise ValueError("Unknown tenant")
        if kind == "forms":
            if not await db.scalar(text(f"""
                SELECT 1 FROM {table('forms')} WHERE tenant_id=:tenant AND id=:form
            """), params):
                raise ValueError("Unknown form for this tenant")
            fields = await db.scalars(text(f"""
                SELECT field_name FROM {table('form_fields')} WHERE tenant_id=:tenant AND form_id=:form
            """), params)
            return {hashlib.sha256(name.encode()).hexdigest()[:24] for name in fields}
        docs = table("knowledge_documents")
        # Old flat filenames do not encode their tenant. Refuse ambiguous ownership.
        selected = (await db.execute(text(f"""
            SELECT source_path, count(*) AS refs FROM {docs}
            WHERE tenant_id=:tenant GROUP BY source_path
        """), params)).all()
        identities = {storage.source_identity(path) for path, _ in selected if path}
        shared = set()
        if identities:
            # Compare even malformed aliases, but retain only collisions in this tenant's scope.
            paths = await db.stream_scalars(text(f"""
                SELECT source_path FROM {docs}
                WHERE source_path IS NOT NULL AND (tenant_id IS NULL OR tenant_id<>:tenant)
            """).execution_options(yield_per=500), params)
            async for path in paths:
                identity = storage.source_identity(path)
                if identity in identities:
                    shared.add(identity)
        return [(path, refs, bool(path and storage.source_identity(path) in shared))
                for path, refs in selected]


def _folders(path):
    if path.is_symlink():
        raise ValueError("Refusing a symlinked directory")
    return path.iterdir() if path.exists() else ()


def _forms(tenant, form, fields, counts):
    root = Path(settings.FORM_FILE_STORAGE_DIR).absolute()
    if root.is_symlink() or (root / str(tenant)).is_symlink():
        raise ValueError("Invalid form storage root")
    for directory in _folders(root / str(tenant) / str(form)):
        if directory.is_symlink() or not directory.is_dir() or directory.name not in fields:
            counts["unrecognized"] += 1
            continue
        file_ids = set()
        for item in directory.iterdir():
            match = re.fullmatch(r"([0-9a-f]{32})(?:\.json|\.mf\.json)?", item.name)
            if not match:
                counts["unrecognized"] += 1
            else:
                file_ids.add(match[1])
        for file_id in sorted(file_ids):
            try:
                asset = storage.form_asset_by_hash(tenant, form, directory.name, file_id)
                info, asset = form_files.read_info(asset)
            except (HTTPException, storage.AssetError):
                counts["invalid_descriptor"] += 1
                continue
            yield asset, info["size"]


def _knowledge(tenant, catalog, counts):
    known = set()
    for path, refs, shared in catalog:
        if not path:
            counts["no_reference"] += refs
            continue
        if shared:
            counts["ambiguous"] += refs
            continue
        try:
            asset = storage.knowledge_asset(tenant, path)
        except storage.AssetError:
            counts["unrecognized"] += refs
            continue
        counts["duplicate_references"] += refs - 1
        known.update((asset.path, asset.receipt))
        yield asset, None
    root = Path(settings.KNOWLEDGE_STORAGE_DIR).absolute()
    if root.is_symlink() or (root / "tenants").is_symlink():
        raise ValueError("Invalid knowledge storage root")
    folder = root / "tenants" / str(tenant)
    for marker in _folders(folder):
        if not re.fullmatch(r"[0-9a-f]{32}\.pending", marker.name):
            continue
        original = marker.with_suffix("")
        if original in known:
            # The database is authoritative, including after a late successful commit.
            if marker.is_file() and not marker.is_symlink():
                known.add(marker)
            continue
        try:
            pending = storage.knowledge_asset(tenant, str(original))
            if storage.pending_upload(pending):
                counts["pending_review"] += 1
                known.update((pending.path, pending.receipt, marker))
        except storage.AssetError:
            pass  # Invalid or damaged pairs remain unreferenced issues below.
    # Never guess which tenant owns an unreferenced historical flat file.
    for item in _folders(folder):
        if item not in known:
            counts["unreferenced_files"] += 1


def _process(asset, size, action, apply, counts):
    receipt = storage.receipt_for(asset, size)
    if action == "restore" and not asset.path.exists():
        if not receipt or not receipt.mirrored:
            counts["missing"] += 1
            return
        if apply:
            if storage.restore_missing(asset, size):
                counts["restored"] += 1
        else:
            storage.fetch(asset, receipt)
            counts["recoverable"] += 1
        counts["bytes"] += receipt.size
        return
    if action == "mirror" and apply:
        checked = storage.register(asset, mirror=True, size=size)
        counts["mirrored"] += 1
    else:
        checked = storage.inspect_local(asset, size)
        if action == "verify":
            if not checked.mirrored:
                counts["not_mirrored"] += 1
                return
            storage.fetch(asset, checked)
            counts["verified"] += 1
        else:
            counts["local_ok"] += 1
    counts["bytes"] += checked.size


async def manage_assets(sessions, *, tenant_id, kind, form_id=None, action="scan", apply=False):
    _scope(tenant_id, kind, form_id, action, apply)
    if action in {"verify", "restore"} or (apply and action == "mirror"):
        asset_remote.validate_settings()
    catalog = await _catalog(sessions, tenant_id, kind, form_id)
    counts = Counter(assets=0, bytes=0)
    items = (_forms(tenant_id, form_id, catalog, counts) if kind == "forms"
             else _knowledge(tenant_id, catalog, counts))
    for asset, size in items:
        counts["assets"] += 1
        try:
            await asyncio.to_thread(_process, asset, size, action, apply, counts)
        except storage.AssetError as exc:
            counts[{404: "missing", 409: "mismatch"}.get(exc.status_code, "unavailable")] += 1
    if not counts["assets"] and action != "scan":
        # A missing form volume looks like an empty form. Never certify an empty batch.
        counts["empty_batch"] = 1
    failures = {"empty_batch", "missing", "mismatch", "unavailable", "invalid_descriptor", "unrecognized",
                "ambiguous", "not_mirrored", "unreferenced_files"}
    return dict(tenant_id=tenant_id, kind=kind, form_id=form_id, action=action, applied=apply,
                issues=sum(counts[key] for key in failures), counts=dict(counts))


async def main(args):
    if settings.DATABASE_BACKEND.lower() == "sqlite":
        path = Path(settings.SQLITE_DB_PATH or Path(__file__).resolve().parents[1] / "manufoundry.db")
        url = f"sqlite+aiosqlite:///{path.resolve().as_uri()}?mode=ro&uri=true"
    else:
        url = settings.DATABASE_URL
    engine = create_async_engine(url, hide_parameters=True)
    try:
        report = await manage_assets(async_sessionmaker(engine), **vars(args))
        print(json.dumps(report, sort_keys=True))
        return int(bool(report["issues"]))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main(parse_args())))
    except Exception:
        raise SystemExit("Asset inventory failed. Check tenant, storage and database access.") from None
