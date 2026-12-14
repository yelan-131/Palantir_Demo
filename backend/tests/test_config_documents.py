"""Exercise schema 0062 on a dedicated migrated database, never an application database."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.api.component_pages import page_versions
from app.api.platform import _export_payload
from app.config import settings
from app.core.config_documents import (
    DOCUMENT_REVISION, GROUPS, document_read_mode, same_document, verified_document, verify_document_storage,
)
from app.core.database_domains import domains_enabled
from app.database import AsyncSessionLocal, _engine
from app.services.form_versions import list_form_versions
from app.services.workflow_views import _configs_for_instances
from scripts.assess_form_details import assess_form_details
from scripts.backfill_config_documents import audit_documents, parse_args
from scripts.config_history import history


def test_one_scope_only_and_derived_fields_excluded_from_export():
    args = ["--tenant-id", "1", "--group", "workflow"]
    assert not parse_args(args).apply
    for duplicate in (["--tenant-id", "2"], ["--group", "form"]):
        with pytest.raises(SystemExit):
            parse_args([*args, *duplicate, "--apply"])
    row = {"id": 7, "workflow_state": "{}", "workflow_state_jsonb": {}}
    assert _export_payload(row, "workflow_instances") == {"id": 7, "workflow_state": {}}


def test_typed_comparison_and_read_fallback(monkeypatch, caplog):
    assert same_document({"b": [], "a": False}, {"a": False, "b": []})
    assert not same_document({"steps": [1, 2]}, {"steps": [2, 1]})
    assert not same_document({"n": 1}, {"n": 1.0})
    original = {"private-key": False}
    metadata = dict(table="workflow_def_versions", row_id=2, tenant_id=3)
    assert verified_document(original, {"private-key": 0}, "jsonb", **metadata) is original
    assert "mismatch" in caplog.text and "private-key" not in caplog.text
    assert verified_document(original, None, "jsonb", **metadata) is original
    monkeypatch.setattr(settings, "PAGE_CONFIG_READ", "jsonb")
    monkeypatch.setattr(settings, "DATABASE_SCHEMA_MODE", "public")
    assert document_read_mode("page") == "legacy"
    monkeypatch.setattr(settings, "DATABASE_SCHEMA_MODE", "domains")
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "sqlite")
    assert document_read_mode("page") == "legacy"


async def _migrate(direction, revision):
    # 0001 binds its metadata at import time. Use the same fresh process as an actual deployment.
    await _engine.dispose()
    subprocess.run([sys.executable, "-m", "alembic", direction, revision], check=True)


async def _seed(tenant):
    async with AsyncSessionLocal.begin() as db:
        for owner in (tenant, tenant + 1):
            await db.execute(text("INSERT INTO iam.tenants(id, name, slug) VALUES (:t, :s, :s)"),
                             {"t": owner, "s": f"tenant-{owner}"})
        params = {"t": tenant, "key": f"demo-{tenant}"}
        for label, sql in (
            ("flow", "INSERT INTO workflow.workflow_defs(tenant_id, name, config) VALUES (:t,:key,:cfg)"),
            ("form", "INSERT INTO studio.forms(tenant_id, name, code, config) VALUES (:t,:key,:key,'{}')"),
            ("page", "INSERT INTO studio.component_pages(tenant_id, code, draft) VALUES (:t,:key,'{}')"),
        ):
            params[label] = await db.scalar(text(sql + " RETURNING id"), {**params, "cfg": '{ "steps" : [] }'})
        params["cfg"] = '{"steps":[{"name":"Review","enabled":false}],"index":0}'
        params["instance"] = await db.scalar(text("""
            INSERT INTO workflow.workflow_instances(tenant_id, workflow_id, title, workflow_version, workflow_state)
            VALUES (:t, :flow, :key, 1, :cfg) RETURNING id
        """), params)
        params["snapshot"] = json.dumps({"fields": [
            {"id": 11, "field_name": "lines", "field_type": "json", "ui_config": {
                "controlType": "editable-table", "typeSettings": {"columns": [{"key": "qty", "type": "number"}]},
            }},
        ], "layouts": [{}, {}]})
        await db.execute(text("INSERT INTO business.dynamic_records(tenant_id,form_id,data) "
                              "VALUES(:t,:form,CAST(:payload AS json))"),
                         {**params, "payload": '{"lines":[{"qty":7},{"qty":3}]}'})
        for version in (1, 2):
            params.update(v=version, definition=json.dumps({"title": "历史页", "widgets": [{}] * version}))
            await db.execute(text("INSERT INTO workflow.workflow_def_versions (tenant_id,workflow_id,version,config) "
                                  "VALUES(:t,:flow,:v,:cfg)"), params)
            await db.execute(text("INSERT INTO studio.form_versions (tenant_id,form_id,version,snapshot) "
                                  "VALUES(:t,:form,:v,CAST(:snapshot AS json))"), params)
            await db.execute(text("INSERT INTO studio.component_page_versions (tenant_id,page_id,version,definition) "
                                  "VALUES(:t,:page,:v,CAST(:definition AS json))"), params)
        await db.execute(text("INSERT INTO workflow.workflow_defs(tenant_id,name,config) VALUES(:t,'other','{}')"),
                         {"t": tenant + 1})
        return params


async def _views(params, mode, monkeypatch):
    for group in GROUPS:
        monkeypatch.setattr(settings, group.upper() + "_CONFIG_READ", mode)
    user = {"uid": 1, "tenant_id": params["t"], "is_admin": True}
    inst = SimpleNamespace(id=params["instance"], tenant_id=params["t"], workflow_id=params["flow"], workflow_version=1)
    async with AsyncSessionLocal() as db:
        pages = await page_versions(params["key"], db=db, user=user)
        forms = await list_form_versions(params["form"], db, user)
        workflows = await _configs_for_instances(db, [inst], {})
        assert [v["widgetCount"] for v in pages["items"]] == [2, 1]
        assert pages["items"][0]["title"] == "历史页"
        assert forms["data"][0]["field_count"] == 1 and forms["data"][0]["layout_count"] == 2
        assert workflows[inst.id] == json.loads(params["cfg"])
        return pages, forms, workflows


@pytest.mark.asyncio
async def test_real_migration_backfill_read_modes_and_downgrade(monkeypatch):
    if os.getenv("CONFIG_MIGRATION_TEST") != "1":
        pytest.skip("Requires a disposable PostgreSQL 0061 config_verify_* database")
    assert domains_enabled() and settings.POSTGRES_DB.startswith("config_verify_")
    async with AsyncSessionLocal() as db:
        assert await db.scalar(text("SELECT current_database()")) == settings.POSTGRES_DB
        assert await db.scalar(text("SELECT version_num FROM public.alembic_version")) == "0061_domain_schemas"
    tenant = 1000 + int(uuid4().hex[:7], 16)
    p = await _seed(tenant)
    original = await _views(p, "legacy", monkeypatch)
    async with AsyncSessionLocal() as db:
        with pytest.raises(RuntimeError, match="0062"):
            await verify_document_storage(db, {"page"})
    assert not (await audit_documents(AsyncSessionLocal, tenant_id=tenant, group="form"))["ready"]
    with pytest.raises(ValueError, match="0062"):
        await audit_documents(AsyncSessionLocal, tenant_id=tenant, group="form", apply=True)
    await _migrate("upgrade", DOCUMENT_REVISION)
    try:
        assert await _views(p, "jsonb", monkeypatch) == original  # No backfill yet.
        async with AsyncSessionLocal() as db:
            await verify_document_storage(db, GROUPS)
        async with AsyncSessionLocal.begin() as db:
            await db.execute(text("ALTER TABLE studio.forms DISABLE TRIGGER sync_config_document_v1"))
            with pytest.raises(RuntimeError, match="0062"):
                await verify_document_storage(db, {"form"})
            await verify_document_storage(db, {"workflow"})
            await db.execute(text("ALTER TABLE studio.forms ENABLE TRIGGER sync_config_document_v1"))
        for group in GROUPS:
            options = dict(tenant_id=tenant, group=group, batch_size=1)
            preview = await audit_documents(AsyncSessionLocal, **options)
            assert not preview["ready"]
            assert sum(t["pending"] for t in preview["tables"].values()) == (4 if group == "workflow" else 3)
            first = await audit_documents(AsyncSessionLocal, apply=True, **options)
            assert first["ready"] and all(t["filled"] for t in first["tables"].values())
            repeat = await audit_documents(AsyncSessionLocal, apply=True, **options)
            assert repeat["ready"] and all(not t["filled"] for t in repeat["tables"].values())
        for mode in ("compare", "jsonb"):
            assert await _views(p, mode, monkeypatch) == original
        async with AsyncSessionLocal.begin() as db:
            assert await db.scalar(text("SELECT config_jsonb IS NULL FROM workflow.workflow_defs "
                                        "WHERE tenant_id=:t"), {"t": tenant + 1})
            assert await db.scalar(text("SELECT config FROM workflow.workflow_defs WHERE id=:flow"), p) == '{ "steps" : [] }'
            # Direct shadow writes cannot override the source. Bad replacements clear stale projections.
            await db.execute(text("UPDATE workflow.workflow_defs SET config_jsonb='{}' WHERE id=:flow"), p)
            assert await db.scalar(text("SELECT config_jsonb FROM workflow.workflow_defs WHERE id=:flow"), p) == {"steps": []}
            await db.execute(text("UPDATE workflow.workflow_defs SET config='bad' WHERE id=:flow"), p)
            assert await db.scalar(text("SELECT config_jsonb FROM workflow.workflow_defs WHERE id=:flow"), p) is None
            for case in ('{"s":{"a":1,"a":2}}', '[false]', ' ', '{"n":1e0}', '{"n":1e1000000}', '{"x":"\\u0000"}'):
                await db.execute(text("INSERT INTO workflow.workflow_defs(tenant_id,name,config) VALUES(:t,:key,:raw)"),
                                 {**p, "raw": case})
        invalid = await audit_documents(AsyncSessionLocal, tenant_id=tenant, group="workflow", apply=True)
        assert not invalid["ready"]
        problems = invalid["tables"]["workflow_defs"]
        for key in ("invalid_json", "duplicate_keys", "not_object", "blank", "representation_change"):
            assert problems[key] == 1
        assert problems["unsupported"] == 2
        assessment = await assess_form_details(AsyncSessionLocal, tenant_id=tenant, form_id=p["form"], batch_size=1)
        assert assessment["fields"][0]["active"]["array_items"] == 2
        for kind, key in (("workflow", "flow"), ("form", "form"), ("page", "page")):
            async with AsyncSessionLocal() as db:
                conn = await db.connection()
                rows = [item async for item in history(conn, tenant_id=tenant, kind=kind, parent_id=p[key])]
                assert [item["version"] for item in rows] == [1, 2]
                assert rows[1]["changes"]["changed"] == int(kind == "page")
        async with AsyncSessionLocal.begin() as db:
            await db.execute(text("UPDATE workflow.workflow_defs SET config=:cfg WHERE id=:flow"), p)
    finally:
        await _migrate("downgrade", "0061_domain_schemas")
    async with AsyncSessionLocal() as db:
        assert await db.scalar(text("SELECT config FROM workflow.workflow_defs WHERE id=:flow"), p) == p["cfg"]
    assert await _views(p, "legacy", monkeypatch) == original
    await _engine.dispose()
