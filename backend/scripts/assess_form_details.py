"""Read-only sizing of embedded editable tables against the latest publication.

From backend/ run python -m scripts.assess_form_details --tenant-id 3 --form-id 42.
Array item counts include malformed rows. Invalid arrays count affected parents,
not individual cells. No payloads, record identifiers or labels are printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.core.database_domains import domains_enabled, fixed_table_sql, physical_table_sql
from app.services.form_control_validation import validate
from app.services.form_engine.naming import (
    PHYSICAL_FORM_STORAGE_MODES, _physical_column_name, _validate_physical_table_name,
)
from app.services.form_engine.physical import _SYSTEM_COLUMNS, _domain_table_catalog
from app.services.form_runtime import _field_proxy_from_payload


class AssessmentError(ValueError):
    """A message safe to print, without record values or SQL parameters."""


def _check_args(tenant_id, form_id, batch_size):
    for key, number, limit in (("tenant-id", tenant_id, 2**31 - 1), ("form-id", form_id, 2**31 - 1),
                               ("batch-size", batch_size, 1000)):
        if type(number) is not int or not 1 <= number <= limit:
            raise AssessmentError(f"--{key} must be between 1 and {limit}")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant-id", required=True, type=int, action="append")
    parser.add_argument("--form-id", required=True, type=int, action="append")
    parser.add_argument("--batch-size", type=int, default=200)
    args = parser.parse_args(argv)
    if len(args.tenant_id) != 1 or len(args.form_id) != 1:
        parser.error("Specify exactly one tenant and one form")
    args.tenant_id, args.form_id = args.tenant_id[0], args.form_id[0]
    try:
        _check_args(**vars(args))
    except AssessmentError as exc:
        parser.error(str(exc))
    return args


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _finite(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _decode(raw):
    # Cast to text before decoding so duplicate keys and malformed SQLite JSON
    # can be counted without failing the entire batch or picking the last value.
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_finite, parse_float=_finite)


def _relation(name, postgres, *, physical=False):
    sql = physical_table_sql(name) if physical else fixed_table_sql(name)
    if not postgres:
        return f'"main"."{name}"'
    return sql if domains_enabled() else f'"public"."{sql}"'


async def _publication(db, postgres, params):
    form = (await db.execute(text(f"""
        SELECT f.storage_mode, f.table_name, v.version, CAST(v.snapshot AS TEXT) AS snapshot
        FROM {_relation('forms', postgres)} f
        JOIN {_relation('tenants', postgres)} t ON t.id = f.tenant_id
        JOIN {_relation('form_versions', postgres)} v ON v.tenant_id = f.tenant_id AND v.form_id = f.id
        WHERE f.tenant_id = :tenant AND f.id = :form AND v.status IN ('published', 'active')
        ORDER BY v.version DESC LIMIT 1
    """), params)).first()
    if not form:
        raise AssessmentError("No registered form with a publication in this tenant")
    try:
        snapshot = _decode(form.snapshot)
        owner = snapshot.get("form", {})
        if (owner.get("id", params["form"]) != params["form"]
                or owner.get("tenant_id", params["tenant"]) != params["tenant"]
                or not isinstance(snapshot["fields"], list)):
            raise ValueError
        fields = []
        for item in snapshot["fields"]:
            if item.get("archived"):
                continue
            if (item.get("form_id", params["form"]) != params["form"]
                    or item.get("tenant_id", params["tenant"]) != params["tenant"]
                    or not isinstance(item["field_name"], str)):
                raise ValueError
            fields.append(_field_proxy_from_payload(item))
        details = [f for f in fields if (f.ui_config or {}).get("controlType") == "editable-table"]
        for field in details:
            columns = field.ui_config["typeSettings"]["columns"]
            if (field.field_type != "json" or type(field.id) is not int or field.id < 1 or not field.field_name
                    or not isinstance(columns, list) or not columns
                    or len({c["key"] for c in columns}) != len(columns)
                    or any(not isinstance(c["key"], str) or not c["key"]
                           or c["type"] not in {"string", "number", "boolean"} for c in columns)):
                raise ValueError
            for column in columns:
                # The shared validator formats errors with labels absent in some old snapshots.
                column.setdefault("label", "")
        if len({f.field_name for f in fields}) != len(fields) or len({f.id for f in details}) != len(details):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise AssessmentError("Invalid or ambiguous published field definitions") from None
    return form, fields, details


async def _columns(db, name, postgres):
    if postgres:
        tables, indexes = await _domain_table_catalog(db, [name])
        if name in tables and any(i.is_primary and i.usable and list(i.key_columns) == ["id"]
                                  for i in indexes[name].values()):
            return set(tables[name].columns)
    else:
        rows = (await db.execute(text("""
            SELECT name, pk FROM pragma_table_info(:name, 'main')
            WHERE EXISTS (SELECT 1 FROM main.sqlite_master WHERE name = :name AND type = 'table')
        """), {"name": name})).all()
        if [r.name for r in rows if r.pk] == ["id"]:
            return {r.name for r in rows}
    raise AssessmentError("Missing, inaccessible or incompatible record table")


async def _source(db, postgres, params, form, fields, details):
    # Materialization keeps old dynamic data. Follow only the current registry.
    if form.storage_mode == "dynamic" and not form.table_name:
        name = "dynamic_records"
        if not {"tenant_id", "form_id", "data", "deleted_at"} <= await _columns(db, name, postgres):
            raise AssessmentError("Incomplete dynamic record table")
        return _relation(name, postgres), ["CAST(data AS TEXT)"] if details else [], " AND form_id = :form"
    if form.storage_mode not in PHYSICAL_FORM_STORAGE_MODES or not form.table_name:
        raise AssessmentError("Ambiguous storage binding")
    try:
        name = _validate_physical_table_name(params["tenant"], form.table_name)
        table = _relation(name, postgres, physical=True)
        columns = [_physical_column_name(f.field_name) for f in fields]
        needed = [_physical_column_name(f.field_name) for f in details]
    except (HTTPException, ValueError):
        raise AssessmentError("Invalid physical storage binding") from None
    owners = await db.scalar(text(f"""
        SELECT COUNT(*) FROM {_relation('forms', postgres)}
        WHERE tenant_id = :tenant AND table_name = :name
    """), {"tenant": params["tenant"], "name": name})
    if owners != 1 or any(columns.count(c) != 1 or c in _SYSTEM_COLUMNS or len(c) > 63 for c in needed):
        raise AssessmentError("Ambiguous physical registration or detail column")
    if not (_SYSTEM_COLUMNS | set(needed)) <= await _columns(db, name, postgres):
        raise AssessmentError("Missing system or published detail columns")
    return table, [f'CAST("{column}" AS TEXT)' for column in needed], ""


def _counts():
    return dict(missing_or_null=0, empty_arrays=0, nonempty_arrays=0, array_items=0, max_rows=0,
                invalid_json=0, not_array=0, invalid_arrays=0)


def _measure(counts, field, value, physical):
    if physical and value is not None:
        try:
            value = _decode(value)
        except (ValueError, TypeError, RecursionError):
            counts["invalid_json"] += 1
            return False
    if value is None:
        counts["missing_or_null"] += 1
        return not field.required
    if not isinstance(value, list):
        counts["not_array"] += 1
        return False
    counts["nonempty_arrays" if value else "empty_arrays"] += 1
    counts["array_items"] += len(value)
    counts["max_rows"] = max(counts["max_rows"], len(value))
    if not value and field.required:
        counts["invalid_arrays"] += 1
        return False
    try:
        validate(value, field)
    except HTTPException:
        counts["invalid_arrays"] += 1
        return False
    return True


async def assess_form_details(sessions, *, tenant_id: int, form_id: int, batch_size: int = 200):
    _check_args(tenant_id, form_id, batch_size)
    params = {"tenant": tenant_id, "form": form_id}
    async with sessions() as db:
        dialect = db.get_bind().dialect.name
        if dialect not in {"sqlite", "postgresql"}:
            raise AssessmentError("Unsupported database")
        postgres = dialect == "postgresql"
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY" if postgres else "BEGIN"))
        if postgres:
            # Fail instead of returning an incomplete count if row policies hide data.
            await db.execute(text("SET LOCAL row_security = off"))
        form, fields, details = await _publication(db, postgres, params)
        table, projection, condition = await _source(db, postgres, params, form, fields, details)
        physical = form.storage_mode in PHYSICAL_FORM_STORAGE_MODES
        records = {k: dict(total=0, invalid_payloads=0, with_issues=0) for k in ("active", "deleted")}
        metrics = [dict(field_id=f.id, columns=len(f.ui_config["typeSettings"]["columns"]),
                        active=_counts(), deleted=_counts()) for f in details]
        columns = ", ".join(["deleted_at IS NOT NULL", *projection])
        rows = await db.stream(text(f"""
            SELECT {columns} FROM {table} WHERE tenant_id = :tenant{condition} ORDER BY id
        """), params, execution_options={"yield_per": batch_size})
        async for batch in rows.partitions(batch_size):
            for row in batch:
                group = "deleted" if row[0] else "active"
                current = records[group]
                current["total"] += 1
                if not physical and details:
                    try:
                        data = _decode(row[1])
                        if not isinstance(data, dict):
                            raise ValueError
                    except (ValueError, TypeError, RecursionError):
                        current["invalid_payloads"] += 1
                        current["with_issues"] += 1
                        continue
                valid = True
                for index, field in enumerate(details):
                    value = row[index + 1] if physical else data.get(field.field_name)
                    if not _measure(metrics[index][group], field, value, physical):
                        valid = False
                current["with_issues"] += int(not valid)
    blockers = []
    if not physical:
        blockers.append("requires_physical_parent")
    if not details:
        blockers.append("no_editable_tables")
    if any(r["with_issues"] for r in records.values()):
        blockers.append("review_invalid_records")
    return dict(mode="read-only", tenant_id=tenant_id, form_id=form_id, published_version=form.version,
                storage_mode=form.storage_mode, records=records, fields=metrics, pilot_blockers=blockers)


async def main(args):
    if settings.DATABASE_BACKEND.lower() == "sqlite":
        path = Path(settings.SQLITE_DB_PATH or Path(__file__).resolve().parents[1] / "manufoundry.db")
        # mode=ro also prevents accidentally creating a new database file.
        url = f"sqlite+aiosqlite:///{path.resolve().as_uri()}?mode=ro&uri=true"
    else:
        url = settings.DATABASE_URL
    engine = create_async_engine(url, hide_parameters=True)
    try:
        report = await assess_form_details(async_sessionmaker(engine), **vars(args))
        print(json.dumps(report, sort_keys=True))
    except AssessmentError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(f"{type(exc).__name__}: assessment failed. Check schema and read access.") from None
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
