"""Assembly actions against isolated storage, with a fresh session per request."""
import os
from unittest.mock import AsyncMock
from sqlalchemy import text
from sqlalchemy.engine import make_url

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.api import applications, forms, admin
from app.services import applications as applications_service
from app.services import form_admin
from app.api.deps import get_db, get_current_user
from app.models.relational import Base, Role, Tenant, User


@pytest.mark.asyncio
async def test_role_display_update_is_scoped_and_audited(monkeypatch):
    engine = create_async_engine('sqlite+aiosqlite://')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(lambda db: Base.metadata.create_all(db, tables=[Tenant.__table__, Role.__table__]))
    async with sessions() as db:
        db.add_all([Tenant(id=1, name='One', slug='one'), Tenant(id=2, name='Two', slug='two')])
        await db.flush()
        db.add_all([
            Role(id=1, tenant_id=1, name='reviewer', label='原名称', description='现有说明'),
            Role(id=2, tenant_id=2, name='other', label='其他租户'),
        ])
        await db.commit()

    actor = {'uid': 1, 'tenant_id': 1, 'is_admin': True}

    async def database():
        async with sessions() as db:
            yield db

    audit = AsyncMock()
    monkeypatch.setattr(admin, 'write_audit_log', audit)
    app = FastAPI()
    app.include_router(admin.router, prefix='/admin')
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: actor

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            url = '/admin/roles/1'
            response = await client.put(url, json={'label': '  审核员  '})
            assert response.status_code == 200, response.text
            assert response.json() == {'id': 1, 'name': 'reviewer', 'label': '审核员', 'description': '现有说明'}
            audit.assert_awaited_once_with(action='update_role', resource_type='role', resource_id=1,
                user_id=1, tenant_id=1, old_values={'label': '原名称', 'description': '现有说明'},
                new_values={'label': '审核员', 'description': '现有说明'})
            clear = await client.put(url, json={'label': '审核员', 'description': None})
            assert clear.status_code == 200 and clear.json()['description'] is None
            for payload in (
                {'label': '   '}, {'label': 'a' * 201}, {'label': None},
                {'label': '新名称', 'name': 'rename'}, {'label': '新名称', 'permissions': []},
            ):
                assert (await client.put(url, json=payload)).status_code == 422
            assert (await client.put('/admin/roles/2', json={'label': '越权'})).status_code == 404
            actor['is_admin'] = False
            assert (await client.put(url, json={'label': '越权'})).status_code == 403
        assert audit.await_count == 2
        async with sessions() as db:
            saved = await db.get(Role, 1)
            assert (saved.name, saved.label, saved.description) == ('reviewer', '审核员', None)
            assert (await db.get(Role, 2)).label == '其他租户'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_assembly_save_publish_reload_and_copy_preserve_field_names(tmp_path, monkeypatch):
    external_url = os.getenv('ASSEMBLY_TEST_DATABASE_URL')
    tables = None
    if external_url:
        assert make_url(external_url).database.startswith('assembly_verify_')
        from app.models import relational
        roots = ['Tenant', 'User', 'Role', 'UserRole', 'Form', 'FormField', 'FormLayout',
                 'FormAction', 'FormPermission', 'FormVersion', 'FormCodeSequence', 'DynamicRecord',
                 'Application', 'ApplicationForm', 'ApplicationRole', 'ApplicationMenuNode', 'ApplicationMenu', 'MenuItem',
                 'WorkflowBinding', 'WorkflowDef', 'WorkflowDefVersion', 'RolePermission', 'AuditLog',
                 'OntologyObjectSource']
        selected = {getattr(relational, name).__table__ for name in roots}
        pending = list(selected)
        while pending:
            for fk in pending.pop().foreign_keys:
                if fk.column.table not in selected:
                    selected.add(fk.column.table)
                    pending.append(fk.column.table)
        tables = list(selected)
    engine = create_async_engine(external_url or f'sqlite+aiosqlite:///{tmp_path / "assembly.db"}')
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        if external_url:
            # The disposable verification database is shared with the other
            # assembly tests; physical form tables also reference users.
            await connection.execute(text('DROP SCHEMA public CASCADE'))
            await connection.execute(text('CREATE SCHEMA public'))
        await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=tables))
    async with sessions() as db:
        db.add(Tenant(id=1, name='isolated', slug='isolated'))
        await db.flush()
        db.add(User(id=1, tenant_id=1, username='admin', hashed_password='test', is_active=True))
        await db.commit()
    actor = {'uid': 1, 'tenant_id': 1, 'is_admin': True}
    async def database():
        async with sessions() as db:
            yield db
    async def safe_call(query):
        async with sessions() as db:
            return await query(db)
    app = FastAPI()
    app.include_router(forms.router, prefix='/forms')
    app.include_router(applications.admin_router, prefix='/admin')
    app.include_router(admin.router, prefix='/admin')
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: actor
    monkeypatch.setattr(applications, 'safe_db_call', safe_call)
    monkeypatch.setattr(admin, '_try_db', safe_call)
    monkeypatch.setattr(applications, 'write_audit_log', AsyncMock())
    monkeypatch.setattr(applications_service, 'write_audit_log', AsyncMock())
    monkeypatch.setattr(forms, 'write_audit_log', AsyncMock())
    monkeypatch.setattr(form_admin, 'write_audit_log', AsyncMock())
    async def request(client, method, path, payload=None, expected=200):
        response = await client.request(method, path, json=payload)
        assert response.status_code == expected, response.text
        return response.json().get('data')
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            role_response = await client.post('/admin/roles', json={'name':'assembly_new_role','label':'设备工程师','description':'真实保存验证'})
            assert role_response.status_code == 200, role_response.text
            role_id = role_response.json()['id']
            role_rows = await request(client, 'GET', '/admin/roles')
            saved_role = next(row for row in role_rows if row['id'] == role_id)
            assert saved_role['label'] == '设备工程师' and saved_role['description'] == '真实保存验证'
            assert saved_role['permissions'] == []  # Creation grants no privileges.
            await request(client, 'POST', '/admin/roles', {'name':'assembly_new_role','label':'重复角色'}, expected=409)
            application = await request(client, 'POST', '/admin/applications', {'name':'测试应用','code':'assembly-test','status':'draft'})
            aid = application['id']
            await request(client, 'POST', '/admin/applications', {'name':'重复','code':'assembly-test'}, expected=409)
            for status in ['published', 'disabled', 'published']:
                await request(client, 'PUT', f'/admin/applications/{aid}', {'name':'已保存应用', 'status':status, 'is_pinned':True})
                loaded = await request(client, 'GET', '/admin/applications')
                assert loaded[0]['status'] == status and loaded[0]['name'] == '已保存应用'
            for kind in ['interaction', 'analysis']:
                form = await request(client, 'POST', '/forms', {'name':'测试表单','code':f'test-{kind}', 'config':{'assemblyKind':kind,'viewConfigDraft':{'table':{'columns':[{'fieldName':'part_no','label':'物料编号'}]}}}})
                fid = form['id']
                node = await request(client, 'POST', f'/forms/applications/{aid}/menu-nodes', {'title':'初始菜单','form_id':fid,'node_type':'form'})
                await request(client, 'PUT', f'/forms/applications/{aid}/menu-nodes/{node["id"]}', {'title':'保存后的菜单','visible':False,'config':{'permission_mode':'custom','role_ids':[role_id]}})
                menu_nodes = await request(client, 'GET', f'/forms/applications/{aid}/menu-nodes')
                reloaded_node = next(item for item in menu_nodes if item['id'] == node['id'])
                assert reloaded_node['title'] == '保存后的菜单' and reloaded_node['visible'] is False
                assert reloaded_node['config']['role_ids'] == [role_id]
                assert reloaded_node['config']['permission_mode'] == 'custom'
                role_with_grants = next(row for row in await request(client, 'GET', '/admin/roles') if row['id'] == role_id)
                grant = next(item for item in role_with_grants['permissions'] if item['resource_key'] == f'menu_node:{node["id"]}')
                assert grant['enabled'] is False  # Hidden entries remain inaccessible.
                await request(client, 'PUT', f'/forms/applications/{aid}/menu-nodes/{node["id"]}', {'visible':True})
                visible_nodes = await request(client, 'GET', f'/forms/applications/{aid}/menu-nodes')
                assert next(item for item in visible_nodes if item['id'] == node['id'])['config']['role_ids'] == [role_id]
                field = await request(client, 'POST', f'/forms/{fid}/fields', {'field_name':'part_no','label':'物料编号','field_type':'string','ui_config':{'placeholder':'请输入物料编号'}})
                updated_draft_field = await request(client, 'PUT', f'/forms/{fid}/fields/{field["id"]}', {'field_name': 'renamed_part_no'})
                assert updated_draft_field['field_name'] == 'part_no'
                type_path = f'/forms/{fid}/fields/{field["id"]}'
                text_field = await request(client, 'PUT', type_path, {'field_type': 'text', 'business_type': 'text'})
                assert text_field['field_type'] == 'text' and text_field['field_name'] == 'part_no'
                await request(client, 'PUT', type_path, {'field_type': 'date'}, expected=409)
                restored_type = await request(client, 'PUT', type_path, {'field_type': 'string', 'business_type': 'string'})
                assert restored_type['field_type'] == 'string'
                await request(client, 'POST', f'/forms/{fid}/fields', {'field_name':'part_no','label':'重复字段'}, expected=409)
                choice = await request(client, 'POST', f'/forms/{fid}/fields', {'field_name':'review_result','label':'审核结果','field_type':'enum','enum_values':{'values':['待处理','已完成']},'visible_in_list':False})
                draft = await request(client, 'GET', f'/forms/{fid}?schema=draft&scope=designer')
                assert draft['owner_id'] == 1
                assert draft['fields'][1]['label'] == '审核结果'
                assert draft['fields'][1]['visible_in_list'] is False
                assert draft['fields'][1]['enum_values']['values'] == ['待处理','已完成']
                config = {**draft['config'], 'ownerLabel':'测试负责人'}
                def analytics_design(title):
                    return {'title': title,
                            'datasets': [{'id': 'source', 'name': '物料', 'sourceType': 'businessForm',
                                          'source': f'test-{kind}', 'dimensions': ['part_no'], 'measures': [], 'refreshMode': 'manual'}],
                            'metrics': [{'id': 'total', 'name': '记录数', 'datasetId': 'source', 'expression': 'count(*)'}],
                            'widgets': [{'id': 'count', 'title': '记录数', 'type': 'metric-card', 'datasetId': 'source', 'metricIds': ['total']}],
                            'globalFilters': [], 'interactions': []}
                if kind == 'analysis':
                    config.update(analyticsDesign=analytics_design('旧画布'),
                                  analyticsDesignDraft=analytics_design('新画布'), analyticsDesignMeta={'status':'draft'})
                await request(client, 'PUT', f'/forms/{fid}', {'name':'已保存表单','config':config,'owner_id':999})
                published = await request(client, 'POST', f'/forms/{fid}/publish')
                assert published['version'] == 1
                for schema in ['draft', 'published']:
                    loaded = await request(client, 'GET', f'/forms/{fid}?schema={schema}&scope=designer')
                    assert loaded['fields'][0]['label'] == '物料编号'
                    assert loaded['fields'][0]['field_name'] == 'part_no'
                    assert loaded['config']['ownerLabel'] == '测试负责人'
                    assert loaded['name'] == '已保存表单'
                    assert loaded['owner_id'] == 1
                    assert loaded['fields'][1]['label'] == '审核结果'
                    if kind == 'analysis':
                        assert loaded['config']['analyticsDesign']['title'] == '新画布'
                        assert loaded['config']['analyticsDesignMeta']['status'] == 'published'
                await request(client, 'PUT', f'/forms/{fid}', {'status':'disabled'})
                assert (await request(client,'GET',f'/forms/{fid}?schema=draft&scope=designer'))['status'] == 'disabled'
                if kind == 'analysis':
                    newer_config = {**loaded['config'], 'analyticsDesignDraft':analytics_design('第二版画布')}
                    await request(client, 'PUT', f'/forms/{fid}', {'config':newer_config})
                assert (await request(client, 'POST', f'/forms/{fid}/publish'))['version'] == 2
                if kind == 'analysis':
                    second = await request(client, 'GET', f'/forms/{fid}?schema=published&scope=designer')
                    assert second['config']['analyticsDesign']['title'] == '第二版画布'
                copied = await request(client, 'POST', f'/forms/{fid}/copy', {'name':'复制草稿','code':f'copy-{kind}'})
                assert copied['status'] == 'draft' and copied['table_name'] != form['table_name']
                assert copied['fields'][0]['id'] != field['id']
                copy_loaded = await request(client, 'GET', f'/forms/{copied["id"]}?schema=draft&scope=designer')
                assert copy_loaded['fields'][0]['label'] == '物料编号'
                assert copy_loaded['fields'][0]['ui_config']['placeholder'] == '请输入物料编号'
                assert copy_loaded['config']['viewConfigDraft'] == config['viewConfigDraft']
                assert not (await request(client, 'GET', f'/forms/{copied["id"]}/versions'))
                await request(client, 'POST', f'/forms/{fid}/copy', {'name':'重复','code':f'copy-{kind}'}, expected=409)
                # Existing field edits survive a fresh request without erasing
                # designer metadata. Published snapshots change only on publish.
                await request(client, 'PUT', f'/forms/{fid}/fields/{field["id"]}', {'label':'物料编号（修改）','required':True,'visible_in_list':False,'validation':{'maxBytes':64,'maxLength':20}})
                await request(client, 'PUT', f'/forms/{fid}/fields/{choice["id"]}', {'label':'审核结论','enum_values':{'values':['待处理','通过','退回']}})
                edited = await request(client, 'GET', f'/forms/{fid}?schema=draft&scope=designer')
                edited_field = next(item for item in edited['fields'] if item['id'] == field['id'])
                assert edited_field['label'] == '物料编号（修改）'
                assert edited_field['required'] is True and edited_field['visible_in_list'] is False
                assert edited_field['ui_config']['placeholder'] == '请输入物料编号'
                assert edited_field['field_name'] == 'part_no'
                assert edited_field['validation'] == {'maxBytes':64,'maxLength':20}
                assert edited['fields'][1]['enum_values']['values'] == ['待处理','通过','退回']
                await request(client, 'DELETE', f'/forms/{fid}/fields/{choice["id"]}')
                after_delete = await request(client, 'GET', f'/forms/{fid}?schema=draft&scope=designer')
                assert next(item for item in after_delete['fields'] if item['id'] == choice['id'])['archived'] is True
                still_published = await request(client, 'GET', f'/forms/{fid}?schema=published&scope=designer')
                assert still_published['fields'][0]['label'] == '物料编号'
                assert any(item['field_name'] == 'review_result' and not item.get('archived') for item in still_published['fields'])
                await request(client, 'POST', f'/forms/{fid}/publish')
                published_edits = await request(client, 'GET', f'/forms/{fid}?schema=published&scope=designer')
                assert published_edits['fields'][0]['label'] == '物料编号（修改）'
                assert not any(item['field_name'] == 'review_result' and not item.get('archived') for item in published_edits['fields'])
                # Size limits count UTF-8 bytes in physical rows too. A smaller
                # limit cannot silently invalidate already stored values.
                from app.models.relational import Form as StoredForm
                from app.services.form_engine.naming import _physical_column_name
                async with sessions() as data_db:
                    stored_form = await data_db.get(StoredForm, fid)
                    table_name = stored_form.table_name
                    column = _physical_column_name('part_no')
                    await data_db.execute(text(f"INSERT INTO {table_name} (tenant_id, {column}) VALUES (:tenant, :value)"), {'tenant':1,'value':'中文'})
                    await data_db.commit()
                await request(client, 'PUT', f'/forms/{fid}/fields/{field["id"]}', {'validation':{'maxBytes':5}}, expected=409)
                await request(client, 'PUT', f'/forms/{fid}/fields/{field["id"]}', {'validation':{'maxBytes':6}})
                limited = await request(client, 'GET', f'/forms/{fid}?schema=draft&scope=designer')
                assert limited['fields'][0]['validation']['maxBytes'] == 6
                actor['tenant_id'] = 2
                await request(client, 'POST', f'/forms/{fid}/copy', {'name':'越界','code':'other-tenant'}, expected=404)
                await request(client, 'PUT', f'/forms/{fid}/fields/{field["id"]}', {'label':'越界修改'}, expected=404)
                await request(client, 'DELETE', f'/forms/{fid}/fields/{field["id"]}', expected=404)
                actor['tenant_id'] = 1
            # Full designer lifecycle in both storage adapters. Required/list
            # are designer rules; raw field types and byte limits remain intact.
            for storage in ['dynamic', 'physical_table']:
                created = await request(client, 'POST', '/forms', {'name':'设计器往返验收','code':f'designer-{storage}',
                    'storage_mode':storage, **({'table_name':'t1_business_designer_dynamic'} if storage == 'dynamic' else {})})
                design_id = created['id']
                for name, typ, extra in [('title','string',{'validation':{'maxBytes':6}}), ('quantity','integer',{}), ('ratio','decimal',{})]:
                    await request(client, 'POST', f'/forms/{design_id}/fields', {'field_name':name,'label':name,'field_type':typ,**extra})
                config = {'formDesignerControls':[{'id':'title-control','source':'field','fieldKey':'title','controlType':'text',
                           'rules':{'required':{'enabled':True},'visible':{'enabled':True}}}],
                          'formLayout':{'sections':[{'fields':[{'fieldName':'title','required':True},{'fieldName':'quantity'}]}]},
                          'viewConfigDraft':{'table':{'columns':[{'fieldName':'title','enabled':False},{'fieldName':'quantity','enabled':True}]}}}
                await request(client, 'PUT', f'/forms/{design_id}', {'config':config})
                await request(client, 'POST', f'/forms/{design_id}/publish')
                for schema in ['draft','published']:
                    restored = await request(client, 'GET', f'/forms/{design_id}?schema={schema}&scope=designer')
                    by_name = {item['field_name']:item for item in restored['fields']}
                    assert by_name['title']['validation']['maxBytes'] == 6
                    assert by_name['quantity']['field_type'] == 'integer' and by_name['ratio']['field_type'] == 'decimal'
                    assert restored['config']['formDesignerControls'][0]['rules']['required']['enabled'] is True
                    if schema == 'published':
                        assert by_name['title']['required'] is True and by_name['title']['visible_in_list'] is False
                await request(client, 'POST', f'/forms/{design_id}/records', {'data':{'quantity':1}}, expected=422)
                await request(client, 'POST', f'/forms/{design_id}/records', {'data':{'title':'中文字'}}, expected=422)
                await request(client, 'POST', f'/forms/{design_id}/records', {'data':{'title':'中文','quantity':1,'ratio':1.5}})
                # Saving another draft must not change the running version.
                config['formDesignerControls'][0]['rules']['required']['enabled'] = False
                config['viewConfigDraft']['table']['columns'][0]['enabled'] = True
                await request(client, 'PUT', f'/forms/{design_id}', {'config':config})
                await request(client, 'POST', f'/forms/{design_id}/records', {'data':{'quantity':2}}, expected=422)
                await request(client, 'POST', f'/forms/{design_id}/publish')
                relaxed = await request(client, 'GET', f'/forms/{design_id}?schema=published&scope=create')
                assert relaxed['fields'][0]['required'] is False
                assert relaxed['fields'][0]['validation']['maxBytes'] == 6
                listed = await request(client, 'GET', f'/forms/{design_id}?schema=published&scope=list')
                assert listed['config']['viewConfig']['table']['columns'][0]['enabled'] is True
                await request(client, 'POST', f'/forms/{design_id}/records', {'data':{'quantity':2}})
            # Hierarchy is saved in the draft and published runtime payload;
            # later draft moves must not mutate the current published tree.
            container_form = await request(client, 'POST', '/forms', {'name':'容器往返验证','code':'container-roundtrip'})
            cfid = container_form['id']
            await request(client, 'POST', f'/forms/{cfid}/fields', {'field_name':'name','label':'名称','field_type':'string','validation':{'maxBytes':64}})
            controls = [
                {'id':'group','source':'component','controlType':'container','name':'基础信息','layout':{'collapsible':True,'gap':16},'rules':{'visible':{'enabled':True},'readonly':{'enabled':True}}},
                {'id':'tabs','source':'component','controlType':'tabs','parentId':'group','slotId':'body','layout':{'tabs':[{'id':'a','label':'常规'},{'id':'b','label':'扩展'}]},'rules':{'visible':{'enabled':True}}},
                {'id':'name-control','source':'field','controlType':'field','fieldKey':'name','parentId':'tabs','slotId':'b','rules':{'visible':{'enabled':True},'required':{'enabled':False}}},
            ]
            tree = [{'id':'group','kind':'container','label':'基础信息','layout':controls[0]['layout'],'children':[{'id':'tabs','kind':'tabs','layout':controls[1]['layout'],'children':[{'id':'name-control','kind':'field','fieldName':'name','slotId':'b','readonly':True}]}]}]
            config = {'formDesignerControls':controls,'formLayout':{'version':2,'nodes':tree,'sections':[{'fields':[{'fieldName':'name'}]}]}}
            await request(client, 'PUT', f'/forms/{cfid}', {'config':config})
            await request(client, 'POST', f'/forms/{cfid}/publish')
            for schema in ['draft','published']:
                restored = await request(client, 'GET', f'/forms/{cfid}?schema={schema}&scope=designer')
                assert restored['config']['formDesignerControls'][2]['slotId'] == 'b'
                assert restored['config']['formLayout']['nodes'] == tree
                assert restored['fields'][0]['validation']['maxBytes'] == 64
            runtime = await request(client, 'GET', f'/forms/{cfid}?schema=published&scope=create')
            assert runtime['config']['formLayout']['nodes'] == tree
            assert runtime['fields'][0]['ui_config']['layoutAncestors'][1]['readonly']['enabled']
            config['formDesignerControls'][2]['slotId'] = 'a'
            config['formLayout']['nodes'][0]['children'][0]['children'][0]['slotId'] = 'a'
            await request(client, 'PUT', f'/forms/{cfid}', {'config':config})
            published_old = await request(client, 'GET', f'/forms/{cfid}?schema=published&scope=create')
            assert published_old['config']['formLayout']['nodes'][0]['children'][0]['children'][0]['slotId'] == 'b'
            # Designer controls survive draft save, rule preview, publication and fresh requests.
            appearance = {'title': '填写说明表', 'description': '填写后保存。', 'titleAlign': 'left',
                          'titleColor': '#334', 'backgroundColor': '#F6F8FA'}
            f = await request(client,'POST','/forms',{'name':'控件持久化','code':'controls-roundtrip',
                                                     'config': {'formAppearance': appearance}})
            fid=f['id']
            assert f['config']['formAppearance'] == appearance
            unpublished = await request(client, 'GET', f'/forms/{fid}?schema=published&scope=create')
            assert 'formAppearance' not in unpublished['config']
            await request(client,'POST',f'/forms/{fid}/fields',{'field_name':'note','label':'说明','field_type':'string','validation':{'maxBytes':32}})
            await request(client,'POST',f'/forms/{fid}/fields',{'field_name':'items','label':'明细','field_type':'json'})
            controls=[{'id':'note','source':'field','fieldKey':'note','controlType':'text','name':'说明','typeSettings':{'minLength':2,'maxLength':8,'trimMode':'trim','caseMode':'upper'},'rules':{'visible':{'enabled':True}}},
                      {'id':'items','source':'field','fieldKey':'items','controlType':'editable-table','typeSettings':{'maxRows':2,'columns':[{'key':'qty','label':'数量','type':'number','required':True}]}}]
            config={'formDesignerControls':controls,'canvasSettings':{'columns':3,'gap':16},'formAppearance':appearance}
            await request(client, 'PUT', f'/forms/{fid}',
                          {'config': {**config, 'formAppearance': {'backgroundColor': 'transparent'}}}, expected=422)
            await request(client,'PUT',f'/forms/{fid}',{'config':config})
            preview=await request(client,'POST',f'/forms/{fid}/rules/preview',{'controls':controls,'data':{'note':' ab '}})
            assert preview['data']['note']=='AB'
            loaded=await request(client,'GET',f'/forms/{fid}?schema=draft&scope=designer')
            assert loaded['config']==config
            version = await request(client,'POST',f'/forms/{fid}/publish')
            assert version['snapshot']['form']['config']['formAppearance'] == appearance
            published=await request(client,'GET',f'/forms/{fid}?schema=published&scope=create')
            assert published['config']['canvasSettings']==config['canvasSettings']
            assert published['config']['formAppearance'] == appearance
            editing = await request(client, 'GET', '/forms/code/controls-roundtrip?schema=published&scope=edit')
            assert editing['config']['formAppearance'] == appearance
            listing = await request(client, 'GET', f'/forms/{fid}?schema=published&scope=list')
            assert 'formAppearance' not in listing['config']
            assert published['fields'][0]['ui_config']['typeSettings']['maxLength']==8
            assert published['fields'][0]['validation']['maxBytes']==32
            await request(client,'POST',f'/forms/{fid}/records',{'data':{'note':'x'}},expected=422)
            record=await request(client,'POST',f'/forms/{fid}/records',{'data':{'note':' ab ','items':[{'qty':3}]}})
            restored=await request(client,'GET',f"/forms/{fid}/records/{record['id']}")
            assert restored['data']=={'note':'AB','items':[{'qty':3}]}
            controls.append({**controls[0],'id':'copy-note'})
            await request(client,'PUT',f'/forms/{fid}',{'config':{'formDesignerControls':controls}})
            cleared = await request(client, 'GET', f'/forms/{fid}?schema=draft&scope=designer')
            assert 'formAppearance' not in cleared['config']
            still_published = await request(client, 'GET', f'/forms/{fid}?schema=published&scope=create')
            assert still_published['config']['formAppearance'] == appearance
            await request(client,'POST',f'/forms/{fid}/publish',expected=409)
    finally:
        await engine.dispose()
