"""Row identity, checked compatibility projections and batched writes for opt-in forms.

The caller owns the transaction and locks the parent before changing an existing
document. The application never trusts a child table name or parent ID from a client.
"""
from __future__ import annotations

import json

from fastapi import HTTPException
from sqlalchemy import text

from app.core.database_domains import domains_enabled, physical_table_sql
from app.services.form_engine.detail_schema import detail_shape, detail_table_name, embedded_array
from app.services.form_engine.naming import _physical_column_name
from app.services.form_runtime import _field_proxy_from_payload

_CONFLICT = "单据版本已变化，请刷新后重新确认"
_LAYOUT = "明细存储与发布结构不一致，请先核对表单和明细表"
_DRIFT = "单据与明细数据不一致，请先核对明细或刷新重试"


def require_row_version(record: dict, expected: int | None) -> None:
    if record.get("row_version") != expected or (expected is not None and type(expected) is not int):
        raise HTTPException(409, _CONFLICT)


def _fields(fields):
    return [f for f in fields if not f.archived and (f.ui_config or {}).get("controlType") == "editable-table"]


def _table(form, field):
    return physical_table_sql(detail_table_name(form.tenant_id, form.id, field.id))


async def checked_fields(db, form, fields, *, publishing=False):
    registration = (await db.execute(text("""
        SELECT base_table_name, config, part_count, status
        FROM studio.form_physical_tables WHERE tenant_id=:tenant AND form_id=:form
          AND status IN ('detail_v1','detail_paused')
    """), {"tenant": form.tenant_id, "form": form.id})).first()
    if not registration and publishing:
        return []
    details = _fields(fields)
    try:
        current = [{"field_id": f.id, "name": f.field_name, "columns": f.ui_config["typeSettings"]["columns"]}
                   for f in details]
        if (not registration or registration.base_table_name != form.table_name
                or (not publishing and registration.status != "detail_v1")
                or not details or len(details) != registration.part_count
                or any(f.field_type != "json" for f in details)
                or detail_shape({"fields": current}) != detail_shape(registration.config)):
            raise HTTPException(409, _LAYOUT)
    except (KeyError, TypeError, AttributeError):
        raise HTTPException(409, _LAYOUT) from None
    return details


async def check_publication(db, form, snapshot):
    if domains_enabled() and form.table_name:
        fields = [_field_proxy_from_payload(item) for item in snapshot["fields"]]
        await checked_fields(db, form, fields, publishing=True)


def publication_version(fields):
    version = getattr(fields[0], "published_version", None) if fields else None
    if not version:
        raise HTTPException(409, _LAYOUT)
    return version


def _encoded(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError):
        raise HTTPException(422, "明细必须是有效的 JSON 数据") from None


def _lines(value):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(line, dict) for line in value):
        raise HTTPException(422, "明细必须是对象数组")
    _encoded(value)
    return value


async def hydrate(db, form, fields, batch):
    """One ordered query per visible detail field for the entire page, never per row."""
    if not batch or "row_version" not in batch[0]:
        return
    by_id = {record["id"]: record for record in batch}
    for record in batch:
        record["detail_row_ids"] = {}
    for field in await checked_fields(db, form, fields):
        name = field.field_name
        if name not in batch[0]["data"]:
            continue
        # READ COMMITTED can advance between the parent and child queries. Verify
        # the version in the very same snapshot as the IDs, including empty sets.
        column = _physical_column_name(name)
        embedded = embedded_array({"name": name})
        rows = await db.execute(text(f"""
            SELECT p.id, p.mf_row_version, d.ids, d.items,
                   CASE WHEN p."{column}" IS NULL OR pg_input_is_valid(p."{column}", 'jsonb')
                        THEN {embedded} = COALESCE(d.items, '[]'::jsonb) ELSE false END AS matches,
                   d.contiguous
            FROM {physical_table_sql(form.table_name)} p
            CROSS JOIN LATERAL (
                SELECT array_agg(id ORDER BY line_no) AS ids, jsonb_agg(payload ORDER BY line_no) AS items,
                       count(*) = 0 OR (min(line_no) = 1 AND max(line_no) = count(*)) AS contiguous
                FROM {_table(form, field)} WHERE tenant_id = p.tenant_id AND parent_id = p.id
                  AND deleted_at IS NULL
            ) d
            WHERE p.tenant_id=:tenant AND p.id=ANY(CAST(:ids AS int[]))
        """), {"tenant": form.tenant_id, "ids": list(by_id)})
        seen = set()
        for row in rows:
            record = by_id[row.id]
            require_row_version(record, row.mf_row_version)
            if not row.matches or not row.contiguous:
                raise HTTPException(409, _DRIFT)
            seen.add(row.id)
            record["detail_row_ids"][name] = row.ids or []
            # Keep the distinction between a missing value and an explicit [].
            if record["data"][name] is not None:
                record["data"][name] = row.items or []
        if seen != by_id.keys():
            raise HTTPException(409, _DRIFT)


def validate_create(fields, data, incoming):
    for field in fields:
        name = field.field_name
        lines = _lines(data.get(name))
        rules = field.ui_config["typeSettings"]
        if lines and name in incoming and rules.get("allowAdd") is False:
            raise HTTPException(403, "此明细不允许新增行")


def merge_line_updates(locked, body):
    """Treat each retained row as a patch. Explicit null clears a cell."""
    data = dict(body.data or {})
    for name, ids in (getattr(body, "detail_row_ids", None) or {}).items():
        if name not in locked["detail_row_ids"] or name not in data:
            raise HTTPException(422, "明细行标识必须与已提交的明细字段对应")
        lines = _lines(data[name])
        if len(ids) != len(lines):
            raise HTTPException(422, "明细与行标识数量不一致")
        prior = dict(zip(locked["detail_row_ids"][name], locked["data"][name] or [], strict=True))
        if any(i is not None and i not in prior for i in ids):
            raise HTTPException(409, "明细行标识不匹配")
        if lines:
            data[name] = [{**prior.get(i, {}), **line} for i, line in zip(ids, lines)]
    return data


def plan_update(locked, body, projected, states, fields):
    """All old IDs must be either retained once or explicitly removed once."""
    provided = getattr(body, "detail_row_ids", None) or {}
    deleted = getattr(body, "deleted_detail_row_ids", None) or {}
    original = locked.get("detail_row_ids", {})
    incoming = body.data or {}
    if (provided.keys() | deleted.keys()) - (original.keys() & incoming.keys()):
        raise HTTPException(422, "明细行标识必须与已提交的明细字段对应")
    planned = {}
    settings = {f.field_name: f.ui_config["typeSettings"] for f in _fields(fields)}
    for name, old in original.items():
        if name not in incoming:
            continue
        changed = _encoded(incoming[name]) != _encoded(locked["data"][name])
        if not changed and name not in provided and name not in deleted:
            continue
        if name not in projected.get("detail_row_ids", {}):
            raise HTTPException(403, "无权编辑该明细")
        ids = provided.get(name)
        removed = deleted.get(name, [])
        if ids is None or len(ids) != len(_lines(incoming[name])):
            raise HTTPException(422, "请按明细顺序提供行标识，新增行使用 null")
        previous = [i for i in ids if i is not None] + removed
        if len(previous) != len(old) or set(previous) != set(old):
            raise HTTPException(409, "明细行标识不匹配，请核对保留和删除的明细")
        if not changed and ids == old:
            continue
        flags = states[name]
        rules = settings[name]
        if ((None in ids and rules.get("allowAdd") is False)
                or (removed and rules.get("allowDelete") is False)):
            raise HTTPException(403, "不允许增删该明细行")
        if flags.get("readonly") or not flags.get("visible"):
            raise HTTPException(403, "不可修改只读或隐藏的明细")
        planned[name] = ids
    return planned


async def persist(db, form, fields, result, *, previous=None, planned=None):
    """Apply a validated plan under the parent lock, preserving unchanged audit metadata."""
    if "row_version" not in result:
        return
    before = previous or {}
    result["detail_row_ids"] = dict(before.get("detail_row_ids", {}))
    for field in _fields(fields):
        name = field.field_name
        if previous is not None and name not in planned:
            continue
        lines = _lines(result["data"][name])
        ids = list(planned[name]) if previous is not None else [None] * len(lines)
        old_ids = before.get("detail_row_ids", {}).get(name, [])
        old_lines = before.get("data", {}).get(name) or []
        unchanged = {line_id for line_id, new_id, old, line in zip(old_ids, ids, old_lines, lines)
                     if line_id == new_id and _encoded(old) == _encoded(line)}
        dirty = set(old_ids) - unchanged
        table = _table(form, field)
        params = {"tenant": form.tenant_id, "parent": result["id"], "actor": result["updated_by"]}
        if dirty:
            # Free old positions before swapping rows. Only IDs in this locked
            # document can be restored. Explicit deletions stay soft-deleted.
            affected = await db.execute(text(f"""
                UPDATE {table} SET deleted_at=now(), updated_at=now(), updated_by=:actor
                WHERE tenant_id=:tenant AND parent_id=:parent AND deleted_at IS NULL
                  AND id=ANY(CAST(:dirty AS int[])) RETURNING id
            """), {**params, "dirty": list(dirty)})
            if set(affected.scalars()) != dirty:
                raise HTTPException(409, _DRIFT)
        pending = [{"id": i, "pos": n, "payload": line} for n, (i, line) in enumerate(zip(ids, lines), 1)
                   if i not in unchanged]
        params["items"] = _encoded(pending)
        source = "jsonb_to_recordset(CAST(:items AS jsonb)) AS x(id int, pos int, payload jsonb)"
        retained = {item["id"] for item in pending if item["id"] is not None}
        if retained:
            restored = await db.execute(text(f"""
                UPDATE {table} d SET line_no=x.pos, payload=x.payload, deleted_at=NULL
                FROM {source}
                WHERE d.tenant_id=:tenant AND d.parent_id=:parent AND d.id=x.id
                  AND d.deleted_at IS NOT NULL AND d.id=ANY(CAST(:dirty AS int[])) RETURNING d.id
            """), {**params, "dirty": list(dirty)})
            if set(restored.scalars()) != retained:
                raise HTTPException(409, _DRIFT)
        if None in ids:
            inserted = await db.execute(text(f"""
                INSERT INTO {table} (tenant_id, parent_id, line_no, payload, created_by, updated_by)
                SELECT :tenant, :parent, x.pos, x.payload, :actor, :actor FROM {source}
                WHERE x.id IS NULL ORDER BY x.pos RETURNING line_no, id
            """), params)
            for position, new_id in inserted:
                ids[position - 1] = new_id
            if None in ids:
                raise HTTPException(409, _DRIFT)
        result["detail_row_ids"][name] = ids
