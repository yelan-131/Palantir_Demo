"""End-to-end test in a disposable domain_verify_* clone, with distinct PG logins."""
import asyncio
import json
import os
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import forms, workflow
from app.config import settings
from app.core.database_domains import DOMAIN_SEARCH_PATH, domains_enabled, physical_table_sql
from app.database import AsyncSessionLocal
from app.models.relational import Form, FormField, FormPermission, Role, Tenant, User, UserRole, WorkflowInstance
from app.services import records
from app.services.form_approval_config import save_approval_settings
from app.services.form_creation import stage_form_definition
from app.services.form_engine.detail_schema import detail_table_name, DetailSchemaError
from app.services.form_versions import preview_form_publish, publish_form
from scripts.manage_form_details import manage_form_details


@pytest.mark.asyncio
async def test_detail_storage(monkeypatch):
    url = os.getenv("DOMAIN_TEST_DESIGNER_URL")
    if not url:
        pytest.skip("requires designer and runtime logins on an isolated domain database")
    designer, runtime = make_url(url), make_url(settings.DATABASE_URL)
    assert domains_enabled() and settings.FORM_DDL_ENABLED is not True
    assert designer.database == runtime.database and runtime.database.startswith("domain_verify_")
    assert designer.host == runtime.host and designer.port == runtime.port and designer.username != runtime.username
    engine = create_async_engine(designer, connect_args={"server_settings": {"search_path": DOMAIN_SEARCH_PATH}})
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        await _exercise(sessions, monkeypatch)
    finally:
        await engine.dispose()


async def _exercise(sessions, monkeypatch):
    suffix = uuid4().hex[:8]
    tenant_id = int(suffix[:7], 16) + 100
    uid = tenant_id * 2
    actor = {"uid": uid, "tenant_id": tenant_id, "is_admin": True}
    limited = {**actor, "is_admin": False}
    code = "purchase_" + suffix
    detail = {"controlType": "editable-table", "typeSettings": {"maxRows": 20, "columns": [
        {"key": "qty", "label": "Qty", "type": "number", "required": True},
        {"key": "sku", "label": "SKU", "type": "string"},
        {"key": "taxed", "label": "Taxed", "type": "boolean"},
    ]}}
    async with sessions() as db:
        db.add(Tenant(id=tenant_id, name=code, slug=code))
        await db.flush()
        for user_id in (uid, uid + 1):
            db.add(User(id=user_id, tenant_id=tenant_id, username=f"u{user_id}", hashed_password="test"))
        await db.flush()
        with monkeypatch.context() as config:
            config.setattr(settings, "FORM_DDL_ENABLED", True)
            form = await stage_form_definition(
                forms.FormCreate(name="Purchase", code=code, status="draft"), db, actor, fields=[
                    dict(field_name="title", label="Title", field_type="string", required=True),
                    dict(field_name="lines", label="Items", field_type="json", ui_config=detail),
                    dict(field_name="extras", label="Extras", field_type="json", ui_config=detail),
                ],
            )
            fid = form.id
            table = physical_table_sql(form.table_name)
            await publish_form(fid, db, actor)
        field_id = await db.scalar(select(FormField.id).where(FormField.form_id == fid, FormField.field_name == "lines"))
        child = physical_table_sql(detail_table_name(tenant_id, fid, field_id))
        role = Role(tenant_id=tenant_id, name="Clerk", label="Clerk")
        db.add(role)
        await db.flush()
        db.add(UserRole(tenant_id=tenant_id, role_id=role.id, user_id=uid))
        for action in ("view", "edit"):
            for effect, field in (("allow", None), ("deny", "lines")):
                db.add(FormPermission(tenant_id=tenant_id, form_id=fid, role_id=role.id,
                                      action=action, effect=effect, field_name=field))
        await db.flush()
        await save_approval_settings(db, tenant_id, fid, uid, {
            "enabled": True, "stages": [{"name": "Review", "approver_ids": [uid + 1], "approval_mode": "single"}],
        })
        await db.commit()

    options = dict(tenant_id=tenant_id, form_id=fid, batch_size=1)

    async def switch(**kwargs):
        with monkeypatch.context() as config:
            config.setattr(settings, "FORM_DDL_ENABLED", True)
            return await manage_form_details(sessions, **options, **kwargs)

    lines = [{"qty": 2.5, "sku": "A", "taxed": False}, {"qty": 3}, {"qty": 4}]
    body = forms.DynamicRecordCreate(data={"title": "P1", "lines": lines}, status="draft")
    async with AsyncSessionLocal() as db:
        assert not await db.scalar(text("SELECT has_schema_privilege('business','CREATE')"))
        old = (await records.create_record(fid, body, db, actor))["data"]
        historical = (await records.create_record(fid, body, db, actor))["data"]
        await records.delete_record(fid, historical["id"], db, actor)
        assert "row_version" not in old
        rid = old["id"]
    # A service-side flag cannot promote the ordinary login to designer.
    with monkeypatch.context() as config:
        config.setattr(settings, "FORM_DDL_ENABLED", True)
        with pytest.raises(DetailSchemaError, match="designer"):
            await manage_form_details(AsyncSessionLocal, **options, apply=True)
    preview = await switch()
    assert preview["previous"] is None and not preview["changed"]
    assert (preview["active"], preview["deleted"], preview["detail_rows"]) == (1, 1, 6)
    assert (await switch(apply=True))["changed"]
    from scripts import manage_form_details as manager
    verify = manager.verify_detail_table
    locks_seen = set()

    async def inspect_locks(*args, **kwargs):
        if not locks_seen:
            for target in (table, child):
                async with AsyncSessionLocal() as contender:
                    with pytest.raises(DBAPIError) as conflict:
                        await contender.execute(text(f"LOCK TABLE {target} IN ACCESS SHARE MODE NOWAIT"))
                    assert conflict.value.orig.sqlstate == "55P03"
                    locks_seen.add(target)
        await verify(*args, **kwargs)

    with monkeypatch.context() as check:
        check.setattr(manager, "verify_detail_table", inspect_locks)
        assert not (await switch(apply=True))["changed"]
    assert locks_seen == {table, child}

    async def current(db):
        return (await records.get_record(fid, rid, db, actor))["data"]

    async with AsyncSessionLocal() as db:
        first = await current(db)
        assert first["row_version"] == first["schema_version"] == 1
        assert first["data"]["lines"] == lines and first["data"]["extras"] is None
        a, b, c = first["detail_row_ids"]["lines"]
        assert first["detail_row_ids"]["extras"] == []
        assert await db.scalar(text(f"SELECT sum(v_qty) FROM {child}")) == 19
        page = await records.list_records(fid, db, actor)
        assert page["total"] == 1 and page["data"][0]["detail_row_ids"] == first["detail_row_ids"]
        restricted = (await records.get_record(fid, rid, db, limited))["data"]
        assert restricted["data"]["title"] == "P1" and "lines" not in restricted["data"]
        assert restricted["detail_row_ids"] == {"extras": []}
        hidden = (await records.list_records(fid, db, limited))["data"][0]
        assert "lines" not in hidden["data"] and "lines" not in hidden["detail_row_ids"]
        with pytest.raises(HTTPException) as forbidden:
            await records.update_record(fid, rid, forms.DynamicRecordUpdate(
                data={"lines": []}, expected_row_version=1,
                detail_row_ids={"lines": []}, deleted_detail_row_ids={"lines": [a, b, c]}), db, limited)
        assert forbidden.value.status_code == 403
        await db.rollback()
        with pytest.raises(HTTPException) as cross_tenant:
            await records.get_record(fid, rid, db, {**actor, "tenant_id": tenant_id + 1})
        assert cross_tenant.value.status_code == 404
        await db.rollback()
        other = (await records.create_record(fid, body, db, actor))["data"]
        foreign_id = other["detail_row_ids"]["lines"][0]
        assert foreign_id not in (a, b, c)
        for ids, deleted, expected in [
            (None, [], 422), ([a, a], [c], 409), ([a, b], [], 409), ([foreign_id, b], [c], 409),
            ([a, b], [a], 409), ([a], [b, c], 422),
        ]:
            invalid = forms.DynamicRecordUpdate(
                data={"lines": lines[:2]}, expected_row_version=1,
                detail_row_ids={"lines": ids} if ids else None, deleted_detail_row_ids={"lines": deleted},
            )
            with pytest.raises(HTTPException) as failure:
                await records.update_record(fid, rid, invalid, db, actor)
            assert failure.value.status_code == expected
            await db.rollback()
        for missing in (None, 2):
            with pytest.raises(HTTPException) as conflict:
                await records.delete_record(fid, rid, db, actor, expected_row_version=missing)
            assert conflict.value.status_code == 409
            await db.rollback()
        await records.delete_record(fid, other["id"], db, actor, expected_row_version=1)
        changed = [{"qty": 5}, {"qty": 8}, {**lines[0], "qty": 10}]
        patch = forms.DynamicRecordUpdate(
            data={"lines": [changed[0], changed[1], {"qty": 10}]}, expected_row_version=1,
            detail_row_ids={"lines": [c, None, a]}, deleted_detail_row_ids={"lines": [b]},
        )
        await records.update_record(fid, rid, patch, db, actor, defer_commit=True)
        assert (await current(db))["row_version"] == 2
        await db.rollback()
        assert (await current(db))["detail_row_ids"] == first["detail_row_ids"]
        saved = (await records.update_record(fid, rid, patch, db, actor))["data"]
        ids = saved["detail_row_ids"]
        assert ids["lines"] == [c, ids["lines"][1], a] and ids["lines"][1] not in (a, b, c)
        assert await db.scalar(text(f"SELECT deleted_at IS NOT NULL FROM {child} WHERE id=:id"), {"id": b})
        assert (await current(db))["data"]["lines"] == changed

    async def competing_edit(value):
        async with AsyncSessionLocal() as db:
            try:
                update = forms.DynamicRecordUpdate(data={"title": value}, expected_row_version=2)
                return (await records.update_record(fid, rid, update, db, actor))["data"]["row_version"]
            except HTTPException as exc:
                return exc.status_code

    assert sorted(await asyncio.gather(competing_edit("A"), competing_edit("B"))) == [3, 409]
    async with AsyncSessionLocal() as db:
        assert (await current(db))["detail_row_ids"] == ids
        with pytest.raises(HTTPException) as conflict:
            await forms.submit_form_application(fid, rid, forms.FormApplicationSubmit(
                expected_status="draft", expected_row_version=2), db=db, user=actor)
        assert conflict.value.status_code == 409
        await db.rollback()
        submitted = await forms.submit_form_application(fid, rid, forms.FormApplicationSubmit(
            expected_status="draft", expected_row_version=3), db=db, user=actor)
        instance_id = submitted["data"]["workflow_instances"][0]["instance_id"]
        instance = await db.get(WorkflowInstance, instance_id)
        assert json.loads(instance.form_data)["lines"] == changed
        state = json.loads(instance.workflow_state)
        assert state["source_detail_row_ids"] == ids
        assert state["source_row_version"] == 3 and state["source_schema_version"] == 1
        with pytest.raises(HTTPException) as blocked:
            update = forms.DynamicRecordUpdate(data={"title": "X"}, expected_row_version=3)
            await records.update_record(fid, rid, update, db, actor)
        assert blocked.value.status_code == 409
        await db.rollback()
        with pytest.raises(DetailSchemaError, match="approvals"):
            await switch(revert=True, apply=True)
        reviewer = {**actor, "uid": uid + 1}
        await workflow._act_on_step(instance_id, workflow.StepApprovalRequest(comment="Correct"), "reject",
                                    user=reviewer, db=db)
        await db.commit()
        assert (await current(db))["status"] == "rejected"
        correction = forms.DynamicRecordUpdate(
            data={"lines": [changed[0]]}, expected_row_version=3,
            detail_row_ids={"lines": [c]}, deleted_detail_row_ids={"lines": ids["lines"][1:]},
        )
        corrected = (await records.update_record(fid, rid, correction, db, actor))["data"]
        resubmission = await forms.submit_form_application(fid, rid, forms.FormApplicationSubmit(
            expected_status="rejected", expected_row_version=4), db=db, user=actor)
        next_id = resubmission["data"]["workflow_instances"][0]["instance_id"]
        assert instance_id != next_id and corrected["detail_row_ids"]["lines"] == [c]
        previous = await db.get(WorkflowInstance, instance_id)
        original, original_state, _ = await workflow._instance_read_view(db, previous, [], actor)
        assert original["lines"] == changed and original_state["source_detail_row_ids"] == {"lines": ids["lines"]}
        assert json.loads(previous.workflow_state)["source_detail_row_ids"] == ids
        safe, safe_state, _ = await workflow._instance_read_view(db, previous, [], limited)
        assert "lines" not in safe and "lines" not in safe_state["source_detail_row_ids"]
        assert "lines" not in safe_state["variables"]
        updated = await db.get(WorkflowInstance, next_id)
        assert json.loads(updated.workflow_state)["source_detail_row_ids"] == corrected["detail_row_ids"]
        assert json.loads(updated.form_data)["lines"] == [changed[0]]
        await workflow._act_on_step(next_id, workflow.StepApprovalRequest(comment="Verified"), "approve",
                                    user=reviewer, db=db)
        await db.commit()
        assert (await current(db))["status"] == "approved"
        await db.execute(text(f"UPDATE {child} SET payload='{{}}' WHERE id=:id"), {"id": c})
        with pytest.raises(HTTPException) as drift:
            await current(db)
        assert drift.value.status_code == 409
        await db.rollback()
    assert (await switch(revert=True, apply=True))["changed"]
    async with AsyncSessionLocal() as db:
        paused = await current(db)
        assert "row_version" not in paused and paused["data"]["lines"] == [changed[0]]
        assert "detail_row_ids" not in paused and paused["schema_version"] == 1
        assert not any(name.startswith("mf_") for name in paused.keys() | paused["data"].keys())
        during = (await records.create_record(fid, body, db, actor))["data"]
        assert "row_version" not in during
        # A modified pre-existing array must never be guessed back onto old IDs.
        await db.execute(text(f"UPDATE {table} SET lines='[]' WHERE id=:id"), {"id": rid})
        await db.commit()
    with pytest.raises(DetailSchemaError, match="mismatch"):
        await switch(apply=True)
    async with AsyncSessionLocal() as db:
        await db.execute(text(f"UPDATE {table} SET lines=:lines WHERE id=:id"),
                         {"id": rid, "lines": json.dumps([changed[0]])})
        await db.commit()
    assert (await switch())["previous"] == "detail_paused"
    assert (await switch(apply=True))["changed"]
    assert not (await switch(apply=True))["changed"]
    async with AsyncSessionLocal() as db:
        added = (await records.get_record(fid, during["id"], db, actor))["data"]
        assert added["row_version"] == 1 and added["data"]["lines"] == lines
        assert len(set(added["detail_row_ids"]["lines"])) == 3
        resumed = await current(db)
        assert resumed["row_version"] == 5 and resumed["detail_row_ids"] == corrected["detail_row_ids"]
        assert await db.scalar(text(f"SELECT count(*) FROM {table}")) == 4

    # A presentation change is safe. A different column type needs a separate
    # migration and must be blocked both at preview and at publish time.
    async with sessions() as db:
        field = await db.get(FormField, field_id)
        field.ui_config = {**detail, "typeSettings": {"columns": [{"key": "qty", "type": "string", "label": "Qty"}]}}
        await db.flush()
        report = (await preview_form_publish(fid, db, actor))["data"]
        assert report["blocking_count"] > 0
        with pytest.raises(HTTPException) as blocked:
            await publish_form(fid, db, actor)
        assert blocked.value.status_code == 409
        await db.rollback()
        field = await db.get(FormField, field_id)
        field.label = "Goods"
        await publish_form(fid, db, actor)
    async with AsyncSessionLocal() as db:
        assert (await current(db))["schema_version"] == 1
        fresh = (await records.create_record(fid, body, db, actor))["data"]
        assert fresh["schema_version"] == 2
        form = await db.get(Form, fid)
        raw = await records.read_raw(db, form, fresh["id"], lock=True)
        await records.write_fields(db, form, raw, {"title": "P2"}, user=actor)
        assert raw["row_version"] == 2
        with pytest.raises(HTTPException) as protected:
            await records.write_fields(db, form, raw, {"lines": []}, user=actor, system=True)
        assert protected.value.status_code == 409
        await db.rollback()
