"""Run in a separate process against a disposable, migrated domain_verify_* database."""
import os
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.api import dashboard, forms, workflow
from app.config import settings
from app.core.database_domains import DOMAIN_SEARCH_PATH, TABLE_DOMAINS, domains_enabled, physical_table_sql
from app.database import AsyncSessionLocal, init_db
from app.models.relational import AuditLog, Base, Form, Tenant, User, WorkflowInstance
from app.services import form_admin, records
from app.services.ai.confirmation_store import DatabaseConfirmationStore
from app.services.ai.form_record_tools import get_form_record
from app.services.ai.settings import _ensure_system_settings_table
from app.services.form_approval_config import save_approval_settings
from app.services.form_creation import stage_form_definition
from app.services.workflow_sources import record_under_approval


def test_domain_inventory_and_foreign_keys():
    assert len(TABLE_DOMAINS) == 110
    assert len(set(TABLE_DOMAINS.values())) == 11
    for table in Base.metadata.sorted_tables:
        assert table.name in TABLE_DOMAINS
        assert table.schema == (TABLE_DOMAINS[table.name] if domains_enabled() else None)
        for key in table.foreign_keys:
            target = key.column.table
            assert target.schema == (TABLE_DOMAINS[target.name] if domains_enabled() else None)


@pytest.mark.asyncio
async def test_designer_publishes_runtime_submits_and_approves(monkeypatch):
    url = os.getenv("DOMAIN_TEST_DESIGNER_URL")
    if not url:
        pytest.skip("requires separate runtime and designer accounts")
    designer, runtime = make_url(url), make_url(settings.DATABASE_URL)
    assert domains_enabled() and settings.FORM_DDL_ENABLED is not True
    assert designer.database == runtime.database and runtime.database.startswith("domain_verify_")
    assert designer.host == runtime.host and designer.port == runtime.port and designer.username != runtime.username
    await init_db()
    engine = create_async_engine(designer, connect_args={"server_settings": {"search_path": DOMAIN_SEARCH_PATH}})
    suffix = uuid4().hex[:9]
    code = "order_" + suffix
    tenant_id = int(suffix[:7], 16) + 1000
    user_id = 2 * tenant_id
    actor = dict(tenant_id=tenant_id, uid=user_id, is_admin=True)
    definition = forms.FormCreate(name="Order", code=code, status="published")
    fields = [
        dict(field_name="title", label="Title", field_type="string", required=True),
        dict(field_name="order_no", label="Order number", field_type="string",
             ui_config={"businessType": "code", "encodingRule": {
                 "template": "IN-{seq:4}", "sequenceLength": 4, "allowManualOverride": False,
             }}),
    ]
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            assert await db.scalar(text("SELECT has_schema_privilege('business','CREATE')"))
            assert not await db.scalar(text("SELECT has_schema_privilege('iam','CREATE')"))
            db.add(Tenant(id=tenant_id, name=code, slug=code))
            await db.flush()
            for uid in (user_id, user_id + 1):
                db.add(User(id=uid, tenant_id=tenant_id, username=f"u{uid}", hashed_password="test"))
            await db.flush()
            with monkeypatch.context() as config:
                config.setattr(settings, "FORM_DDL_ENABLED", True)
                draft = await stage_form_definition(
                    definition.model_copy(update={"code": "discard_" + suffix, "status": "draft"}),
                    db, actor, fields=[],
                )
                draft_id, draft_table = draft.id, physical_table_sql(draft.table_name)
                await db.commit()
                # Even a soft-deleted row blocks retirement. Roll back only the test row.
                with pytest.raises(HTTPException) as occupied:
                    async with db.begin_nested():
                        await db.execute(text(
                            f"INSERT INTO {draft_table}(tenant_id, deleted_at) VALUES (:tenant, now())"
                        ), {"tenant": tenant_id})
                        await form_admin.delete_form(form_id=draft_id, db=db, user=actor)
                assert occupied.value.status_code == 409
                await form_admin.delete_form(form_id=draft_id, db=db, user=actor)
                assert not await db.scalar(text("SELECT to_regclass(:name)"), {"name": draft_table})
                form = await stage_form_definition(definition, db, actor, fields=fields)
            form_id = form.id
            table = physical_table_sql(form.table_name)
            await save_approval_settings(db, tenant_id, form_id, user_id, {
                "enabled": True, "stages": [{"name": "Review", "approver_ids": [user_id + 1],
                                            "approval_mode": "single"}],
            })
            await db.commit()
    finally:
        await engine.dispose()

    async with AsyncSessionLocal() as db:
        revision = await db.scalar(text("SELECT version_num FROM public.alembic_version"))
        assert revision in {"0061_domain_schemas", "0062_config_documents"}
        assert "public" not in (await db.scalar(text("SHOW search_path"))).split(", ")
        assert not await db.scalar(text("SELECT has_schema_privilege('business','CREATE')"))
        with pytest.raises(DBAPIError) as denied:
            await db.execute(text(f"ALTER TABLE {table} ADD COLUMN forbidden int"))
        assert denied.value.orig.sqlstate == "42501"
        await db.rollback()
        blocked = definition.model_copy(update={"code": "blocked_" + suffix})
        with pytest.raises(HTTPException) as failure:
            await stage_form_definition(blocked, db, actor, fields=[])
        assert failure.value.status_code == 409
        await db.rollback()
        assert await db.scalar(select(Form.id).where(Form.code == blocked.code)) is None
        # A failed business transaction cannot leave a record, audit event or workflow behind.
        body = forms.DynamicRecordCreate(data={"title": "Review me"}, status="draft")
        count = select(func.count(AuditLog.id)).where(AuditLog.tenant_id == tenant_id)
        before = await db.scalar(count)
        await records.create_record(form_id, body, db, actor, defer_commit=True)
        await _ensure_system_settings_table(db)
        assert await db.scalar(text(f"SELECT count(*) FROM {table}")) == 1
        await db.rollback()
        assert await db.scalar(text(f"SELECT count(*) FROM {table}")) == 0
        assert await db.scalar(count) == before
        assert not await db.scalar(select(WorkflowInstance.id).where(WorkflowInstance.tenant_id == tenant_id))

        record = (await records.create_record(form_id, body, db, actor))["data"]
        assert record["data"]["order_no"] == "IN-0001"
        record_id = record["id"]
        submission = await forms.submit_form_application(
            form_id, record_id, forms.FormApplicationSubmit(expected_status="draft"), db=db, user=actor
        )
        assert submission["data"]["status"] == "pending"
        instance_id = submission["data"]["workflow_instances"][0]["instance_id"]
        assert await record_under_approval(db, tenant_id, form_id, record_id)
        if revision == "0062_config_documents":
            assert await db.scalar(text("""
                SELECT workflow_state_jsonb = workflow_state::jsonb
                FROM workflow.workflow_instances WHERE tenant_id=:tenant AND id=:id
            """), {"tenant": tenant_id, "id": instance_id})
        await workflow._act_on_step(instance_id, workflow.StepApprovalRequest(comment="Verified"), "approve",
                                    user={**actor, "uid": user_id + 1}, db=db)
        await db.commit()
        assert not await record_under_approval(db, tenant_id, form_id, record_id)
        ai = await get_form_record(db, user=actor, payload={"form_id": form_id, "record_id": record_id})
        board = await dashboard.get_program_data(code, limit=10, filters=None, widget_filters=None,
                                                 db=db, user=actor)
        assert ai["record"]["status"] == board["rows"][0]["_approval"]["status"] == "approved"
        assert await db.scalar(text(f"SELECT record_status FROM {table} WHERE id=:id"), {"id": record_id}) == "approved"
        assert await db.scalar(count.where(AuditLog.action == "status_transition")) == 2


    confirmations = DatabaseConfirmationStore()
    token = (await confirmations.create({"user_key": code}))["token"]
    assert (await confirmations.consume(token, code))["valid"]
    assert not (await confirmations.consume(token, code))["valid"]
