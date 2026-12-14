"""Repair text encoding artifacts in platform configuration tables.

Preview one tenant with --tenant-id N. Use --form-id M to narrow the repair
and enable the one-off material form label correction. Only --apply writes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sqlalchemy import select

from app.models.relational import Form, FormVersion


UNICODE_ESCAPE_RE = re.compile(r"(?<!\\)(?:\\u[0-9a-fA-F]{4})+")


def decode_literal_unicode_escapes(value: str) -> str:
    # Decode only escape runs, preserving adjacent Unicode and other backslashes.
    def decode(match):
        decoded = json.loads('"' + match.group() + '"')
        if "\x00" in decoded or any(0xD800 <= ord(char) <= 0xDFFF for char in decoded):
            return match.group()
        return decoded

    return UNICODE_ESCAPE_RE.sub(decode, value)


def repair_text(value: Any, *, form_code: str | None = None) -> tuple[Any, bool]:
    if isinstance(value, str):
        next_value = decode_literal_unicode_escapes(value)
        if next_value == "????" and form_code == "ai_material_master_form_5":
            next_value = "业务信息"
        return next_value, next_value != value
    if isinstance(value, list):
        changed = False
        next_items = []
        for item in value:
            next_item, item_changed = repair_text(item, form_code=form_code)
            changed = changed or item_changed
            next_items.append(next_item)
        return next_items, changed
    if isinstance(value, dict):
        changed = False
        next_dict = {}
        for key, item in value.items():
            next_item, item_changed = repair_text(item, form_code=form_code)
            changed = changed or item_changed
            next_dict[key] = next_item
        return next_dict, changed
    return value, False


async def repair(db, *, tenant_id: int, form_id: int | None = None, apply: bool = False) -> dict:
    if tenant_id <= 0 or (form_id is not None and form_id <= 0):
        raise ValueError("Tenant and form IDs must be positive")
    forms_query = select(Form).where(Form.tenant_id == tenant_id)
    if form_id is not None:
        forms_query = forms_query.where(Form.id == form_id)
    forms = (await db.scalars(forms_query.with_for_update() if apply else forms_query)).all()
    if form_id is not None and not forms:
        raise ValueError("Form not found in the selected tenant")

    # The historic label patch requires an explicitly selected, verified form.
    # Never infer ownership from a code embedded in the version snapshot.
    patch_code = forms[0].code if form_id is not None else None
    changed_forms = 0
    changed_versions = 0
    for form in forms:
        if not isinstance(form.config, dict):
            continue
        next_config, changed = repair_text(form.config, form_code=patch_code)
        if changed:
            changed_forms += 1
            if apply:
                form.config = next_config

    versions_query = select(FormVersion).where(
        FormVersion.tenant_id == tenant_id, FormVersion.form_id.in_([form.id for form in forms]),
    )
    versions = await db.scalars(versions_query.with_for_update() if apply else versions_query)
    for version in versions:
        next_snapshot, snapshot_changed = repair_text(version.snapshot, form_code=patch_code)
        next_report, report_changed = repair_text(version.impact_report, form_code=patch_code)
        if snapshot_changed or report_changed:
            changed_versions += 1
        if apply:
            if snapshot_changed:
                version.snapshot = next_snapshot
            if report_changed:
                version.impact_report = next_report
    return {"mode": "apply" if apply else "dry-run", "tenant_id": tenant_id, "form_id": form_id,
            "changed_forms": changed_forms, "changed_versions": changed_versions}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", type=int, action="append", required=True)
    parser.add_argument("--form-id", type=int, action="append")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    for field in ("tenant_id", "form_id"):
        ids = getattr(args, field)
        if ids is not None:
            if len(ids) != 1 or ids[0] <= 0:
                parser.error(f"Use one positive --{field.replace('_', '-')}")
            setattr(args, field, ids[0])
    return args


async def main(args) -> None:
    from app.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        report = await repair(db, tenant_id=args.tenant_id, form_id=args.form_id, apply=args.apply)
        if args.apply:
            await db.commit()
    print(json.dumps(report))


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
