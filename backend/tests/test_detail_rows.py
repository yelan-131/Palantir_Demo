"""Edit protocol invariants that do not require a PostgreSQL server."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services.form_engine.detail_rows import merge_line_updates, plan_update, require_row_version
from app.services.form_engine.detail_schema import DetailSchemaError, detail_config, detail_table_name
from app.services.form_schemas import DynamicRecordUpdate


def _field(**rules):
    return SimpleNamespace(field_name="lines", id=5, archived=False,
                           ui_config={"controlType": "editable-table", "typeSettings": rules})


def test_identity_preserves_optional_values_when_reordered_and_clears_explicit_null():
    original = {"data": {"lines": [{"sku": "A", "qty": 1}, {"sku": "B", "qty": 2}]},
                "detail_row_ids": {"lines": [41, 42]}}
    request = DynamicRecordUpdate(
        data={"lines": [{"qty": 3}, {"sku": None}, {"qty": 4}]},
        detail_row_ids={"lines": [42, 41, None]},
    )
    merged = merge_line_updates(original, request)
    assert merged == {"lines": [{"sku": "B", "qty": 3}, {"sku": None, "qty": 1}, {"qty": 4}]}
    assert original["data"]["lines"][0] == {"sku": "A", "qty": 1}
    assert request.data["lines"][0] == {"qty": 3}


@pytest.mark.parametrize("rules,flags,visible", [
    ({"allowAdd": False}, {}, True), ({"allowDelete": False}, {}, True),
    ({}, {"readonly": True}, True), ({}, {"visible": False}, True), ({}, {}, False),
])
def test_identical_payload_cannot_bypass_permissions_by_replacing_the_id(rules, flags, visible):
    source = {"data": {"lines": [{"qty": 1}]}, "detail_row_ids": {"lines": [4]}}
    request = DynamicRecordUpdate(
        data=source["data"], detail_row_ids={"lines": [None]}, deleted_detail_row_ids={"lines": [4]},
    )
    with pytest.raises(HTTPException) as denied:
        plan_update(source, request, source if visible else {}, {"lines": {"visible": True, **flags}}, [_field(**rules)])
    assert denied.value.status_code == 403


def test_legacy_clients_and_old_page_across_activation_or_pause():
    require_row_version({}, None)
    require_row_version({"row_version": 1}, 1)
    for record, expected in [({}, 1), ({"row_version": 1}, None), ({"row_version": 2}, 1),
                             ({"row_version": 1}, True)]:
        with pytest.raises(HTTPException) as conflict:
            require_row_version(record, expected)
        assert conflict.value.status_code == 409


def test_detail_identifiers_and_normalized_columns_cannot_collide():
    assert detail_table_name(3, 17, 42) == "mf_d_3_17_42"
    with pytest.raises(DetailSchemaError):
        detail_table_name(3, True, 42)
    with pytest.raises(DetailSchemaError):
        detail_config([_field(columns=[{"key": key, "type": "string"} for key in ("partNo", "part_no")])])


@pytest.mark.asyncio
@pytest.mark.parametrize("engine,mode,version,reason", [
    ("sqlite", True, 160000, "domains"), ("postgresql", False, 160000, "domains"),
    ("postgresql", True, 150010, "16 or later"),
])
async def test_maintenance_rejects_unsupported_backends(monkeypatch, engine, mode, version, reason):
    from unittest.mock import AsyncMock, Mock
    from scripts import manage_form_details as manager
    db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name=engine)),
                         execute=AsyncMock(), scalar=AsyncMock(return_value=version))
    monkeypatch.setattr(manager, "domains_enabled", lambda: mode)
    monkeypatch.setattr(manager, "require_form_ddl", Mock())
    with pytest.raises(DetailSchemaError, match=reason):
        await manager._prepare(db, 3, True)
    assert not any("ALTER TABLE" in str(call) or "LOCK TABLE" in str(call) for call in db.execute.await_args_list)
