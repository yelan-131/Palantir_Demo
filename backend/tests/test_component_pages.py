"""Independent page publication must preserve record, tenant and approval boundaries."""
import copy
import json

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import select

from tests.test_record_service import environment, seed
from app.api import component_pages
from app.core.request_diagnostics import install_request_diagnostics
from app.models.relational import AuditLog, ComponentPageVersion, FormPermission, RolePermission
from app.services.component_page_definitions import ListSettings
from app.services.form_application_lifecycle import APPROVAL_STATUS_FIELD, audit as audit_approval


@pytest_asyncio.fixture
async def pages_environment(environment):
    db, factory, form, user, client = environment
    client._transport.app.include_router(component_pages.router, prefix='/pages')
    yield db, form, user, client


def definition():
    return {'title': '混合工作台', 'sourceFormId': 1, 'filterFields': ['title'], 'roleIds': [],
            'widgets': [
                {'id': 'total', 'type': 'metric', 'title': '记录数', 'width': 6},
                {'id': 'quantity', 'type': 'metric', 'title': '数量', 'aggregate': 'sum', 'measure': 'qty', 'width': 6},
                {'id': 'chart', 'type': 'chart', 'title': '分组', 'dimension': 'title', 'width': 12},
                {'id': 'list', 'type': 'record-list', 'title': '业务列表', 'width': 24}]}


async def create_publish(client, user, value=None):
    user['is_admin'] = True
    response = await client.post('/pages', json=value or definition())
    assert response.status_code == 200, response.text
    page = response.json()
    response = await client.post(f'/pages/{page["code"]}/publish',
        json={'definition': page['definition'], 'expectedRevision': page['revision']})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_record_tree_data_section_preserves_group_order_and_can_clear_title(pages_environment):
    db, form, user, client = pages_environment
    record = await seed(db, 'A')
    await audit_approval(db, form, record['id'], user, 'save_draft', status='draft')
    await db.commit()
    value = definition()
    value['widgets'].extend([
        {'id': 'tree', 'type': 'record-tree', 'title': '记录树',
         'groupByFields': [APPROVAL_STATUS_FIELD, 'status'], 'titleField': 'title'},
        {'id': 'filter', 'type': 'record-filter', 'title': '审批筛选',
         'targetWidgetIds': ['tree'], 'filterFields': [APPROVAL_STATUS_FIELD]},
    ])
    value['widgets'][2]['targetWidgetIds'] = ['tree']
    page = await create_publish(client, user, value)
    url = f'/pages/{page["code"]}'
    draft = copy.deepcopy(page['definition'])
    tree = next(widget for widget in draft['widgets'] if widget['id'] == 'tree')
    tree.update(groupByFields=['status', APPROVAL_STATUS_FIELD], titleField=None, title='未发布名称')
    saved = await client.post(f'{url}/widgets/tree/data/publish', json={
        'definition': draft, 'expectedRevision': page['revision'],
    })
    assert saved.status_code == 200, saved.text
    snapshots = (await client.get(f'{url}/widgets/tree/data/versions')).json()['items']
    assert [item['snapshot']['groupByFields'] for item in snapshots] == [
        ['status', APPROVAL_STATUS_FIELD], [APPROVAL_STATUS_FIELD, 'status'],
    ]
    assert [item['snapshot']['titleField'] for item in snapshots] == [None, 'title']
    assert len((await client.get(f'{url}/widgets/tree/basic/versions')).json()['items']) == 1

    user['is_admin'] = False
    public = (await client.get(url)).json()['definition']
    tree = next(widget for widget in public['widgets'] if widget['id'] == 'tree')
    assert tree['title'] == '记录树'
    assert tree['groupByFields'] == ['status', APPROVAL_STATUS_FIELD]
    assert tree.get('titleField') is None
    response = await client.post(f'{url}/data', json={
        'filter_queries': {'filter': {'filters': [{'field': APPROVAL_STATUS_FIELD, 'value': 'draft'}]}},
        'chart_values': {'chart': 'A'},
    })
    assert response.status_code == 200, response.text
    assert 'tree' not in response.json()['analyticsData']['metricValues']


@pytest.mark.asyncio
async def test_record_tree_keeps_incomplete_drafts_but_rejects_invalid_groups_on_publish(pages_environment):
    _, _, user, client = pages_environment
    user['is_admin'] = True
    value = {'title': '记录页', 'sourceFormId': 1, 'widgets': [
        {'id': 'tree', 'type': 'record-tree', 'title': '记录树'},
    ]}
    response = await client.post('/pages', json=value)
    assert response.status_code == 200, response.text
    page = response.json()
    for fields in ([], ['title', 'title'], ['missing'], [APPROVAL_STATUS_FIELD]):
        value['widgets'][0]['groupByFields'] = fields
        response = await client.post(f'/pages/{page["code"]}/preview', json={'definition': value})
        assert response.status_code == 422, response.text
        assert response.json()['detail']['widgetTargets'] == {'tree': 'data'}


def manual_tree():
    return {'id': 'tree', 'type': 'record-tree', 'title': '分类', 'treeSettings': {
        'mode': 'manual', 'height': 40, 'click': 'many',
        'nodes': [
            {'id': 'ball', 'parentId': 'valves', 'name': '球阀', 'value': 'BALL', 'icon': 'tag'},
            {'id': 'valves', 'name': '阀门', 'value': 'VALVES', 'disabled': True},
        ],
    }}


def test_record_tree_validates_node_structure_even_when_inactive():
    def chain(count):
        return [{'id': str(i), 'parentId': str(i - 1) if i else None, 'name': str(i)} for i in range(count)]

    tree = manual_tree()
    settings = tree['treeSettings']
    settings.update(mode='fields', nodes=chain(12))
    assert len(component_pages.PageWidget.model_validate(tree).treeSettings.nodes) == 12
    for nodes in (chain(13), chain(2)[1:], chain(1) * 2, [{**chain(2)[1], 'parentId': '1'}],
                  [{**chain(1)[0], 'parentId': '1'}, chain(2)[1]],
                  [{'id': str(i), 'name': '根节点'} for i in range(501)]):
        settings['nodes'] = nodes
        with pytest.raises(ValidationError):
            component_pages.PageWidget.model_validate(tree)


@pytest.mark.asyncio
async def test_record_tree_manual_without_a_form_and_hidden_inactive_configuration(pages_environment):
    _, _, user, client = pages_environment
    tree = manual_tree()
    tree.update(dataBinding={'formId': 999}, titleField='retired', groupByFields=[APPROVAL_STATUS_FIELD])
    tree['treeSettings']['fieldTargetId'] = 'obsolete'
    value = {'title': '独立树', 'widgets': [tree]}
    page = await create_publish(client, user, value)
    url = f'/pages/{page["code"]}'
    assert page['definition']['widgets'][0]['dataBinding'] == {'formId': 999}
    assert page['publishedDefinition']['widgets'][0]['treeSettings']['fieldTargetId'] == 'obsolete'
    preview = await client.post(f'{url}/preview', json={'definition': value})
    assert preview.status_code == 200, preview.text
    assert preview.json()['analyticsData']['datasetSources'] == {}
    user['is_admin'] = False
    runtime = (await client.get(url)).json()['definition']['widgets'][0]
    assert not {'dataBinding', 'titleField', 'groupByFields'}.intersection(runtime)
    assert 'fieldTargetId' not in runtime['treeSettings']
    assert [node['id'] for node in runtime['treeSettings']['nodes']] == ['ball', 'valves']
    assert runtime['treeSettings']['nodes'][1]['disabled']
    assert (await client.post(f'{url}/data', json={})).json()['analyticsData']['datasetSources'] == {}


@pytest.mark.asyncio
async def test_record_tree_sections_switch_modes_and_preserve_unpublished_changes(pages_environment):
    _, _, user, client = pages_environment
    tree = manual_tree()
    tree.update(dataBinding={'formId': 1}, groupByFields=['status'], titleField='title')
    page = await create_publish(client, user, {'title': '组件页', 'widgets': [tree]})
    url = f'/pages/{page["code"]}'
    settings = tree['treeSettings']
    settings.update(mode='fields', search=False, height=36, fieldTargetId=None)
    settings['nodes'][0]['name'] = '新球阀'
    draft = {'title': '组件页', 'widgets': [tree]}
    data_release = await client.post(f'{url}/widgets/tree/data/publish', json={
        'definition': draft, 'expectedRevision': page['revision']})
    assert data_release.status_code == 200, data_release.text
    live = data_release.json()['publishedDefinition']['widgets'][0]['treeSettings']
    assert live['mode'] == 'fields' and live['nodes'][0]['name'] == '新球阀'
    assert live['height'] == 40 and live['search']
    settings.update(mode='manual')
    basic_release = await client.post(f'{url}/widgets/tree/basic/publish', json={
        'definition': draft, 'expectedRevision': data_release.json()['revision']})
    assert basic_release.status_code == 200, basic_release.text
    live = basic_release.json()['publishedDefinition']['widgets'][0]['treeSettings']
    assert live['height'] == 36 and not live['search'] and live['mode'] == 'fields'
    assert basic_release.json()['definition']['widgets'][0]['treeSettings']['mode'] == 'manual'
    snapshots = (await client.get(f'{url}/widgets/tree/data/versions')).json()['items']
    assert [snapshot['snapshot']['treeSettings']['mode'] for snapshot in snapshots] == ['fields', 'manual']
    restored = component_pages.merge_widget_section(basic_release.json()['publishedDefinition']['widgets'][0],
                                                    snapshots[1]['snapshot'], 'data')
    assert restored['treeSettings']['mode'] == 'manual' and restored['treeSettings']['height'] == 36
    assert restored['treeSettings']['nodes'][0]['name'] == '球阀'
    user['is_admin'] = False
    public = (await client.get(url)).json()['definition']['widgets'][0]
    assert 'nodes' not in public['treeSettings']
    assert public['groupByFields'] == ['status'] and public['titleField'] == 'title'


@pytest.mark.asyncio
async def test_record_tree_links_are_checked_against_the_active_mode_and_list_access(pages_environment):
    _, _, user, client = pages_environment
    tree = manual_tree()
    tree.update(groupByFields=['title'], dataBinding={'formId': 2})
    settings = tree['treeSettings']
    settings.update(manualTargetId='list', matchField='title', fieldTargetId='list')
    target = {'id': 'list', 'type': 'record-list', 'title': '业务列表', 'dataBinding': {'formId': 1},
              'accessGroups': []}
    value = {'title': '联动', 'widgets': [tree, target]}
    page = await create_publish(client, user, value)
    url = f'/pages/{page["code"]}'
    for change in ({'nodes': []}, {'nodes': [{'id': 'a', 'name': ' '}]}, {'manualTargetId': 'missing'},
                   {'manualTargetId': 'tree'}, {'matchField': None}, {'matchField': 'unavailable'},
                   {'nodes': [{'id': 'a', 'name': '空值'}]}, {'mode': 'fields'}):
        edited = copy.deepcopy(value)
        edited['widgets'][0]['treeSettings'].update(change)
        preview = await client.post(f'{url}/preview', json={'definition': edited})
        assert preview.status_code == 422, preview.text
        assert preview.json()['detail']['widgetTargets'] == {'tree': 'data'}
    for kind in ('chart', 'record-filter'):
        incoming = {'id': 'incoming', 'type': kind, 'title': '联动源', 'targetWidgetIds': ['tree'],
                    'dimension': 'title', 'dataBinding': {'formId': 1}}
        preview = await client.post(f'{url}/preview', json={'definition': {**value, 'widgets': [tree, target, incoming]}})
        assert preview.status_code == 422, preview.text
        assert 'incoming' in preview.json()['detail']['widgetTargets']
    settings.update(mode='fields', matchField='inactive')
    tree.update(dataBinding={'formId': 1})
    assert (await client.post(f'{url}/preview', json={'definition': value})).status_code == 200
    settings.update(mode='manual', click='toggle')
    assert (await client.post(f'{url}/preview', json={'definition': value})).status_code == 200
    settings.update(nodes=[])
    saved = await client.put(f'{url}/draft', json={'definition': value, 'expectedRevision': page['revision']})
    assert saved.status_code == 200, saved.text
    user['is_admin'] = False
    public = (await client.get(url)).json()['definition']['widgets']
    assert len(public) == 1
    assert not {'manualTargetId', 'matchField', 'fieldTargetId'}.intersection(public[0]['treeSettings'])


@pytest.mark.asyncio
async def test_record_tree_selected_records_filter_both_storage_modes_without_bypassing_row_access(pages_environment):
    db, _, user, client = pages_environment
    first = await seed(db, 'first')
    await seed(db, 'unselected')
    second = await seed(db, 'second', uid=2)
    db.add(RolePermission(tenant_id=1, role_id=1, resource_type='form', resource_key='1',
                          action='view', effect='allow', data_scope='self'))
    await db.commit()

    async def list_by_ids(ids):
        filters = [{'field': '_record_id', 'op': 'in', 'value': ids}]
        return await client.get('/forms/1/records', params={'filters': json.dumps(filters)})

    for admin in (False, True):
        user['is_admin'] = admin
        response = await list_by_ids([first['id'], str(second['id']), first['id']])
        assert response.status_code == 200, response.text
        assert [record['id'] for record in response.json()['data']] == (
            [second['id'], first['id']] if admin else [first['id']])
    for invalid in ([], [True], [-1], [2**63], ['1,2'], [1] * 1001):
        rejected = await list_by_ids(invalid)
        assert rejected.status_code == 422, rejected.text
        assert rejected.headers['X-Error-Code'] == 'RECORD_FILTER_INVALID'


@pytest.mark.asyncio
async def test_shared_form_lists_publish_as_an_application_page(environment, monkeypatch):
    from app.api import applications
    from app.api.deps import get_db
    from app.models.relational import Application

    db, factory, _, user, client = environment
    user['is_admin'] = True
    app_api = client._transport.app
    app_api.include_router(component_pages.router, prefix='/pages')
    app_api.include_router(applications.router, prefix='/applications')

    async def fresh_session():
        async with factory() as session:
            yield session

    async def query_fixture_database(query):
        async with factory() as session:
            return await query(session)

    app_api.dependency_overrides[get_db] = fresh_session
    monkeypatch.setattr(applications, 'safe_db_call', query_fixture_database)

    source_response = await client.post('/forms', json={
        'name': '业务申请', 'code': 'shared-request-source', 'config': {'assemblyKind': 'interaction'},
    })
    assert source_response.status_code == 200, source_response.text
    source_id = source_response.json()['data']['id']
    for name, label in [('title', '申请主题'), ('status', '处理状态')]:
        response = await client.post(f'/forms/{source_id}/fields', json={
            'field_name': name, 'label': label, 'field_type': 'string', 'sortable': True,
        })
        assert response.status_code == 200, response.text
    response = await client.post(f'/forms/{source_id}/publish')
    assert response.status_code == 200, response.text
    source_schema = await client.get(f'/forms/{source_id}?schema=published&scope=list')
    assert source_schema.status_code == 200, source_schema.text
    assert not source_schema.json()['data']['config']['viewConfig']
    for title, status in [('新申请', '待审批'), ('旧申请', '已通过')]:
        response = await client.post(f'/forms/{source_id}/records', json={'data': {'title': title, 'status': status}})
        assert response.status_code == 200, response.text

    draft = await client.post('/pages', json={'title': '申请处理'})
    assert draft.status_code == 200, draft.text
    page = draft.json()
    binding = {'formId': source_id}
    definition = {**page['definition'], 'widgets': [
        {'id': 'pending', 'type': 'record-list', 'title': '待审批申请', 'dataBinding': binding,
         'listSettings': {'columns': ['title', 'status'], 'rowClick': 'detail'}},
        {'id': 'approved', 'type': 'record-list', 'title': '已通过申请', 'dataBinding': binding,
         'listSettings': {'columns': ['status', 'title'], 'rowClick': 'none'}},
        {'id': 'filter', 'type': 'record-filter', 'title': '状态筛选', 'dataBinding': binding,
         'filterFields': ['status'], 'targetWidgetIds': ['pending']},
    ]}
    response = await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': definition, 'expectedRevision': page['revision'],
    })
    assert response.status_code == 200, response.text

    app = Application(tenant_id=1, name='申请管理', code='request-management', status='published')
    db.add(app)
    await db.commit()
    menu = await client.post(f'/forms/applications/{app.id}/menu-nodes', json={
        'title': '申请处理', 'node_type': 'page', 'page_code': page['code'],
    })
    assert menu.status_code == 200, menu.text
    menu_response = await client.get(f'/applications/{app.id}/menus')
    assert menu_response.status_code == 200, menu_response.text
    [entry] = menu_response.json()['data']
    assert entry['route_path'] == f'/pages/{page["code"]}'
    loaded = await client.get(entry['route_path'])
    assert loaded.status_code == 200, loaded.text
    first, second, filter_widget = loaded.json()['definition']['widgets']
    assert first['dataBinding'] == second['dataBinding'] == binding
    assert first['listSettings']['columns'] == ['title', 'status']
    assert second['listSettings']['columns'] == ['status', 'title']
    assert (first['listSettings']['rowClick'], second['listSettings']['rowClick']) == ('detail', 'none')
    assert filter_widget['targetWidgetIds'] == ['pending']
    records = await client.get(f'/forms/{source_id}/records')
    assert records.status_code == 200, records.text
    assert {row['data']['status'] for row in records.json()['data']} == {'待审批', '已通过'}


@pytest.mark.asyncio
async def test_page_drafts_do_not_publish_business_or_page_changes(pages_environment):
    db, form, user, client = pages_environment
    form.config = {'viewConfigDraft': {'privateDraft': True}, 'permissionDesignDraft': {'roles': {}},
                   'workflowDesigner': {'draftWorkflowId': 99}}
    await db.commit()
    before = copy.deepcopy(form.config)
    page = await create_publish(client, user)
    code = page['code']
    modified = {**page['definition'], 'title': '未发布标题'}
    response = await client.put(f'/pages/{code}/draft', json={'definition': modified, 'expectedRevision': page['revision']})
    assert response.status_code == 200, response.text
    assert (await client.get(f'/pages/{code}')).json()['definition']['title'] == '混合工作台'
    assert (await client.get(f'/pages/{code}/editor')).json()['definition']['title'] == '未发布标题'
    assert (await client.post(f'/pages/{code}/publish', json={'definition': modified, 'expectedRevision': page['revision']})).status_code == 409
    await db.refresh(form)
    assert form.config == before
    snapshots = (await db.scalars(select(ComponentPageVersion))).all()
    assert len(snapshots) == 1
    assert snapshots[0].definition['title'] == '混合工作台'


@pytest.mark.asyncio
async def test_page_draft_and_publication_report_their_own_widget_changes(pages_environment):
    db, _, user, client = pages_environment
    page = await create_publish(client, user)
    code = page['code']
    updated = copy.deepcopy(page['definition'])
    widget = updated['widgets'][0]
    widget['title'] = '已修改的计数'
    revised = await client.put(
        f'/pages/{code}/draft', json={'definition': updated, 'expectedRevision': page['revision']},
    )
    assert revised.status_code == 200, revised.text
    same = await client.put(
        f'/pages/{code}/draft', json={'definition': updated, 'expectedRevision': revised.json()['revision']},
    )
    assert same.status_code == 200, same.text
    release = await client.post(
        f'/pages/{code}/publish', json={'definition': updated, 'expectedRevision': same.json()['revision']},
    )
    assert release.status_code == 200, release.text
    events = (await db.scalars(select(AuditLog).where(
        AuditLog.resource_type == 'component_page', AuditLog.action.in_(['save_draft', 'publish']),
    ).order_by(AuditLog.id))).all()
    assert [event.action for event in events] == ['publish', 'save_draft', 'publish']
    draft, release = (json.loads(event.new_values) for event in events[1:])
    change = {'kind': 'component', 'action': 'update', 'label': '已修改的计数', 'key': 'total', 'properties': ['title']}
    assert draft['changes'] == release['changes'] == [change]
    assert draft['version'] == release['previous_version'] == page['publishedVersion']
    assert release['version'] == page['publishedVersion'] + 1


@pytest.mark.asyncio
async def test_filters_aggregate_all_authorized_records_and_reflect_writes(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'A'); await seed(db, 'B')
    page = await create_publish(client, user)
    user['is_admin'] = False
    path = f'/pages/{page["code"]}/data'
    data = (await client.post(path, json={'filters': {}})).json()['analyticsData']
    assert data['metricValues'] == {'total': 2, 'quantity': 4, 'chart': 2}
    assert not data['errors']
    filtered = (await client.post(path, json={'filters': {'title': 'A'}})).json()['analyticsData']
    assert filtered['metricValues']['total'] == 1
    await seed(db, 'A')
    filtered = (await client.post(path, json={'filters': {'title': 'A'}})).json()['analyticsData']
    assert filtered['metricValues']['total'] == 2
    assert filtered['metricValues']['quantity'] == 4
    assert set(filtered['filterOptions']['title']) == {'A', 'B'}
    assert (await client.post(path, json={'filters': {'secret': 'private'}})).status_code == 422


@pytest.mark.asyncio
async def test_page_access_never_grants_record_or_statistics_permissions(pages_environment):
    db, form, user, client = pages_environment
    await seed(db, 'A')
    page = await create_publish(client, user)
    user['is_admin'] = False
    db.add(FormPermission(tenant_id=1, form_id=1, role_id=1, action='view', effect='deny'))
    await db.commit()
    assert (await client.get(f'/pages/{page["code"]}')).status_code == 200
    data = (await client.post(f'/pages/{page["code"]}/data', json={})).json()['analyticsData']
    assert data['errors']
    assert data['widgets']['total']['metricValues']['total'] is None
    assert data['filterOptions']['title'] == []
    assert (await client.get('/forms/1/records')).status_code == 403


@pytest.mark.asyncio
async def test_statistics_honor_row_and_field_scopes(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'Mine', uid=1); await seed(db, 'Other', uid=2)
    page = await create_publish(client, user)
    user['is_admin'] = False
    db.add(RolePermission(tenant_id=1, role_id=1, resource_type='form', resource_key='1',
                          action='view', effect='allow', data_scope='own'))
    await db.commit()
    data = (await client.post(f'/pages/{page["code"]}/data', json={})).json()['analyticsData']
    assert data['metricValues']['total'] == 1
    assert data['filterOptions']['title'] == ['Mine']
    db.add(FormPermission(tenant_id=1, form_id=1, role_id=1, field_name='qty', action='view', effect='deny'))
    # RolePermission is deliberately higher precedence; use its field restriction.
    permission = await db.scalar(select(RolePermission))
    permission.field_rules_json = {'fields': {'qty': {'visible': False}}}
    await db.commit()
    data = (await client.post(f'/pages/{page["code"]}/data', json={})).json()['analyticsData']
    assert data['errors']
    assert 'qty' not in data['fieldLabels']['source']


@pytest.mark.asyncio
async def test_role_audiences_tenants_and_admin_editing(pages_environment):
    _, _, user, client = pages_environment
    value = definition(); value['roleIds'] = [1]
    page = await create_publish(client, user, value)
    code = page['code']
    user['is_admin'] = False
    assert (await client.get(f'/pages/{code}')).status_code == 200
    assert (await client.get(f'/pages/{code}/editor')).status_code == 403
    assert (await client.post('/pages', json=value)).status_code == 403
    user['uid'] = 99
    assert (await client.get(f'/pages/{code}')).status_code == 403
    assert (await client.post(f'/pages/{code}/data', json={})).status_code == 403
    assert (await client.get('/pages')).json()['items'] == []
    user['tenant_id'] = 2; user['is_admin'] = True
    assert (await client.get(f'/pages/{code}')).status_code == 404
    assert (await client.get(f'/pages/{code}/editor')).status_code == 404
    assert (await client.post('/pages', json=value)).status_code == 422


@pytest.mark.asyncio
async def test_publish_validates_references_without_modifying_live_page(pages_environment):
    _, _, user, client = pages_environment
    page = await create_publish(client, user)
    for change in ('dimension', 'measure', 'role'):
        invalid = copy.deepcopy(page['definition'])
        if change == 'dimension': invalid['widgets'][2]['dimension'] = 'missing'
        if change == 'measure': invalid['widgets'][1]['measure'] = 'title'
        if change == 'role': invalid['roleIds'] = [999]
        response = await client.post(f'/pages/{page["code"]}/publish', json={'definition': invalid, 'expectedRevision': page['revision']})
        assert response.status_code == 422, response.text
    current = (await client.get(f'/pages/{page["code"]}')).json()
    assert current['publishedVersion'] == 1
    assert current['definition'] == page['definition']


@pytest.mark.asyncio
async def test_list_only_page_filters_do_not_require_statistics(pages_environment):
    db, form, user, client = pages_environment
    await seed(db, 'A'); await seed(db, 'B')
    form.config = {'permissionDesign': {'roles': {'reader': {'data': {'ownership': {'statistics': False}}}}}}
    await db.commit()
    value = definition(); value['widgets'] = [value['widgets'][-1]]
    page = await create_publish(client, user, value)
    user['is_admin'] = False
    response = await client.post(f'/pages/{page["code"]}/data', json={})
    assert response.status_code == 200, response.text
    assert response.json()['analyticsData']['filterOptions']['title'] == ['A', 'B']


@pytest.mark.asyncio
async def test_new_page_is_private_draft_until_first_publication(pages_environment):
    _, _, user, client = pages_environment
    user['is_admin'] = True
    response = await client.post('/pages', json=definition())
    code = response.json()['code']
    assert (await client.get(f'/pages/{code}')).status_code == 404
    assert (await client.post(f'/pages/{code}/data', json={})).status_code == 404
    user['is_admin'] = False
    assert (await client.get('/pages')).json()['items'] == []


@pytest.mark.asyncio
async def test_page_record_create_edit_submit_and_approval_share_the_existing_flow(pages_environment, monkeypatch):
    from unittest.mock import AsyncMock
    from app.api import forms, workflow
    from app.services import form_admin
    from app.models.relational import WorkflowInstance
    from app.services.form_approval_config import save_approval_settings
    db, _, user, client = pages_environment
    monkeypatch.setattr(forms, 'write_audit_log', AsyncMock())
    monkeypatch.setattr(form_admin, 'write_audit_log', AsyncMock())
    await save_approval_settings(db, 1, 1, 1, {'enabled': True,
        'stages': [{'name': 'Review', 'approver_ids': [2], 'approval_mode': 'single'}]})
    await db.commit()
    page = await create_publish(client, user)
    user['is_admin'] = False
    response = await client.post('/forms/1/records', json={'data': {'title': 'Page request', 'qty': 5}})
    assert response.status_code == 200, response.text
    record = response.json()['data']
    assert record['_approval']['can_submit']
    path = f'/forms/1/records/{record["id"]}'
    data_path = f'/pages/{page["code"]}/data'
    assert (await client.post(data_path, json={})).json()['analyticsData']['metricValues']['quantity'] == 5
    response = await client.put(path, json={'data': {'qty': 9}})
    assert response.status_code == 200, response.text
    assert (await client.post(data_path, json={})).json()['analyticsData']['metricValues']['quantity'] == 9
    response = await client.post(path + '/submit', json={'expected_status': 'draft'})
    assert response.status_code == 200, response.text
    workflow_id = response.json()['data']['_approval']['workflow_id']
    assert (await client.put(path, json={'data': {'qty': 99}})).status_code == 409
    instance = await db.get(WorkflowInstance, workflow_id)
    assert instance.workflow_version == 1
    await workflow._act_on_step(workflow_id, workflow.StepApprovalRequest(comment='Accepted'), 'approve',
                               user={**user, 'uid': 2}, db=db)
    await db.commit()
    response = await client.get(path)
    assert response.json()['data']['_approval']['status'] == 'approved'
    assert (await client.post(data_path, json={})).json()['analyticsData']['metricValues']['quantity'] == 9


@pytest.mark.asyncio
async def test_new_business_form_binding_is_idempotent_and_keeps_field_drafts(pages_environment):
    db, form, user, client = pages_environment
    user['is_admin'] = True
    form.config = {'assemblyKind': 'interaction', 'componentPageEnabled': True, 'viewConfigDraft': {'private': True}}
    form.status = 'draft'
    await db.commit()
    pending = (await client.get('/pages/forms/record-contract/binding')).json()
    assert pending['enabled'] and pending['code'] is None
    response = await client.post('/pages/forms/1/binding')
    assert response.status_code == 200, response.text
    page = response.json()
    assert [w['type'] for w in page['definition']['widgets']] == ['record-list']
    assert page['definition']['widgets'][0]['showFilters'] is True
    assert page['definition']['sourceFormId'] == 1
    assert page['hostForm']['id'] == 1
    assert (await client.post('/pages/forms/1/binding')).json()['code'] == page['code']
    assert (await client.get('/pages/forms/1/binding')).json()['code'] == page['code']
    await db.refresh(form)
    assert form.status == 'draft'
    assert form.config['viewConfigDraft'] == {'private': True}
    user['is_admin'] = False
    assert (await client.get('/pages/forms/1/binding')).status_code == 404
    assert (await client.post('/pages/forms/1/binding')).status_code == 403


@pytest.mark.asyncio
async def test_new_analytics_form_uses_same_page_with_business_source(pages_environment):
    from app.models.relational import Form
    db, _, user, client = pages_environment
    user['is_admin'] = True
    host = Form(id=8, tenant_id=1, code='new-board', name='新看板', status='draft',
                config={'assemblyKind': 'analysis', 'componentPageEnabled': True})
    db.add(host); await db.commit()
    response = await client.post('/pages/forms/8/binding')
    assert response.status_code == 200, response.text
    page = response.json()
    assert page['definition']['widgets'][0]['type'] == 'metric'
    response = await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': page['definition'], 'expectedRevision': page['revision']})
    assert response.status_code == 422
    value = {**page['definition'], 'sourceFormId': 1}
    response = await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': value, 'expectedRevision': page['revision']})
    assert response.status_code == 200, response.text
    await db.refresh(host)
    assert host.status == 'draft'
    user['is_admin'] = False
    assert (await client.get(f'/pages/{page["code"]}')).status_code == 404


@pytest.mark.asyncio
async def test_bound_page_respects_host_visibility_and_cannot_be_reassigned(pages_environment):
    from app.models.relational import Form
    db, form, user, client = pages_environment
    page = await create_publish(client, user)
    response = await client.post('/pages/forms/1/binding', json={'existingCode': page['code']})
    assert response.status_code == 200, response.text
    assert response.json()['hostForm']['id'] == 1
    db.add(Form(id=9, tenant_id=1, code='other-host', name='Other', status='published'))
    await db.commit()
    assert (await client.post('/pages/forms/9/binding', json={'existingCode': page['code']})).status_code == 409
    user['is_admin'] = False
    assert (await client.get(f'/pages/{page["code"]}')).status_code == 200
    form.status = 'disabled'; await db.commit()
    assert (await client.get(f'/pages/{page["code"]}')).status_code == 404
    assert (await client.post(f'/pages/{page["code"]}/data', json={})).status_code == 404
    assert (await client.get('/pages')).json()['items'] == []
    user.update(is_admin=True, tenant_id=2)
    assert (await client.post('/pages/forms/1/binding')).status_code == 404


@pytest.mark.asyncio
async def test_draft_live_preview_never_saves_or_publishes(pages_environment):
    db, _, user, client = pages_environment
    await seed(db,'A');await seed(db,'B')
    page=await create_publish(client,user)
    preview=copy.deepcopy(page['definition'])
    preview['widgets'][1]['aggregate']='count'
    preview['style']={'componentGap':20,'cardRadius':12}
    response=await client.post(f'/pages/{page["code"]}/preview',json={'definition':preview,'filters':{'title':'A'}})
    assert response.status_code==200,response.text
    assert response.json()['analyticsData']['metricValues']['quantity']==1
    current=(await client.get(f'/pages/{page["code"]}/editor')).json()
    assert current['revision']==page['revision']
    assert current['definition']==page['definition']
    assert current['publishedDefinition']==page['publishedDefinition']
    user['is_admin']=False
    assert (await client.post(f'/pages/{page["code"]}/preview',json={'definition':preview})).status_code==403


@pytest.mark.asyncio
async def test_draft_preview_includes_ratio_operands_only_for_requested_widget(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'A')
    await seed(db, 'B')
    value = definition()
    for widget in value['widgets'][:2]:
        widget.update(expression='sum(qty) / count(*)', format='percent')
    value['widgets'].append({'id': 'filter', 'type': 'record-filter', 'title': '主题筛选',
                             'filterFields': ['title'], 'targetWidgetIds': ['quantity']})
    page = await create_publish(client, user, value)
    path = f'/pages/{page["code"]}'
    request_body = {'definition': page['definition'], 'calculation_widget_id': 'quantity',
                    'filter_queries': {'filter': {'filters': [{'field': 'title', 'op': 'equals', 'value': 'A'}]}}}
    response = await client.post(f'{path}/preview', json=request_body)
    assert response.status_code == 200, response.text
    widgets = response.json()['analyticsData']['widgets']
    assert widgets['quantity']['metricValues']['quantity'] == 200
    assert widgets['quantity']['total'] == 1
    assert widgets['quantity']['calculationDetails'] == {'quantity': {'numerator': 2, 'denominator': 1}}
    assert set(widgets) == {'quantity'}

    response = await client.post(f'{path}/preview', json={'definition': page['definition']})
    assert response.status_code == 200, response.text
    assert 'calculationDetails' not in response.json()['analyticsData']['widgets']['quantity']
    response = await client.post(f'{path}/preview', json={**request_body, 'calculation_widget_id': 'list'})
    assert response.status_code == 422, response.text
    response = await client.post(f'{path}/data', json={'calculation_widget_id': 'quantity'})
    assert response.status_code == 200, response.text
    assert 'calculationDetails' not in response.json()['analyticsData']['widgets']['quantity']


@pytest.mark.asyncio
async def test_metric_trial_ignores_unrelated_draft_errors_and_retains_active_chart_filter(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'A')
    await seed(db, 'B')
    page = await create_publish(client, user)
    draft = copy.deepcopy(page['definition'])
    total, quantity, chart, _ = draft['widgets']
    total['expression'] = 'sum(nonexistent)'
    quantity.update(expression='sum(qty) / count(*)', format='percent', targetWidgetIds=['removed'])
    chart.update(expression='sum(secret)', targetWidgetIds=['quantity', 'removed'])
    draft['widgets'].append({'id': 'incomplete', 'type': 'chart', 'title': '待配置图表'})
    path = f'/pages/{page["code"]}/preview'
    request_body = {'definition': draft, 'chart_values': {'chart': 'B', 'unrelated': 'A'}}
    assert (await client.post(path, json=request_body)).status_code == 422

    response = await client.post(path, json={**request_body, 'calculation_widget_id': 'quantity'})
    assert response.status_code == 200, response.text
    data = response.json()['analyticsData']
    assert not data['errors']
    assert set(data['widgets']) == {'quantity'}
    assert data['widgets']['quantity']['total'] == 1
    assert data['widgets']['quantity']['calculationDetails'] == {'quantity': {'numerator': 2, 'denominator': 1}}

    response = await client.post(path, json={**request_body, 'calculation_widget_id': 'quantity', 'filters': {'title': 'A'}})
    assert response.status_code == 200, response.text
    assert response.json()['analyticsData']['widgets']['quantity']['total'] == 0

    chart['dimension'] = None
    response = await client.post(path, json={**request_body, 'calculation_widget_id': 'quantity'})
    assert response.status_code == 422, response.text
    assert response.json()['detail']['widgetTargets'] == {'chart': 'data'}


@pytest.mark.asyncio
async def test_component_metric_errors_only_consider_matching_records(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'Outside')
    user['is_admin'] = True
    created = await client.post('/forms/1/records', json={'data': {'title': 'Inside', 'secret': '8', 'qty': 2}})
    assert created.status_code == 200, created.text
    value = definition()
    value['widgets'][1].update(expression='sum(secret) / sum(qty)', format='percent')
    value['widgets'].append({'id': 'filter', 'type': 'record-filter', 'title': '主题筛选',
                             'filterFields': ['title'], 'targetWidgetIds': ['quantity']})
    page = await create_publish(client, user, value)
    path = f'/pages/{page["code"]}'
    query = {'filter_queries': {'filter': {'filters': [{'field': 'title', 'op': 'equals', 'value': 'Inside'}]}}}
    for endpoint, payload in [('data', query), ('preview', {**query, 'definition': page['definition'], 'calculation_widget_id': 'quantity'})]:
        response = await client.post(f'{path}/{endpoint}', json=payload)
        assert response.status_code == 200, response.text
        data = response.json()['analyticsData']
        assert not data['errors']
        assert data['metricValues']['quantity'] == 400
        assert data['widgets']['quantity']['total'] == 1

    draft = copy.deepcopy(page['definition'])
    draft['widgets'][1].update(expression='sum(secret)', format='number')
    response = await client.post(f'{path}/preview', json={
        'definition': draft, 'widget_filters': {'quantity': {'title': 'Inside'}}, 'calculation_widget_id': 'quantity'})
    assert response.status_code == 200, response.text
    data = response.json()['analyticsData']
    assert not data['errors']
    assert data['metricValues'] == {'quantity': 8}


@pytest.mark.asyncio
async def test_preview_locates_structural_widget_errors_without_changing_publish(pages_environment):
    _, _, user, client = pages_environment
    page = await create_publish(client, user)
    code = page['code']
    cases = [
        (2, {'dimension': None}, 'data', '图表需要选择分组字段'),
        (1, {'measure': None}, 'data', '求和需要有效的数值字段'),
        (2, {'dataBinding': {'formId': 99999}}, 'data', '业务数据来源不存在'),
        (2, {'targetWidgetIds': ['missing']}, 'interaction', '组件联动目标不存在或指向自身'),
        (2, {'targetWidgetIds': ['list'], 'dataBinding': {'formId': 99999}}, 'interaction', '当前联动仅支持相同业务数据来源的组件'),
        (3, {'listSettings': {'columns': ['title', 'title']}}, 'data', '列表显示列不能重复'),
        (2, {'dimension': 'archived_column'}, 'data', '页面引用了不存在或已归档的字段'),
    ]
    for index, patch, target, message in cases:
        broken = copy.deepcopy(page['definition'])
        widget = broken['widgets'][index]
        widget.update(patch)
        response = await client.post(f'/pages/{code}/preview', json={'definition': broken})
        assert response.status_code == 422, response.text
        assert response.json()['detail'] == {
            'errors': [message], 'widgetErrors': {widget['id']: [message]}, 'widgetTargets': {widget['id']: target},
        }
        response = await client.post(f'/pages/{code}/publish', json={
            'definition': broken, 'expectedRevision': page['revision'],
        })
        assert response.status_code == 422 and response.json()['detail'] == message

    broken = copy.deepcopy(page['definition'])
    broken['sourceFormId'] = None
    response = await client.post(f'/pages/{code}/preview', json={'definition': broken})
    assert response.status_code == 422
    assert response.json()['detail']['widgetTargets'] == {'total': 'data'}

    broken = copy.deepcopy(page['definition'])
    broken['filterFields'] = ['archived_column']
    response = await client.post(f'/pages/{code}/preview', json={'definition': broken})
    assert response.status_code == 422 and response.json()['detail'] == '页面引用了不存在或已归档的字段'

    current = (await client.get(f'/pages/{code}/editor')).json()
    assert current['revision'] == page['revision']
    assert current['definition'] == page['definition']
    assert current['publishedDefinition'] == page['publishedDefinition']


@pytest.mark.asyncio
async def test_presentation_and_interaction_settings_survive_publication(pages_environment):
    _, _, user, client=pages_environment
    value=definition()
    value['style']={'componentGap':16,'cardRadius':10}
    value['widgets'][2].update(height=360,interaction='none')
    page=await create_publish(client,user,value)
    current=(await client.get(f'/pages/{page["code"]}')).json()['definition']
    assert {key: current['style'][key] for key in value['style']} == value['style']
    assert current['widgets'][2]['height']==360
    assert current['widgets'][2]['interaction']=='none'
    invalid=copy.deepcopy(current);invalid['style']['componentGap']=1000
    assert (await client.put(f'/pages/{page["code"]}/draft',json={'definition':invalid,'expectedRevision':page['revision']})).status_code==422

@pytest.mark.asyncio
async def test_detached_filters_publish_without_analytics_and_require_valid_targets(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'A')
    value = definition()
    value['widgets'] = [
        {'id': 'filters', 'type': 'record-filter', 'title': '筛选', 'targetWidgetIds': ['list'], 'filterFields': ['title']},
        {'id': 'list', 'type': 'record-list', 'title': '列表', 'showFilters': False}]
    page = await create_publish(client, user, value)
    response = await client.post(f'/pages/{page["code"]}/data', json={'filters': {}})
    assert response.status_code == 200, response.text
    assert response.json()['analyticsData']['errors'] == []
    assert component_pages.analytics_design(component_pages.PageDefinition.model_validate(value))['widgets'] == []
    for targets in ([], ['missing'], ['filters']):
        value['widgets'][0]['targetWidgetIds'] = targets
        response = await client.post(f'/pages/{page["code"]}/publish', json={'definition': value, 'expectedRevision': page['revision']})
        assert response.status_code == 422, response.text
    value['widgets'][0]['targetWidgetIds'] = ['list']
    value['widgets'][0]['filterFields'] = ['missing']
    response = await client.post(f'/pages/{page["code"]}/publish', json={'definition': value, 'expectedRevision': page['revision']})
    assert response.status_code == 422, response.text
    assert 'standaloneFilter' not in page['publishedDefinition']['widgets'][0]
    for fields, targets, message in [
        ([], ['list'], '筛选组件至少需要一个筛选条件'),
        (['title'], [], '筛选组件需要关联有效的业务列表、树状视图、指标或图表'),
        (['title'], ['missing'], '组件联动目标不存在或指向自身'),
    ]:
        value['widgets'][0].update(
            standaloneFilter=True, filterFields=fields, targetWidgetIds=targets,
            filterSettings={'showKeyword': False},
        )
        response = await client.post(f'/pages/{page["code"]}/preview', json={'definition': value})
        assert response.status_code == 422, response.text
        assert response.json()['detail'] == {
            'errors': [message], 'widgetErrors': {'filters': [message]}, 'widgetTargets': {'filters': 'data'},
        }

@pytest.mark.asyncio
async def test_dashboard_options_round_trip_and_targeted_statistics(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'A'); await seed(db, 'B')
    value = definition()
    value['style'] = {'preset': 'executive', 'background': '#f1f3f8', 'cardBorder': 'strong',
                      'chartPalette': 'business', 'tableDensity': 'compact', 'filterTheme': 'panel', 'refreshInterval': 60}
    value['widgets'][1].update(aggregate='avg', format='currency', unit='件', threshold='红色 > 1',
                               width=18, appearance={'subtitle': '平均数量', 'palette': 'warning', 'radius': 12})
    value['widgets'][2].update(chartType='pie', interaction='filter', targetWidgetIds=['quantity'],
                               appearance={'showLabels': True, 'showLegend': False, 'smooth': True})
    page = await create_publish(client, user, value)
    public = (await client.get(f'/pages/{page["code"]}')).json()['definition']
    assert public['widgets'][1]['appearance']['radius'] == 12
    assert public['widgets'][2]['chartType'] == 'pie'
    assert public['style']['chartPalette'] == 'business'
    response = await client.post(f'/pages/{page["code"]}/data', json={'filters': {}, 'widget_filters': {'total': {'title': 'A'}}})
    assert response.status_code == 200, response.text
    data = response.json()['analyticsData']
    assert not data['errors']
    assert data['widgets']['total']['metricValues']['total'] == 1
    assert data['widgets']['quantity']['metricValues']['quantity'] == 2
    assert len(data['widgets']['chart']['series']) == 2
    for filters in ({'missing': {'title': 'A'}}, {'list': {'title': 'A'}}, {'total': {'secret': 'private'}}):
        response = await client.post(f'/pages/{page["code"]}/data', json={'filters': {}, 'widget_filters': filters})
        assert response.status_code in {403, 422}, response.text
    for kind in ('bar', 'line', 'pie', 'rank-table'):
        value['widgets'][2]['chartType'] = kind
        response = await client.post(f'/pages/{page["code"]}/preview', json={'definition': value})
        assert response.status_code == 200, response.text
        assert not response.json()['analyticsData']['errors']
    value['widgets'][2]['targetWidgetIds'] = ['missing']
    response = await client.post(f'/pages/{page["code"]}/publish', json={'definition': value, 'expectedRevision': page['revision']})
    assert response.status_code == 422

@pytest.mark.asyncio
async def test_dashboard_presentation_bounds_are_validated(pages_environment):
    _, _, user, client = pages_environment
    user['is_admin'] = True
    for style in ({'background': 'url(javascript:bad)'}, {'refreshInterval': -1}, {'chartPalette': 'unknown'}):
        response = await client.post('/pages', json={**definition(), 'style': style})
        assert response.status_code == 422
    value = definition()
    value['widgets'][0]['appearance'] = {'radius': 100}
    assert (await client.post('/pages', json=value)).status_code == 422

@pytest.mark.asyncio
async def test_business_component_settings_publish_and_reject_stale_bindings(pages_environment):
    db, form, user, client = pages_environment
    form.config = {'viewConfig': {'filters': [{'fieldName': 'title', 'enabled': True}],
        'table': {'columns': [{'fieldName': 'title', 'enabled': True}, {'fieldName': 'qty', 'enabled': True}]}}}
    await db.commit()
    value = definition()
    value['widgets'].append({'id': 'filter', 'type': 'record-filter', 'title': '业务筛选', 'filterFields': ['title'],
        'targetWidgetIds': ['list'], 'filterSettings': {'queryMode': 'change', 'resetMode': 'clear',
        'showKeyword': False, 'expandAdvanced': True, 'requiredFields': ['title'], 'resetLabel': '清空'}})
    value['widgets'][-2]['listSettings'] = {'columns': ['qty', 'title'], 'pageSize': 5,
        'defaultSort': {'field': 'qty', 'order': 'desc'}, 'rowClick': 'detail', 'selection': 'multiple',
        'toolbarActions': ['refresh'], 'rowActions': ['detail'], 'emptyText': '未找到计划'}
    page = await create_publish(client, user, value)
    current = (await client.get(f'/pages/{page["code"]}')).json()['definition']
    assert current['widgets'][-2]['listSettings']['columns'] == ['qty', 'title']
    assert current['widgets'][-1]['filterSettings']['resetMode'] == 'clear'
    for patch in ({'columns': ['missing']}, {'columns': ['title', 'title']},
                  {'columns': ['secret']}, {'columns': ['title'], 'defaultSort': {'field': 'qty'}}):
        broken = copy.deepcopy(current)
        broken['widgets'][-2]['listSettings'].update(patch)
        response = await client.post(f'/pages/{page["code"]}/publish', json={'definition': broken, 'expectedRevision': page['revision']})
        assert response.status_code == 422, response.text
    for patch in ({'requiredFields': ['qty']}, {'requiredFields': [], 'showKeyword': False}):
        broken = copy.deepcopy(current)
        broken['widgets'][-1]['filterSettings'].update(patch)
        broken['widgets'][-1]['filterFields'] = []
        response = await client.post(f'/pages/{page["code"]}/publish', json={'definition': broken, 'expectedRevision': page['revision']})
        assert response.status_code == 422, response.text
    # Component filters may use published fields outside the source view presets.
    broken = copy.deepcopy(current)
    broken['widgets'][-1]['filterFields'] = ['qty']
    broken['widgets'][-1]['filterSettings']['requiredFields'] = ['qty']
    response = await client.post(f'/pages/{page["code"]}/preview', json={'definition': broken})
    assert response.status_code == 200, response.text
    broken['widgets'][-1]['filterFields'] = ['missing']
    broken['widgets'][-1]['filterSettings']['requiredFields'] = []
    response = await client.post(f'/pages/{page["code"]}/preview', json={'definition': broken})
    assert response.status_code == 422

@pytest.mark.asyncio
async def test_business_component_settings_reject_invalid_bounds_and_actions(pages_environment):
    _, _, user, client = pages_environment
    user['is_admin'] = True
    for patch in ({'pageSize': 0}, {'pageSize': 201}, {'rowActions': ['execute']}, {'selection': 'unknown'}):
        value = definition(); value['widgets'][-1]['listSettings'] = patch
        assert (await client.post('/pages', json=value)).status_code == 422

@pytest.mark.asyncio
async def test_metric_card_title_and_content_appearance_survives_publication(pages_environment):
    _, _, user, client = pages_environment
    value = definition()
    appearance = {'showTitle': False, 'showMetricLabel': False, 'showMetricInfo': False,
                  'titleFontSize': 18, 'valueFontSize': 42, 'contentPadding': 24,
                  'titleAlign': 'center', 'titleFontFamily': 'serif', 'titleColor': '#123456',
                  'titleWeight': 'normal', 'titleItalic': True, 'titleGap': 8,
                  'subtitle': '仅统计已授权的产线数据。', 'showSubtitle': False,
                  'subtitleFontSize': 14, 'subtitleColor': '#536775', 'subtitleAlign': 'right',
                  'contentAlign': 'center', 'metricColumns': 2, 'widthColumns': 7, 'cardHeight': 420, 'cardOpacity': .65, 'cardBlur': 8,
                  'groupBackground': True, 'legendPosition': 'bottom', 'showAxisLabels': False,
                  'showGrid': False, 'horizontal': True, 'barWidth': 30, 'lineWidth': 4,
                  'symbolSize': 8, 'pieInnerRadius': 30, 'pieOuterRadius': 80,
                  'tableDensity': 'compact', 'tablePageSize': 20, 'showTableHeader': False,
                  'tableStriped': True, 'tableBordered': True, 'tableAlign': 'right',
                  'infoText': '仅统计已授权的产线数据。', 'infoTextMode': 'custom', 'legendFontSize': 14, 'legendItemGap': 20,
                  'legendSelectable': False, 'legendOrient': 'vertical', 'labelFontSize': 13,
                  'labelPosition': 'inside', 'gridLineType': 'dotted', 'axisLabelFontSize': 12,
                  'axisLabelRotate': 45}
    value['widgets'][0]['appearance'] = appearance
    published = await create_publish(client, user, value)
    for key, expected in appearance.items():
        assert published['definition']['widgets'][0]['appearance'][key] == expected
    editor = (await client.get(f'/pages/{published["code"]}/editor')).json()
    for key, expected in appearance.items():
        assert editor['definition']['widgets'][0]['appearance'][key] == expected


@pytest.mark.asyncio
async def test_independent_blank_page_publishes_without_a_form_and_keeps_role_checks(pages_environment):
    _, _, user, client = pages_environment
    page = await create_publish(client, user, {'title': '空白页面', 'widgets': []})
    assert page['hostForm'] is None
    assert page['definition']['sourceFormId'] is None
    assert page['definition']['widgets'] == []
    user['is_admin'] = False
    assert (await client.get(f'/pages/{page["code"]}')).status_code == 200
    data = (await client.post(f'/pages/{page["code"]}/data', json={})).json()['analyticsData']
    assert data['widgets'] == {} and data['errors'] == []
    assert (await client.post(f'/pages/{page["code"]}/data', json={'filters': {'title': 'A'}})).status_code == 422
    user['is_admin'] = True
    invalid = {**page['definition'], 'roleIds': [999]}
    assert (await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': invalid, 'expectedRevision': page['revision']})).status_code == 422
    user['tenant_id'] = 2
    assert (await client.get(f'/pages/{page["code"]}/editor')).status_code == 404


async def second_source(db, user, client):
    from app.models.relational import Form, FormField
    db.add(Form(id=20, tenant_id=1, code='independent-second', name='第二来源', status='published'))
    await db.flush()
    db.add_all([FormField(tenant_id=1, form_id=20, field_name='amount', label='金额', field_type='integer'),
                FormPermission(tenant_id=1, form_id=20, role_id=1, action='*', effect='allow')])
    await db.commit()
    response = await client.post('/forms/20/records', json={'data': {'amount': 17}})
    assert response.status_code == 200, response.text
    return response.json()['data']


@pytest.mark.asyncio
async def test_component_sources_query_and_write_independently(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'First')
    await second_source(db, user, client)
    value = {'title': '独立来源', 'widgets': [
        {'id': 'first', 'type': 'metric', 'title': '第一计数', 'dataBinding': {'formId': 1}},
        {'id': 'second', 'type': 'metric', 'title': '第二汇总', 'aggregate': 'sum', 'measure': 'amount', 'dataBinding': {'formId': 20}},
        {'id': 'list1', 'type': 'record-list', 'title': '第一列表', 'dataBinding': {'formId': 1}, 'listSettings': {'columns': ['title']}},
        {'id': 'list2', 'type': 'record-list', 'title': '第二列表', 'dataBinding': {'formId': 20}, 'listSettings': {'columns': ['amount']}}]}
    page = await create_publish(client, user, value)
    path = f'/pages/{page["code"]}/data'
    user['is_admin'] = False
    data = (await client.post(path, json={})).json()['analyticsData']
    assert data['metricValues'] == {'first': 1, 'second': 17}
    assert data['errors'] == []
    await client.post('/forms/20/records', json={'data': {'amount': 8}})
    data = (await client.post(path, json={})).json()['analyticsData']
    assert data['metricValues'] == {'first': 1, 'second': 25}
    assert len((await client.get('/forms/1/records')).json()['data']) == 1
    assert len((await client.get('/forms/20/records')).json()['data']) == 2


@pytest.mark.asyncio
async def test_standalone_filters_on_different_sources_apply_and_reset_independently(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'First')
    await seed(db, 'Second')
    await second_source(db, user, client)
    response = await client.post('/forms/20/records', json={'data': {'amount': 8}})
    assert response.status_code == 200, response.text
    value = {'title': '跨来源筛选隔离', 'widgets': [
        {'id': 'count', 'type': 'metric', 'title': '记录数', 'dataBinding': {'formId': 1}},
        {'id': 'sum', 'type': 'metric', 'title': '金额', 'dataBinding': {'formId': 20}, 'aggregate': 'sum', 'measure': 'amount'},
        {'id': 'title-filter', 'type': 'record-filter', 'title': '名称筛选', 'standaloneFilter': True,
         'dataBinding': {'formId': 1}, 'filterFields': ['title'], 'targetWidgetIds': ['count']},
        {'id': 'amount-filter', 'type': 'record-filter', 'title': '金额筛选', 'standaloneFilter': True,
         'dataBinding': {'formId': 20}, 'filterFields': ['amount'], 'targetWidgetIds': ['sum']},
    ]}
    page = await create_publish(client, user, value)
    user['is_admin'] = False
    path = f'/pages/{page["code"]}/data'
    title_query = {'filters': [{'field': 'title', 'op': 'equals', 'value': 'First'}]}
    amount_query = {'filters': [{'field': 'amount', 'op': 'equals', 'value': 8}]}
    cases = [
        ({}, {'count': 2, 'sum': 25}),
        ({'title-filter': title_query}, {'count': 1, 'sum': 25}),
        ({'title-filter': title_query, 'amount-filter': amount_query}, {'count': 1, 'sum': 8}),
        ({'title-filter': {'filters': []}, 'amount-filter': amount_query}, {'count': 2, 'sum': 8}),
        ({'title-filter': {'filters': []}, 'amount-filter': {'filters': []}}, {'count': 2, 'sum': 25}),
    ]
    for queries, expected in cases:
        response = await client.post(path, json={'filter_queries': queries})
        assert response.status_code == 200, response.text
        analytics = response.json()['analyticsData']
        assert analytics['errors'] == []
        assert analytics['metricValues'] == expected


@pytest.mark.asyncio
async def test_shared_list_removal_and_empty_publication_preserve_records(pages_environment):
    db, _, user, client = pages_environment
    record = await seed(db, 'Keep')
    value = {'title': '共享列表', 'widgets': [
        {'id': id, 'type': 'record-list', 'title': id, 'dataBinding': {'formId': 1}}
        for id in ('one', 'two')]}
    page = await create_publish(client, user, value)
    for remaining in (page['definition']['widgets'][1:], []):
        response = await client.post(f'/pages/{page["code"]}/publish', json={
            'definition': {**page['definition'], 'widgets': remaining}, 'expectedRevision': page['revision']})
        assert response.status_code == 200, response.text
        page = response.json()
        rows = (await client.get('/forms/1/records')).json()['data']
        assert len(rows) == 1 and rows[0]['data']['title'] == 'Keep'
    assert page['publishedVersion'] == 3


@pytest.mark.asyncio
async def test_unbound_component_can_save_draft_but_cannot_publish(pages_environment):
    _, _, user, client = pages_environment
    user['is_admin'] = True
    response = await client.post('/pages', json={'title': '待配置', 'widgets': [
        {'id': 'one', 'type': 'record-list', 'title': '待绑定'}]})
    assert response.status_code == 200, response.text
    page = response.json()
    assert (await client.put(f'/pages/{page["code"]}/draft', json={
        'definition': page['definition'], 'expectedRevision': page['revision']})).status_code == 200
    editor = (await client.get(f'/pages/{page["code"]}/editor')).json()
    assert (await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': editor['definition'], 'expectedRevision': editor['revision']})).status_code == 422


@pytest.mark.asyncio
async def test_binding_validation_checks_each_source_and_rejects_cross_source_links(pages_environment):
    from app.models.relational import Form
    db, _, user, client = pages_environment
    await second_source(db, user, client)
    db.add(Form(id=21, tenant_id=2, code='foreign', name='其他租户', status='published'))
    await db.commit()
    user['is_admin'] = True
    value = {'title': '来源检查', 'widgets': [
        {'id': 'one', 'type': 'record-list', 'title': '来源', 'dataBinding': {'formId': 21}}]}
    assert (await client.post('/pages', json=value)).status_code == 422
    value['widgets'][0]['dataBinding']['formId'] = 20
    value['widgets'][0]['listSettings'] = {'columns': ['title']}
    page = (await client.post('/pages', json=value)).json()
    assert (await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': page['definition'], 'expectedRevision': page['revision']})).status_code == 422
    value['widgets'][0].pop('listSettings')
    value['widgets'].append({'id': 'filter', 'type': 'record-filter', 'title': '错误关联', 'standaloneFilter': True,
        'dataBinding': {'formId': 1}, 'filterFields': ['title'], 'targetWidgetIds': ['one']})
    assert (await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': value, 'expectedRevision': page['revision']})).status_code == 422


@pytest.mark.asyncio
async def test_global_filters_only_apply_to_inherited_source(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'A'); await seed(db, 'B')
    await second_source(db, user, client)
    value = {'title': '默认筛选隔离', 'sourceFormId': 1, 'filterFields': ['title'], 'widgets': [
        {'id': 'one', 'type': 'metric', 'title': '默认计数'},
        {'id': 'two', 'type': 'metric', 'title': '其他来源', 'dataBinding': {'formId': 20}}]}
    page = await create_publish(client, user, value)
    data = (await client.post(f'/pages/{page["code"]}/data', json={'filters': {'title': 'missing'}})).json()['analyticsData']
    assert data['metricValues'] == {'one': 0, 'two': 1}
    assert set(data['filterOptions']['title']) == {'A', 'B'}
    response = await client.post(f'/pages/{page["code"]}/preview', json={
        'definition': page['definition'], 'filters': {'title': 'missing'}, 'calculation_widget_id': 'two'})
    assert response.status_code == 200, response.text
    trial = response.json()['analyticsData']
    assert trial['metricValues'] == {'two': 1}
    assert trial['filterOptions'] == {}


@pytest.mark.asyncio
async def test_denied_statistics_source_never_leaks_or_hides_other_source(pages_environment, caplog):
    db, _, user, client = pages_environment
    install_request_diagnostics(client._transport.app)
    await seed(db, 'Visible')
    await second_source(db, user, client)
    page = await create_publish(client, user, {'title': '权限隔离', 'widgets': [
        {'id': 'one', 'type': 'metric', 'title': '可见', 'dataBinding': {'formId': 1}},
        {'id': 'two', 'type': 'metric', 'title': '无权', 'dataBinding': {'formId': 20}}]})
    db.add(FormPermission(tenant_id=1, form_id=20, role_id=1, action='view', effect='deny'))
    await db.commit()
    user['is_admin'] = False
    response = await client.post(
        f'/pages/{page["code"]}/data', json={}, headers={'X-Request-ID': 'partial-page-test'},
    )
    assert response.status_code == 200
    assert response.headers['X-Error-Code'] == 'COMPONENT_DATA_PARTIAL_FAILURE'
    assert response.headers['X-Request-ID'] == 'partial-page-test'
    assert 'error_code=COMPONENT_DATA_PARTIAL_FAILURE request_id=partial-page-test' in caplog.text
    assert 'affected_components=1' in caplog.text
    data = response.json()['analyticsData']
    assert data['metricValues']['one'] == 1
    assert data['metricValues']['two'] is None
    assert data['widgetErrors']['one'] == []
    assert data['widgetErrors']['two']


@pytest.mark.asyncio
async def test_raw_legacy_page_snapshot_remains_readable_without_rewriting(pages_environment):
    from app.models.relational import ComponentPage
    db, _, user, client = pages_environment
    await seed(db, 'Historical')
    legacy = definition()  # Stored before schemaVersion and dataBinding existed.
    page = ComponentPage(tenant_id=1, code='legacy-snapshot', draft=copy.deepcopy(legacy),
                         revision=7, published_version=1)
    db.add(page); await db.flush()
    db.add(ComponentPageVersion(tenant_id=1, page_id=page.id, version=1, definition=copy.deepcopy(legacy)))
    await db.commit()
    response = await client.get('/pages/legacy-snapshot')
    assert response.status_code == 200
    assert response.json()['definition'] == legacy
    data = (await client.post('/pages/legacy-snapshot/data', json={})).json()['analyticsData']
    assert data['metricValues']['total'] == 1
    assert data['metricValues']['quantity'] == 2
    await db.refresh(page)
    assert page.revision == 7 and page.draft == legacy


@pytest.mark.asyncio
async def test_denied_list_source_does_not_block_other_source_statistics(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'Visible')
    await second_source(db, user, client)
    page = await create_publish(client, user, {'title': '列表权限隔离', 'widgets': [
        {'id': 'one', 'type': 'metric', 'title': '可见统计', 'dataBinding': {'formId': 1}},
        {'id': 'two', 'type': 'record-list', 'title': '无权列表', 'dataBinding': {'formId': 20}}]})
    db.add(FormPermission(tenant_id=1, form_id=20, role_id=1, action='view', effect='deny'))
    await db.commit()
    user['is_admin'] = False
    response = await client.post(f'/pages/{page["code"]}/data', json={})
    assert response.status_code == 200, response.text
    data = response.json()['analyticsData']
    assert data['metricValues']['one'] == 1
    assert data['widgetErrors']['one'] == []
    assert data['widgetErrors']['two']
    assert (await client.get('/forms/20/records')).status_code == 403


@pytest.mark.asyncio
async def test_existing_business_and_board_entries_can_initialize_blank_canvas(pages_environment):
    from app.models.relational import Form
    db, form, user, client = pages_environment
    record = await seed(db, 'Keep existing data')
    user['is_admin'] = True
    form.config = {'componentPageEnabled': True, 'assemblyKind': 'interaction'}
    board = Form(id=31, tenant_id=1, code='blank-board-entry', name='空白看板', status='draft',
                 config={'componentPageEnabled': True, 'assemblyKind': 'analysis'})
    db.add(board); await db.commit()
    for form_id, slug in ((1, form.code), (31, board.code)):
        response = await client.post(f'/pages/forms/{form_id}/binding', json={'blank': True})
        assert response.status_code == 200, response.text
        page = response.json()
        assert page['definition']['widgets'] == []
        assert page['hostForm']['id'] == form_id
        assert page['definition']['sourceFormId'] is None
        assert (await client.get(f'/pages/forms/{slug}/binding')).json()['code'] == page['code']
        # Reopening never replaces an already bound page or changes form lifecycle.
        assert (await client.post(f'/pages/forms/{form_id}/binding', json={'blank': True})).json()['code'] == page['code']
    rows = (await client.get('/forms/1/records')).json()['data']
    assert len(rows) == 1 and rows[0]['data']['title'] == 'Keep existing data'
    await db.refresh(form); await db.refresh(board)
    assert form.status == 'published' and board.status == 'draft'


@pytest.mark.asyncio
async def test_component_filters_drive_only_linked_statistics_and_use_record_predicates(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'Alpha'); await seed(db, 'Beta')
    value = definition()
    value.update(sourceFormId=None, filterFields=[])
    binding = {'formId': 1}
    for widget in value['widgets']:
        widget['dataBinding'] = binding
    value['widgets'].append({'id': 'filter', 'type': 'record-filter', 'title': '筛选',
                             'standaloneFilter': True, 'dataBinding': binding,
                             'targetWidgetIds': ['total', 'chart', 'list'], 'filterFields': ['title']})
    page = await create_publish(client, user, value)
    assert page['publishedDefinition']['sourceFormId'] is None
    assert page['publishedDefinition']['widgets'][-1]['standaloneFilter'] is True
    assert 'standaloneFilter' not in page['publishedDefinition']['widgets'][0]
    user['is_admin'] = False
    path = f'/pages/{page["code"]}/data'
    response = await client.post(path, json={'filter_queries': {'filter': {
        'search': 'Alpha', 'filters': [{'field': 'title', 'op': 'contains', 'value': 'Al'}]}}})
    assert response.status_code == 200, response.text
    data = response.json()['analyticsData']
    assert data['widgets']['total']['metricValues']['total'] == 1
    assert data['metricValues']['total'] == 1
    assert data['widgets']['chart']['total'] == 1
    assert data['metricValues']['quantity'] == 4  # deliberately unlinked
    reset = (await client.post(path, json={'filter_queries': {'filter': {'filters': []}}})).json()['analyticsData']
    assert reset['metricValues']['total'] == 2
    assert (await client.post(path, json={'filter_queries': {'filter': {'filters': [{'field': 'secret', 'op': 'equals', 'value': 'x'}]}}})).status_code == 422
    assert (await client.post(path, json={'filter_queries': {'filter': {'filters': [{'field': 'title', 'op': 'sql', 'value': 'x'}]}}})).status_code == 422


@pytest.mark.asyncio
async def test_independent_chart_conditions_intersect_and_clear_without_overwriting(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'A'); await seed(db, 'B')
    value = definition()
    value['widgets'][2]['targetWidgetIds'] = ['total']
    value['widgets'].append({'id': 'other', 'type': 'chart', 'title': '第二图表', 'dimension': 'title', 'targetWidgetIds': ['total']})
    page = await create_publish(client, user, value)
    path = f'/pages/{page["code"]}/data'
    data = (await client.post(path, json={'chart_values': {'chart': 'A', 'other': 'B'}})).json()['analyticsData']
    assert data['metricValues']['total'] == 0
    data = (await client.post(path, json={'chart_values': {'other': 'B'}})).json()['analyticsData']
    assert data['metricValues']['total'] == 1
    assert data['widgets']['chart']['total'] == 2
    assert (await client.post(path, json={})).json()['analyticsData']['metricValues']['total'] == 2


@pytest.mark.asyncio
async def test_component_roles_are_enforced_on_config_and_data_and_validate_tenant(pages_environment):
    from app.models.relational import Role
    db, _, user, client = pages_environment
    db.add(Role(id=2, tenant_id=1, name='restricted', label='Restricted'))
    await db.commit()
    await seed(db, 'A')
    value = definition()
    value['widgets'][0]['roleIds'] = [2]
    value['widgets'].append({'id': 'private-filter', 'type': 'record-filter', 'title': '私有条件', 'roleIds': [2], 'targetWidgetIds': ['total']})
    page = await create_publish(client, user, value)
    user['is_admin'] = False
    published = (await client.get(f'/pages/{page["code"]}')).json()['definition']
    assert 'total' not in {w['id'] for w in published['widgets']}
    assert 'private-filter' not in {w['id'] for w in published['widgets']}
    data = (await client.post(f'/pages/{page["code"]}/data', json={})).json()['analyticsData']
    assert 'total' not in data['widgets'] and 'total' not in data['metricValues']
    assert (await client.post(f'/pages/{page["code"]}/data', json={'filter_queries': {'private-filter': {}}})).status_code == 422
    user['is_admin'] = True
    assert 'total' in {w['id'] for w in (await client.get(f'/pages/{page["code"]}')).json()['definition']['widgets']}
    invalid = copy.deepcopy(page['definition']); invalid['widgets'][0]['roleIds'] = [999]
    assert (await client.post(f'/pages/{page["code"]}/publish', json={'definition': invalid, 'expectedRevision': page['revision']})).status_code == 422


@pytest.mark.asyncio
async def test_required_filters_and_hidden_predicates_never_expose_aggregates(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'A')
    value = definition()
    value['widgets'].append({'id': 'filter', 'type': 'record-filter', 'title': '必填', 'filterFields': ['secret'],
                             'filterSettings': {'requiredFields': ['secret']}, 'targetWidgetIds': ['total']})
    page = await create_publish(client, user, value)
    path = f'/pages/{page["code"]}/data'
    assert (await client.post(path, json={})).json()['analyticsData']['metricValues']['total'] == 0
    # ready=True is not sufficient without the required field.
    assert (await client.post(path, json={'filter_queries': {'filter': {'ready': True}}})).json()['analyticsData']['metricValues']['total'] == 0
    user['is_admin'] = False
    db.add(FormPermission(tenant_id=1, form_id=1, role_id=1, field_name='secret', action='view', effect='deny'))
    await db.commit()
    data = (await client.post(path, json={'filter_queries': {'filter': {'filters': [{'field':'secret','op':'equals','value':'secret'}]}}})).json()['analyticsData']
    assert data['widgetErrors']['total']
    assert data['metricValues']['total'] is None
    assert data['metricValues']['quantity'] == 2


def test_toolbar_group_audiences_merge_without_mutating_saved_definition():
    widget = {'id': 'list', 'listSettings': {'toolbarGroups': [
        {'id': 'all', 'name': '通用', 'roleIds': [], 'actions': ['refresh']},
        {'id': 'a', 'name': '录入', 'roleIds': [1], 'actions': ['create', 'refresh']},
        {'id': 'b', 'name': '导出、复制与删除', 'roleIds': [2], 'actions': ['export', 'copy', 'delete', 'disable']}]}}
    ListSettings.model_validate(widget['listSettings'])
    original = copy.deepcopy(widget)
    assert component_pages.resolve_toolbar_groups(widget, {1})['listSettings']['toolbarActions'] == ['refresh', 'create']
    assert component_pages.resolve_toolbar_groups(widget, {3})['listSettings']['toolbarActions'] == ['refresh']
    assert component_pages.resolve_toolbar_groups(widget, {1, 2})['listSettings']['toolbarActions'] == ['refresh', 'create', 'export', 'copy', 'delete']
    assert widget == original
    assert component_pages.resolve_toolbar_groups({'listSettings': {'toolbarGroups': []}}, set())['listSettings']['toolbarActions'] == []
    assert component_pages.resolve_toolbar_groups({'listSettings': {'toolbarActions': ['refresh']}}, set()) == {'listSettings': {'toolbarActions': ['refresh']}}


def test_section_merge_preserves_other_tab_and_original():
    original = {'id': 'list', 'type': 'record-list', 'title': 'Original', 'dataBinding': {'formId': 1},
                'listSettings': {'columns': ['title'], 'toolbarActions': ['refresh']}}
    edited = copy.deepcopy(original)
    edited.update(title='Changed', dataBinding={'formId': 2})
    edited['listSettings'].update(columns=['qty'], toolbarActions=['import'])
    basic = component_pages.merge_widget_section(original, edited, 'basic')
    assert basic['title'] == 'Changed'
    assert basic['dataBinding'] == {'formId': 1}
    assert basic['listSettings'] == {'columns': ['title'], 'toolbarActions': ['import']}
    data = component_pages.merge_widget_section(original, edited, 'data')
    assert data['title'] == 'Original'
    assert data['dataBinding'] == {'formId': 2}
    assert data['listSettings'] == {'columns': ['qty'], 'toolbarActions': ['refresh']}
    assert original['title'] == 'Original'


def test_statistical_data_release_applies_formula_and_result_format_together():
    live = {'id': 'metric', 'type': 'metric', 'title': '旧标题', 'expression': 'sum(qty)',
            'format': 'number', 'unit': '件', 'threshold': '红色 > 200'}
    draft = {**live, 'title': '新标题', 'expression': 'sum(qty) / count()',
             'format': 'percent', 'unit': '', 'threshold': '红色 < 10'}
    data = component_pages.merge_widget_section(live, draft, 'data')
    assert {key: data[key] for key in live} == {**draft, 'title': '旧标题'}
    basic = component_pages.merge_widget_section(live, draft, 'basic')
    assert {key: basic[key] for key in live} == {**live, 'title': '新标题'}
    assert component_pages.widget_section({**live, 'type': 'record-list'}, 'basic')['format'] == 'number'


@pytest.mark.asyncio
async def test_percent_presentation_round_trips_through_draft_publication_and_history(pages_environment):
    _, _, user, client = pages_environment
    value = definition()
    value['widgets'][0]['format'] = 'percent'
    page = await create_publish(client, user, value)
    url = f'/pages/{page["code"]}'
    section = f'{url}/widgets/total/data'
    settings = {'decimalPlaces': 0, 'percentDisplay': 'progress', 'percentTarget': 95.5}
    edited = copy.deepcopy(page['definition'])
    edited['widgets'][0].update(settings, title='未发布标题')

    response = await client.put(f'{url}/draft', json={'definition': edited, 'expectedRevision': page['revision']})
    assert response.status_code == 200, response.text
    draft = (await client.get(f'{url}/editor')).json()
    assert settings.items() <= draft['definition']['widgets'][0].items()
    assert settings.keys().isdisjoint(draft['publishedDefinition']['widgets'][0])

    response = await client.post(f'{section}/publish', json={
        'definition': draft['definition'], 'expectedRevision': draft['revision'],
    })
    assert response.status_code == 200, response.text
    released = response.json()
    widget = (await client.get(url)).json()['definition']['widgets'][0]
    assert settings.items() <= widget.items()
    assert widget['title'] == value['widgets'][0]['title']

    current, previous = (await client.get(f'{section}/versions')).json()['items']
    assert settings.items() <= current['snapshot'].items()
    assert {'decimalPlaces': None, 'percentDisplay': 'number', 'percentTarget': None}.items() <= previous['snapshot'].items()
    restored = copy.deepcopy(released['definition'])
    restored['widgets'][0] = component_pages.merge_widget_section(restored['widgets'][0], previous['snapshot'], 'data')
    response = await client.post(f'{section}/publish', json={
        'definition': restored, 'expectedRevision': released['revision'],
    })
    assert response.status_code == 200, response.text
    assert settings.keys().isdisjoint(response.json()['publishedDefinition']['widgets'][0])


@pytest.mark.parametrize(('field', 'value'), [('decimalPlaces', 5), ('decimalPlaces', 1.5), ('percentDisplay', 'gauge'),
                                             ('percentTarget', 0), ('percentTarget', 10000.01)])
def test_percent_presentation_validates_supported_values(field, value):
    with pytest.raises(ValidationError):
        component_pages.PageWidget.model_validate({**definition()['widgets'][0], field: value})


@pytest.mark.asyncio
async def test_component_section_publish_isolated_and_revision_checked(pages_environment):
    db, form, user, client = pages_environment
    page = await create_publish(client, user)
    code = page['code']
    edited = copy.deepcopy(page['definition'])
    edited['widgets'][0]['title'] = '独立基本版本'
    edited['widgets'][0]['heightPercent'] = 50
    edited['widgets'][1]['title'] = '未发布其他组件'
    edited['widgets'][0]['aggregate'] = 'sum'
    edited['widgets'][0]['measure'] = 'qty'
    url = f'/pages/{code}/widgets/total/basic'
    response = await client.post(url + '/publish', json={'definition': edited, 'expectedRevision': page['revision']})
    assert response.status_code == 200, response.text
    published_page = response.json()
    widgets = published_page['publishedDefinition']['widgets']
    assert widgets[0]['title'] == '独立基本版本'
    assert widgets[0]['heightPercent'] == 50
    assert widgets[0]['aggregate'] == 'count'
    assert widgets[1]['title'] == page['definition']['widgets'][1]['title']
    history = (await client.get(url + '/versions')).json()['items']
    assert len(history) == 2
    assert history[0]['snapshot']['heightPercent'] == 50
    assert history[1]['snapshot']['heightPercent'] is None
    data_history = (await client.get(f'/pages/{code}/widgets/total/data/versions')).json()['items']
    assert len(data_history) == 1
    stale = await client.post(url + '/publish', json={'definition': edited, 'expectedRevision': page['revision']})
    assert stale.status_code == 409


@pytest.mark.asyncio
async def test_unchanged_section_does_not_publish_or_save_other_changes(pages_environment):
    db, _, user, client = pages_environment
    page = await create_publish(client, user)
    code = page['code']
    snapshot = await db.scalar(select(ComponentPageVersion).where(ComponentPageVersion.version == page['publishedVersion']))
    older = copy.deepcopy(snapshot.definition)
    # Older snapshots may predate schema defaults now present in editor payloads.
    older['widgets'][0] = definition()['widgets'][0]
    snapshot.definition = older
    await db.commit()

    edited = copy.deepcopy(page['definition'])
    edited['widgets'][1]['title'] = '其他组件的未保存修改'
    for section in ('basic', 'data'):
        response = await client.post(f'/pages/{code}/widgets/total/{section}/publish', json={
            'definition': edited, 'expectedRevision': page['revision'],
        })
        assert response.status_code == 422, response.text
        assert response.json()['detail'] == '当前组件页签与已发布版本一致，无需重复发布'

    editor = (await client.get(f'/pages/{code}/editor')).json()
    assert editor['revision'] == page['revision']
    assert editor['publishedVersion'] == page['publishedVersion']
    assert editor['definition'] == page['definition']
    assert editor['publishedDefinition'] == older
    assert len((await client.get(f'/pages/{code}/versions')).json()['items']) == 1


@pytest.mark.asyncio
async def test_common_permission_templates_round_trip_and_validate_roles(pages_environment):
    db, form, user, client = pages_environment
    user['is_admin'] = True
    body = {'name': '通用权限', 'groups': [{'id': 'base', 'name': '默认组', 'roleIds': [], 'actions': ['refresh', 'disable', 'delete']}]}
    response = await client.post('/pages/permission-templates', json=body)
    assert response.status_code == 200, response.text
    template_id = response.json()['id']
    templates = (await client.get('/pages/permission-templates')).json()['data']
    assert next(item for item in templates if item['id'] == template_id)['groups'] == [component_pages.ToolbarGroup.model_validate(group).model_dump() for group in body['groups']]
    invalid = copy.deepcopy(body)
    invalid['groups'][0]['roleIds'] = [99999999]
    assert (await client.post('/pages/permission-templates', json=invalid)).status_code == 422
    assert (await client.delete(f'/pages/permission-templates/{template_id}')).status_code == 200
    assert all(item['id'] != template_id for item in (await client.get('/pages/permission-templates')).json()['data'])
    user['is_admin'] = False
    assert (await client.post('/pages/permission-templates', json=body)).status_code == 403


def test_toolbar_audiences_match_any_subject_without_empty_roles_granting_access():
    widget = {'listSettings': {'toolbarGroups': [
        {'id': 'u', 'roleIds': [], 'userIds': [12], 'actions': ['create']},
        {'id': 'g', 'roleIds': [], 'orgUnitIds': [8], 'actions': ['export']},
        {'id': 'mixed', 'roleIds': [4], 'userIds': [15], 'actions': ['refresh']}]}}
    resolve = component_pages.resolve_toolbar_groups
    assert resolve(widget, set(), 99, set())['listSettings']['toolbarActions'] == []
    assert resolve(widget, set(), 12, {8})['listSettings']['toolbarActions'] == ['create', 'export']
    assert resolve(widget, {4}, 99, set())['listSettings']['toolbarActions'] == ['refresh']
    assert resolve(widget, set(), 15, set())['listSettings']['toolbarActions'] == ['refresh']


@pytest.mark.asyncio
async def test_toolbar_audiences_directory_and_cross_tenant_validation(pages_environment):
    db, form, user, client = pages_environment
    user['is_admin'] = True
    response = await client.get('/pages/permission-audiences')
    assert response.status_code == 200, response.text
    assert set(response.json()) == {'users', 'orgUnits'}
    for key in ['userIds', 'orgUnitIds']:
        body = {'name': '非法对象', 'groups': [{'id': 'x', 'name': 'x', key: [999999], 'actions': ['refresh']}]}
        assert (await client.post('/pages/permission-templates', json=body)).status_code == 422
    user['is_admin'] = False
    assert (await client.get('/pages/permission-audiences')).status_code == 403


@pytest.mark.asyncio
async def test_page_version_history_returns_whole_published_pages_only(pages_environment):
    db, form, user, client = pages_environment
    page = await create_publish(client, user)
    code = page['code']
    first = copy.deepcopy(page['definition'])
    second = {**first, 'title': '第二版整页', 'style': {'componentGap': 24},
              'widgets': [first['widgets'][0]]}
    response = await client.post(f'/pages/{code}/publish', json={
        'definition': second, 'expectedRevision': page['revision']})
    assert response.status_code == 200, response.text
    page = response.json()
    saved = await client.put(f'/pages/{code}/draft', json={
        'definition': {**page['definition'], 'title': '尚未发布的修改'},
        'expectedRevision': page['revision']})
    assert saved.status_code == 200
    before = (await client.get(f'/pages/{code}/editor')).json()
    response = await client.get(f'/pages/{code}/versions')
    assert response.status_code == 200, response.text
    items = response.json()['items']
    assert [item['version'] for item in items] == [2, 1]
    assert 'definition' not in items[0]
    assert items[0]['title'] == page['definition']['title']
    assert items[0]['widgetCount'] == len(page['definition']['widgets'])
    assert (await client.get(f'/pages/{code}/versions/1')).json()['definition'] == first
    assert (await client.get(f'/pages/{code}/versions/2')).json()['definition'] == page['definition']
    assert all(item['publishedAt'] for item in items)
    assert (await client.get(f'/pages/{code}/editor')).json() == before
    user['is_admin'] = False
    assert (await client.get(f'/pages/{code}/versions')).status_code == 403
    user['is_admin'] = True
    user['tenant_id'] = 2
    assert (await client.get(f'/pages/{code}/versions')).status_code == 404


def test_filter_scope_keeps_available_fields_outside_list_presets():
    from app.api.forms import _scoped_form_payload
    payload = {'fields': [{'field_name': 'title', 'visible_in_list': True}, {'field_name': 'purpose'}, {'field_name': 'old', 'archived': True}], 'config': {'viewConfig': {'filters': [], 'table': {'columns': []}}, 'privateDesignerSettings': True}}
    scoped = _scoped_form_payload(payload, 'filters')
    assert [f['field_name'] for f in scoped['fields']] == ['title', 'purpose']
    assert 'privateDesignerSettings' not in scoped['config']
    assert len(_scoped_form_payload(payload, 'list')['fields']) == 1


@pytest.mark.asyncio
async def test_multi_choice_filter_uses_selected_values_for_both_storage_adapters(pages_environment):
    import json
    from app.services import records
    db, _, user, client = pages_environment
    await seed(db, 'A')
    await seed(db, 'B')
    await seed(db, 'C')
    page = await create_publish(client, user)
    result = await records.list_records(1, db, user, filters_json=json.dumps([{'field':'title','op':'in','value':['A','C']}]))
    assert result['total'] == 2
    result = await records.list_records(1, db, user, filters_json=json.dumps([{'field':'title','op':'in','value':['missing']}]))
    assert result['total'] == 0


def test_multi_choice_matches_array_members_and_scalar_values():
    from types import SimpleNamespace
    from app.services.form_engine.query import _record_matches_filters
    fields = [SimpleNamespace(field_name='kind', archived=False)]
    predicate = [{'field':'kind','op':'in','value':['A','C']}]
    assert _record_matches_filters(SimpleNamespace(data={'kind':['B','C']}),fields,predicate)
    assert _record_matches_filters(SimpleNamespace(data={'kind':'A'}),fields,predicate)
    assert not _record_matches_filters(SimpleNamespace(data={'kind':['ABC']}),fields,predicate)


@pytest.mark.asyncio
async def test_multi_choice_sql_matches_whole_array_options(pages_environment):
    from sqlalchemy import literal
    from app.services.form_engine.query import _selection_filter_clause
    db, _, _, _ = pages_environment
    assert await db.scalar(select(_selection_filter_clause(literal('["A", "B"]'), ['B'], db.bind.dialect.name)))
    assert not await db.scalar(select(_selection_filter_clause(literal('["ABC"]'), ['A'], db.bind.dialect.name)))


def test_component_access_groups_replace_legacy_and_default_to_closed_when_empty():
    check = component_pages.component_accessible
    assert check({'roleIds': [2]}, {2})
    assert not check({'roleIds': [2]}, {3})
    assert not check({'accessGroups': []}, set())
    assert check({'roleIds': [2], 'accessGroups': [{'userIds': [12]}]}, set(), 12)
    assert not check({'accessGroups': [{'userIds': [12]}]}, {2}, 13)
    assert check({'accessGroups': [{'orgUnitIds': [8]}, {'roleIds': [3]}]}, {3}, 13)
    assert check({'accessGroups': [{}]}, set(), 13)


def test_display_groups_resolve_matching_columns_only_and_do_not_mutate_saved_groups():
    widget = {'listSettings': {'displayGroups': [
        {'roleIds': [2], 'columns': ['qty', 'name']},
        {'userIds': [12], 'columns': ['name', 'status']}]}}
    original = copy.deepcopy(widget)
    result = component_pages.resolve_display_groups(widget, {2}, 12)
    assert result['listSettings']['columns'] == ['qty', 'name', 'status']
    assert component_pages.resolve_display_groups(widget, set(), 13) is None
    assert component_pages.resolve_display_groups({'listSettings': {'displayGroups': []}}, set()) is None
    assert widget == original
    assert component_pages.resolve_display_groups({'listSettings': {'columns': ['qty']}}, set()) == {'listSettings': {'columns': ['qty']}}


@pytest.mark.asyncio
async def test_access_groups_and_display_groups_round_trip_in_published_page(pages_environment):
    db, form, user, client = pages_environment
    value = definition()
    value['widgets'][-1]['accessGroups'] = [{'id': 'access', 'name': '访问', 'roleIds': [], 'actions': []}]
    value['widgets'][-1]['listSettings'] = {'displayGroups': [{'id': 'display', 'name': '列', 'roleIds': [], 'actions': [], 'columns': ['title']}]}
    page = await create_publish(client, user, value)
    user['is_admin'] = False
    response = await client.get('/pages/' + page['code'])
    assert response.status_code == 200, response.text
    widget = next(item for item in response.json()['definition']['widgets'] if item['id'] == 'list')
    assert widget['listSettings']['columns'] == ['title']


@pytest.mark.asyncio
async def test_all_permission_group_roles_are_tenant_validated(pages_environment):
    from fastapi import HTTPException
    db, form, user, client = pages_environment
    user['is_admin'] = True
    for scope in ['access', 'display']:
        value = definition()
        group = {'id': 'invalid', 'name': '非法角色', 'roleIds': [999999], 'actions': [], 'columns': ['title']}
        if scope == 'access':
            value['widgets'][-1]['accessGroups'] = [group]
        else:
            value['widgets'][-1]['listSettings'] = {'displayGroups': [group]}
        with pytest.raises(HTTPException) as exc:
            await component_pages.validate_publish(db, user, component_pages.PageDefinition.model_validate(value))
        assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_permission_templates_are_separated_by_scope(pages_environment):
    db, form, user, client = pages_environment
    user['is_admin'] = True
    body = {'scope': 'display', 'name': '列表列模板', 'groups': [{'id': 'cols', 'name': '列', 'actions': [], 'columns': ['title']}]}
    response = await client.post('/pages/permission-templates', json=body)
    assert response.status_code == 200, response.text
    template_id = response.json()['id']
    assert any(item['id'] == template_id for item in (await client.get('/pages/permission-templates?scope=display')).json()['data'])
    assert all(item['id'] != template_id for item in (await client.get('/pages/permission-templates')).json()['data'])


def test_filter_button_groups_match_subjects_and_preserve_legacy_defaults():
    widget = {'filterSettings': {'toolbarGroups': [
        {'id': 'public', 'actions': ['reset']},
        {'id': 'role', 'roleIds': [4], 'actions': ['query']},
        {'id': 'user', 'userIds': [12], 'actions': ['query']},
        {'id': 'org', 'orgUnitIds': [8], 'actions': ['query']}]}}
    original = copy.deepcopy(widget)
    resolve = component_pages.resolve_filter_groups
    actions = lambda value: {action for group in value['filterSettings']['toolbarGroups'] for action in group['actions']}
    assert actions(resolve(widget, set(), 99, set())) == {'reset'}
    for roles, uid, units in [({4}, 99, set()), (set(), 12, set()), (set(), 99, {8})]:
        assert actions(resolve(widget, roles, uid, units)) == {'query', 'reset'}
    assert widget == original
    assert resolve({'filterSettings': {}}, set()) == {'filterSettings': {}}
    assert actions(resolve({'filterSettings': {'toolbarGroups': []}}, {4}, 12, {8})) == set()


def test_list_filter_buttons_follow_visible_schemes_without_separate_audiences():
    widget = {'type': 'record-list', 'filterSettings': {
        'schemes': [{'id': 'scheme', 'groups': [{'roleIds': [4], 'columns': ['title']}]}],
        'toolbarGroups': [{'roleIds': [9], 'actions': ['query']}, {'userIds': [12], 'actions': ['reset']}],
    }}
    resolve = component_pages.resolve_filter_groups
    role_with_scheme = component_pages.resolve_filter_schemes(resolve(widget, {4}), {4})
    assert role_with_scheme['filterSettings']['schemes'][0]['id'] == 'scheme'
    groups = role_with_scheme['filterSettings']['toolbarGroups']
    assert groups == [{'id': 'default-filter-buttons', 'name': '查询与重置按钮', 'roleIds': [], 'actions': ['query', 'reset']}]
    role_without_scheme = component_pages.resolve_filter_schemes(resolve(widget, {9}, 12), {9}, 12)
    assert role_without_scheme['filterSettings']['schemes'] == []
    assert resolve({'type': 'record-list', 'filterSettings': {'toolbarGroups': []}}, {4})['filterSettings']['toolbarGroups'][0]['actions'] == []


@pytest.mark.asyncio
async def test_filter_button_groups_are_projected_and_template_scope_isolated(pages_environment):
    db, form, user, client = pages_environment
    value = definition()
    value['widgets'].append({'id': 'filter', 'type': 'record-filter', 'title': '筛选',
        'targetWidgetIds': ['list'], 'filterFields': ['title'], 'filterSettings': {'toolbarGroups': [
            {'id': 'public', 'name': '重置组', 'actions': ['reset']},
            {'id': 'role', 'name': '查询组', 'roleIds': [1], 'actions': ['query']}]}})
    page = await create_publish(client, user, value)
    user['is_admin'] = False
    runtime = (await client.get(f'/pages/{page["code"]}')).json()['definition']
    groups = next(w for w in runtime['widgets'] if w['id'] == 'filter')['filterSettings']['toolbarGroups']
    assert {action for group in groups for action in group['actions']} == {'query', 'reset'}
    user['uid'] = 99
    runtime = (await client.get(f'/pages/{page["code"]}')).json()['definition']
    groups = next(w for w in runtime['widgets'] if w['id'] == 'filter')['filterSettings']['toolbarGroups']
    assert [group['id'] for group in groups] == ['public']
    user['is_admin'] = True
    template = {'scope': 'filter', 'name': '筛选按钮模板', 'groups': [{'id': 'q', 'name': '查询', 'actions': ['query']}]}
    assert (await client.post('/pages/permission-templates', json=template)).status_code == 200
    assert len((await client.get('/pages/permission-templates?scope=filter')).json()['data']) == 1
    assert (await client.get('/pages/permission-templates?scope=toolbar')).json()['data'] == []
    assert (await client.post('/pages/permission-templates', json={**template, 'scope': 'toolbar'})).status_code == 422
    for key in ['userIds', 'orgUnitIds']:
        invalid = copy.deepcopy(value)
        invalid['widgets'][-1]['filterSettings']['toolbarGroups'] = [{'id': 'bad', 'name': 'bad', key: [999999], 'actions': ['query']}]
        created = (await client.post('/pages', json=invalid)).json()
        response = await client.post(f'/pages/{created["code"]}/publish', json={
            'definition': invalid, 'expectedRevision': created['revision']})
        assert response.status_code == 422, response.text


def test_filter_data_section_is_atomic_and_can_restore_a_legacy_snapshot():
    live = {'id': 'f', 'type': 'record-filter', 'title': '旧筛选', 'filterFields': ['title'],
            'dataBinding': {'formId': 1}, 'targetWidgetIds': ['metric', 'list'], 'filterSettings': {
        'queryMode': 'submit', 'showKeyword': True, 'requiredFields': ['title'], 'toolbarGroups': None}}
    draft = {**live, 'title': '新筛选', 'standaloneFilter': True, 'filterFields': ['qty'],
             'dataBinding': {'formId': 2}, 'targetWidgetIds': ['new-list'], 'filterSettings': {
        'queryMode': 'change', 'showKeyword': False, 'requiredFields': ['qty'], 'toolbarGroups': []}}
    basic = component_pages.merge_widget_section(live, draft, 'basic')
    assert basic == {**live, 'title': '新筛选', 'heightPercent': None, 'listSettings': {}}
    data = component_pages.merge_widget_section(live, draft, 'data')
    assert data == {**draft, 'title': '旧筛选', 'listSettings': {}}
    snapshot = component_pages.widget_section(live, 'data')
    restored = component_pages.merge_widget_section(data, snapshot, 'data')
    assert restored == {**live, 'standaloneFilter': False, 'listSettings': {}}


@pytest.mark.asyncio
async def test_display_group_sorting_round_trip_and_visible_column_validation(pages_environment):
    from fastapi import HTTPException
    db, form, user, client = pages_environment
    user['is_admin'] = True
    value = definition()
    value['widgets'][-1]['listSettings'] = {'displayGroups': [{'id': 'display', 'name': '排序', 'columns': ['title'], 'sortableColumns': ['qty']}]}
    with pytest.raises(HTTPException) as exc:
        await component_pages.validate_publish(db, user, component_pages.PageDefinition.model_validate(value))
    assert exc.value.status_code == 422
    value['widgets'][-1]['listSettings']['displayGroups'][0]['sortableColumns'] = ['title']
    page = await create_publish(client, user, value)
    group = page['publishedDefinition']['widgets'][-1]['listSettings']['displayGroups'][0]
    assert group['sortableColumns'] == ['title']


@pytest.mark.asyncio
async def test_display_group_default_sort_round_trip_and_group_boundaries(pages_environment):
    from fastapi import HTTPException
    db, form, user, client = pages_environment
    user['is_admin'] = True
    value = definition()
    group = {'id': 'display', 'name': '组内排序', 'columns': ['title'], 'sortableColumns': ['title'],
             'defaultSort': {'field': 'title', 'order': 'desc'}, 'inheritDefaultSort': False}
    value['widgets'][-1]['listSettings'] = {'displayGroups': [group]}
    page = await create_publish(client, user, value)
    saved = page['publishedDefinition']['widgets'][-1]['listSettings']['displayGroups'][0]
    assert saved['defaultSort'] == {'field': 'title', 'order': 'desc'}
    assert saved['inheritDefaultSort'] is False
    for invalid in [{**group, 'sortableColumns': []}, {**group, 'defaultSort': {'field': 'qty', 'order': 'asc'}}]:
        value['widgets'][-1]['listSettings']['displayGroups'] = [invalid]
        with pytest.raises(HTTPException) as exc:
            await component_pages.validate_publish(db, user, component_pages.PageDefinition.model_validate(value))
        assert exc.value.status_code == 422


def test_filter_schemes_project_tabs_and_fields_by_any_matching_subject():
    widget = {'filterSettings': {'schemes': [
        {'id': 'common', 'name': '常用', 'fieldControls': {'qty': 'checkbox'}, 'groups': [{'id': 'public', 'columns': ['title']},
            {'id': 'role', 'roleIds': [4], 'columns': ['qty']}]},
        {'id': 'user', 'name': '个人', 'groups': [{'id': 'u', 'userIds': [12], 'columns': ['qty']}]},
        {'id': 'org', 'name': '部门', 'groups': [{'id': 'o', 'orgUnitIds': [8], 'columns': ['title']}]}]}}
    before = copy.deepcopy(widget)
    resolve = component_pages.resolve_filter_schemes
    ordinary = resolve(widget, set(), 99, set())['filterSettings']['schemes']
    assert [scheme['id'] for scheme in ordinary] == ['common']
    assert [group['id'] for group in ordinary[0]['groups']] == ['public']
    assert ordinary[0]['fieldControls'] == {}
    mixed = resolve(widget, {4}, 12, {8})['filterSettings']['schemes']
    assert [scheme['id'] for scheme in mixed] == ['common', 'user', 'org']
    assert [group['id'] for group in mixed[0]['groups']] == ['public', 'role']
    assert mixed[0]['fieldControls'] == {'qty': 'checkbox'}
    assert widget == before
    assert resolve({'filterSettings': {}}, set()) == {'filterSettings': {}}
    assert resolve({'filterSettings': {'schemes': [widget['filterSettings']['schemes'][1]]}}, set(), 99) is None


@pytest.mark.asyncio
async def test_filter_schemes_validate_visible_scheme_fields_and_clear_switch_queries(pages_environment):
    db, form, user, client = pages_environment
    await seed(db, 'Alpha'); await seed(db, 'Beta')
    value = definition()
    value['widgets'].append({'id': 'filter', 'type': 'record-filter', 'title': '方案筛选', 'targetWidgetIds': ['total'],
        'filterSettings': {'schemes': [
            {'id': 'title', 'name': '按主题', 'showKeyword': False, 'groups': [{'id': 'title-fields', 'name': '全部用户', 'columns': ['title']}]},
            {'id': 'qty', 'name': '按数量', 'groups': [{'id': 'qty-fields', 'name': '角色组', 'roleIds': [1], 'columns': ['qty']}]}
        ]}})
    page = await create_publish(client, user, value)
    user['is_admin'] = False
    path = f'/pages/{page["code"]}/data'
    queried = await client.post(path, json={'filter_queries': {'filter': {'schemeId': 'title', 'filters': [{'field':'title','op':'equals','value':'Alpha'}]}}})
    assert queried.status_code == 200, queried.text
    assert queried.json()['analyticsData']['metricValues']['total'] == 1
    switched = await client.post(path, json={'filter_queries': {'filter': {'schemeId':'qty','filters':[]}}})
    assert switched.status_code == 200
    assert switched.json()['analyticsData']['metricValues']['total'] == 2
    assert (await client.post(path, json={'filter_queries': {'filter': {'schemeId':'title','filters':[{'field':'qty','op':'equals','value':2}]}}})).status_code == 422
    user['uid'] = 99
    runtime = (await client.get(f'/pages/{page["code"]}')).json()['definition']
    assert [item['id'] for item in runtime['widgets'][-1]['filterSettings']['schemes']] == ['title']
    assert (await client.post(path, json={'filter_queries': {'filter': {'schemeId':'qty'}}})).status_code == 422
    user['is_admin'] = True
    invalid = copy.deepcopy(value)
    invalid['widgets'][-1]['filterSettings']['schemes'][0]['groups'][0]['columns'] = ['nonexistent']
    assert (await client.post(f'/pages/{page["code"]}/publish', json={'definition':invalid,'expectedRevision':page['revision']})).status_code == 422
    invalid = copy.deepcopy(value)
    invalid['widgets'][-1]['filterSettings']['schemes'][1]['groups'][0]['userIds'] = [999999]
    assert (await client.post(f'/pages/{page["code"]}/publish', json={'definition':invalid,'expectedRevision':page['revision']})).status_code == 422


def test_display_group_page_size_and_empty_text_match_the_current_audience():
    widget = {'listSettings': {'pageSize': 20, 'emptyText': '旧提示', 'displayGroups': [
        {'roleIds': [2], 'columns': ['title'], 'pageSize': 5, 'emptyText': '暂无我的申请'},
        {'roleIds': [3], 'columns': ['title'], 'pageSize': 50, 'emptyText': '暂无待办'}]}}
    original = copy.deepcopy(widget)
    resolve = component_pages.resolve_display_groups
    assert resolve(widget, {2})['listSettings']['pageSize'] == 5
    assert resolve(widget, {3})['listSettings']['emptyText'] == '暂无待办'
    assert resolve(widget, {2, 3})['listSettings']['pageSize'] == 5
    assert widget == original
    widget['listSettings']['displayGroups'][0].update(pageSize=None, emptyText=' ')
    assert resolve(widget, {2, 3})['listSettings']['emptyText'] == '暂无待办'
    assert resolve(widget, {2})['listSettings']['pageSize'] == 20


@pytest.mark.asyncio
async def test_display_group_presentation_round_trips(pages_environment):
    db, form, user, client = pages_environment
    value = definition()
    value['widgets'][-1]['listSettings'] = {'displayGroups': [{'id': 'display', 'name': '独立分页', 'columns': ['title'], 'pageSize': 7, 'emptyText': '没有符合条件的申请'}]}
    page = await create_publish(client, user, value)
    saved = page['publishedDefinition']['widgets'][-1]['listSettings']['displayGroups'][0]
    assert saved['pageSize'] == 7
    assert saved['emptyText'] == '没有符合条件的申请'
    user['is_admin'] = False
    payload = (await client.get('/pages/' + page['code'])).json()
    projected = next(widget for widget in payload['definition']['widgets'] if widget['id'] == 'list')['listSettings']
    assert projected['pageSize'] == 7
    assert projected['emptyText'] == '没有符合条件的申请'


def test_new_filter_scheme_keyword_search_is_opt_in():
    scheme = component_pages.FilterScheme(id='new', name='New')
    assert scheme.showKeyword is False
    assert component_pages.FilterScheme(id='old', name='Old', showKeyword=True).showKeyword is True
    assert component_pages.FilterSettings().showKeyword is True  # legacy pages keep their configured behavior


@pytest.mark.asyncio
async def test_audience_templates_extract_subjects_without_importing_fields_or_actions(pages_environment):
    db, form, user, client = pages_environment
    user['is_admin'] = True
    saved = await client.post('/pages/permission-templates', json={'scope':'display','name':'字段权限模板',
        'groups':[{'id':'group','name':'角色组','roleIds':[1],'columns':['title'],'actions':['refresh']}]})
    assert saved.status_code == 200, saved.text
    imported = (await client.get('/pages/permission-templates?scope=audience')).json()['data']
    assert len(imported) == 1
    group = imported[0]['groups'][0]
    assert group['roleIds'] == [1]
    assert group['actions'] == []
    assert 'columns' not in group
    assert (await client.post('/pages/permission-templates', json={'scope':'audience','name':'共享对象','groups':[group]})).status_code == 200
    assert (await client.post('/pages/permission-templates', json={'scope':'audience','name':'非法按钮','groups':[{**group,'actions':['query']}]})).status_code == 422
    user['tenant_id'] = 2
    assert (await client.get('/pages/permission-templates?scope=audience')).json()['data'] == []


@pytest.mark.asyncio
async def test_legacy_form_shared_designer_preserves_runtime_until_publication(pages_environment):
    db, form, user, client = pages_environment
    await seed(db, 'Keep business record')
    form.config = {'assemblyKind': 'interaction', 'viewConfigDraft': {'private': True}}
    await db.commit()
    assert (await client.get(f'/pages/forms/{form.code}/binding')).json()['enabled'] is False
    user['is_admin'] = True
    pending = (await client.get(f'/pages/forms/{form.code}/binding')).json()
    assert pending['enabled'] and pending['form']['id'] == form.id
    page = (await client.post(f'/pages/forms/{form.id}/binding', json={'blank': True})).json()
    assert page['definition']['widgets'] == []
    assert page['definition']['sourceFormId'] is None
    await db.refresh(form)
    assert form.config['viewConfigDraft'] == {'private': True}
    assert form.status == 'published'
    user['is_admin'] = False
    assert (await client.get(f'/pages/forms/{form.code}/binding')).json()['enabled'] is False
    user['is_admin'] = True
    response = await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': page['definition'], 'expectedRevision': page['revision']})
    assert response.status_code == 200, response.text
    user['is_admin'] = False
    assert (await client.get(f'/pages/forms/{form.code}/binding')).json()['code'] == page['code']
    assert len((await client.get('/forms/1/records')).json()['data']) == 1


@pytest.mark.asyncio
async def test_shared_page_formula_calculation_and_missing_field_validation(pages_environment):
    db, _, user, client = pages_environment
    await seed(db, 'Formula record')
    value = definition()
    value['widgets'] = [{'id': 'formula', 'type': 'metric', 'title': '平均数量',
                         'expression': 'sum(qty) / count()', 'width': 6}]
    page = await create_publish(client, user, value)
    response = await client.post(f'/pages/{page["code"]}/data', json={})
    assert response.status_code == 200, response.text
    assert response.json()['analyticsData']['metricValues']['formula'] == 2
    for expression in ('sum(missing)', '__import__("os")', 'sum('):
        invalid = copy.deepcopy(value)
        invalid['widgets'][0]['expression'] = expression
        response = await client.post(f'/pages/{page["code"]}/publish', json={
            'definition': invalid, 'expectedRevision': page['revision']})
        assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_menu_page_target_rejects_drafts_and_obeys_page_audience(environment, monkeypatch):
    from app.api import applications
    from app.models.relational import Application, ApplicationRole, ComponentPage, Role, UserRole

    db, factory, _, user, client = environment
    user['is_admin'] = True
    app_api = client._transport.app
    app_api.include_router(component_pages.router, prefix='/pages')
    app_api.include_router(applications.router, prefix='/applications')

    async def query_fixture_database(query):
        async with factory() as session:
            return await query(session)

    monkeypatch.setattr(applications, 'safe_db_call', query_fixture_database)
    app = Application(tenant_id=1, name='流程应用', code='request-app', status='published')
    db.add_all([app, Role(id=2, tenant_id=1, name='reviewer', label='Reviewer'),
                ComponentPage(tenant_id=2, code='other-page', draft={'title': '其他租户页面'})])
    await db.flush()
    db.add(ApplicationRole(tenant_id=1, application_id=app.id, role_id=1))
    await db.commit()

    draft = await client.post('/pages', json={'title': '审批页面'})
    assert draft.status_code == 200, draft.text
    page = draft.json()
    path = f'/forms/applications/{app.id}/menu-nodes'
    assert (await client.post(path, json={'title': '审批', 'page_code': page['code']})).status_code == 409
    assert (await client.post(path, json={'title': '其他', 'page_code': 'other-page'})).status_code == 404

    legacy = await client.post(path, json={'title': '审批', 'form_id': 1, 'route_path': '/dynamic/record-contract'})
    assert legacy.status_code == 200, legacy.text
    entry = legacy.json()['data']
    assert entry['route_path'] == '/dynamic/record-contract'
    published = await client.post(f'/pages/{page["code"]}/publish', json={
        'definition': {**page['definition'], 'roleIds': [2]},
        'expectedRevision': page['revision'],
    })
    assert published.status_code == 200, published.text
    migrated = await client.put(f'{path}/{entry["id"]}', json={'page_code': page['code']})
    assert migrated.status_code == 200, migrated.text
    [saved] = (await client.get(path)).json()['data']
    assert (saved['id'], saved['title'], saved['form_id'], saved['page_code'], saved['route_path']) == (
        entry['id'], '审批', None, page['code'], f'/pages/{page["code"]}',
    )

    user['is_admin'] = False
    runtime_path = f'/applications/{app.id}/menus'
    hidden = await client.get(runtime_path)
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()['data'] == []
    db.add(UserRole(tenant_id=1, user_id=user['uid'], role_id=2))
    await db.commit()
    visible = await client.get(runtime_path)
    assert visible.status_code == 200, visible.text
    assert [item['route_path'] for item in visible.json()['data']] == [saved['route_path']]

@pytest.mark.asyncio
async def test_new_menu_creates_a_page_draft_and_appears_after_publication(pages_environment, monkeypatch):
    from app.api import applications
    from app.models.relational import Application

    db, _, user, client = pages_environment
    user['is_admin'] = True
    client._transport.app.include_router(applications.router, prefix='/applications')

    async def query_fixture_database(query):
        return await query(db)

    monkeypatch.setattr(applications, 'safe_db_call', query_fixture_database)
    app = Application(tenant_id=1, name='测试应用', code='draft-menu-app', status='published')
    db.add(app)
    await db.commit()
    path = f'/forms/applications/{app.id}/menu-nodes'
    parent = (await client.post(path, json={'title': '分组', 'node_type': 'group'})).json()['data']
    response = await client.post(path, json={'title': '巡检', 'create_page': True, 'parent_id': parent['id']})
    assert response.status_code == 200, response.text
    entry = response.json()['data']
    assert entry['parent_id'] == parent['id']
    code = entry['page_code']
    editor = (await client.get(f'/pages/{code}/editor')).json()
    assert editor['definition']['title'] == '巡检'
    assert editor['publishedVersion'] == 0
    assert (await client.put(f'{path}/{entry["id"]}', json={'default_entry': True})).status_code == 422
    runtime = f'/applications/{app.id}/menus'
    [group] = (await client.get(runtime)).json()['data']
    assert not group.get('children')
    response = await client.post(f'/pages/{code}/publish', json={
        'definition': editor['definition'], 'expectedRevision': editor['revision'],
    })
    assert response.status_code == 200, response.text
    [group] = (await client.get(runtime)).json()['data']
    assert [item['route_path'] for item in group['children']] == [entry['route_path']]


@pytest.mark.asyncio
async def test_workspace_canvas_uses_versioned_server_page(pages_environment):
    db, form, user, client = pages_environment
    user['is_admin'] = False
    assert (await client.post('/pages/workspace/home')).status_code == 403
    assert (await client.get('/pages/workspace/home')).json() == {'code': None}
    user['is_admin'] = True
    binding = await client.post('/pages/workspace/home')
    assert binding.status_code == 200, binding.text
    code = binding.json()['code']
    editor = (await client.get(f'/pages/{code}/editor')).json()
    assert editor['publishedVersion'] == 1
    assert {w['workspaceModule'] for w in editor['definition']['widgets']} == {'overview', 'continuation', 'recent', 'support', 'forms'}
    draft = copy.deepcopy(editor['definition'])
    draft['widgets'] = [draft['widgets'][-1], draft['widgets'][0]]
    draft['widgets'][0]['width'] = 24
    draft['widgets'][0]['title'] = '常用业务入口'
    draft['style']['componentSurface'] = 'plain'
    draft['style']['componentDefaults'] = {'container': {'surface': 'plain', 'padding': 0}, 'header': {'divider': False}, 'content': {'gap': 16}}
    draft['widgets'][0]['presentation'] = {'header': {'visible': False, 'titleVisible': False, 'actionsVisible': True}, 'content': {'gap': 0, 'separators': False, 'innerSurface': 'plain'}}
    draft['widgets'][0]['appearance'].update(surface='soft', headingStyle='inline', showTitle=False)
    saved = await client.put(f'/pages/{code}/draft', json={'definition': draft, 'expectedRevision': editor['revision']})
    assert saved.status_code == 200, saved.text
    preview = await client.post(f'/pages/{code}/preview', json={'definition': draft, 'filters': {}})
    assert preview.status_code == 200, preview.text
    user['is_admin'] = False
    runtime = (await client.get(f'/pages/{code}')).json()
    assert len(runtime['definition']['widgets']) == 5  # drafts never leak to viewers
    user['is_admin'] = True
    published = await client.post(f'/pages/{code}/publish', json={'definition': draft, 'expectedRevision': saved.json()['revision']})
    assert published.status_code == 200, published.text
    assert (await client.post('/pages/workspace/home')).json()['code'] == code
    latest = (await client.get(f'/pages/{code}/editor')).json()
    assert latest['publishedVersion'] == 2  # opening home never overwrites the design
    user['is_admin'] = False
    runtime = (await client.get(f'/pages/{code}')).json()
    assert len(runtime['definition']['widgets']) == 2
    assert runtime['definition']['widgets'][0]['title'] == '常用业务入口'
    assert runtime['definition']['style']['componentSurface'] == 'plain'
    assert runtime['definition']['style']['componentDefaults']['container']['padding'] == 0
    assert runtime['definition']['widgets'][0]['presentation']['header']['visible'] is False
    assert runtime['definition']['widgets'][0]['presentation']['content']['gap'] == 0
    assert runtime['definition']['widgets'][0]['presentation']['content']['separators'] is False
    appearance = runtime['definition']['widgets'][0]['appearance']
    assert appearance['surface'] == 'soft'
    assert appearance['headingStyle'] == 'inline'
    assert appearance['showTitle'] is False
    data = await client.post(f'/pages/{code}/data', json={'filters': {}})
    assert data.status_code == 200, data.text


def test_workspace_modules_do_not_require_a_business_source():
    value = component_pages.PageDefinition(title='工作台', widgets=[component_pages.PageWidget(
        id='tasks', type='workspace', workspaceModule='support', title='我的待办')])
    assert component_pages.source_definitions(value) == []


def test_component_presentation_rejects_invalid_style_values():
    from pydantic import ValidationError
    for invalid in [{'container': {'padding': -1}}, {'container': {'background': 'url(example)'}}, {'content': {'gap': 99}}, {'header': {'layout': 'unknown'}}]:
        with pytest.raises(ValidationError):
            component_pages.ComponentPresentation.model_validate(invalid)


def test_basic_section_versions_include_presentation_without_touching_data():
    widget = {'id': 'one', 'type': 'workspace', 'presentation': {'container': {'padding': 0}}, 'dataBinding': {'formId': 1}}
    snapshot = component_pages.widget_section(widget, 'basic')
    assert snapshot['presentation']['container']['padding'] == 0
    assert 'dataBinding' not in snapshot
    merged = component_pages.merge_widget_section({'id': 'one', 'type': 'workspace', 'dataBinding': {'formId': 2}}, snapshot, 'basic')
    assert merged['presentation'] == widget['presentation']
    assert merged['dataBinding'] == {'formId': 2}


@pytest.mark.asyncio
async def test_presentation_overrides_preserve_inheritance_across_versions(pages_environment):
    _, _, user, client = pages_environment
    original = definition()
    page_defaults = {'container': {'background': '#123456', 'padding': 0}}
    inherited = {'container': {'radius': 0}, 'header': {'visible': False}}
    automatic = {'container': {'radius': 0, 'background': None}, 'header': {'visible': False}}
    original['style'] = {'componentDefaults': page_defaults}
    original['widgets'][0]['presentation'] = inherited
    page = await create_publish(client, user, original)
    code = page['code']
    assert page['publishedDefinition']['widgets'][0]['presentation'] == inherited

    draft = copy.deepcopy(page['definition'])
    draft['style']['componentDefaults'] = {'container': {'padding': 0}}
    draft['widgets'][0]['presentation'] = automatic
    draft['widgets'][0].update(aggregate='sum', measure='qty')
    response = await client.put(f'/pages/{code}/draft', json={
        'definition': draft, 'expectedRevision': page['revision'],
    })
    assert response.status_code == 200, response.text
    page = response.json()
    assert page['definition']['style']['componentDefaults'] == draft['style']['componentDefaults']
    assert page['definition']['widgets'][0]['presentation'] == automatic
    assert page['publishedDefinition']['widgets'][0]['presentation'] == inherited

    for section, published_presentation in [('data', inherited), ('basic', automatic)]:
        response = await client.post(f'/pages/{code}/widgets/total/{section}/publish', json={
            'definition': page['definition'], 'expectedRevision': page['revision'],
        })
        assert response.status_code == 200, response.text
        page = response.json()
        assert page['publishedDefinition']['style']['componentDefaults'] == page_defaults
        assert page['publishedDefinition']['widgets'][0]['presentation'] == published_presentation

    history = await client.get(f'/pages/{code}/widgets/total/basic/versions')
    assert history.status_code == 200, history.text
    assert [item['snapshot']['presentation'] for item in history.json()['items']] == [automatic, inherited]
    snapshot = await client.get(f'/pages/{code}/versions/1')
    assert snapshot.status_code == 200, snapshot.text
    restored = await client.put(f'/pages/{code}/draft', json={
        'definition': snapshot.json()['definition'], 'expectedRevision': page['revision'],
    })
    assert restored.status_code == 200, restored.text
    assert restored.json()['definition']['widgets'][0]['presentation'] == inherited
    assert restored.json()['publishedDefinition']['widgets'][0]['presentation'] == automatic


@pytest.mark.asyncio
async def test_approval_status_list_fields_and_group_intent_survive_publication(pages_environment):
    from app.services.form_application_lifecycle import APPROVAL_STATUS_FIELD

    _, _, user, client = pages_environment
    value = definition()
    record_list = value['widgets'][-1]
    record_list.update(
        listSettings={'displayGroups': [
            {'id': 'show', 'name': 'Show', 'userIds': [1], 'columns': [APPROVAL_STATUS_FIELD, 'title'], 'approvalStatusConfigured': True},
            {'id': 'hide', 'name': 'Hide', 'userIds': [2], 'columns': ['title'], 'approvalStatusConfigured': True},
        ]},
        filterSettings={'schemes': [{'id': 'approvals', 'name': 'Approvals', 'groups': [
            {'id': 'with-status', 'name': 'With status', 'userIds': [1], 'columns': [APPROVAL_STATUS_FIELD]},
            {'id': 'without-status', 'name': 'Without status', 'userIds': [2], 'columns': ['title']},
        ]}]},
    )
    value['widgets'].append({'id': 'approval-filter', 'type': 'record-filter', 'title': 'Approval filter',
        'targetWidgetIds': ['list'], 'filterFields': [APPROVAL_STATUS_FIELD]})
    page = await create_publish(client, user, value)

    user['is_admin'] = False
    for uid, columns, field in [(1, [APPROVAL_STATUS_FIELD, 'title'], APPROVAL_STATUS_FIELD), (2, ['title'], 'title')]:
        user['uid'] = uid
        response = await client.get(f'/pages/{page["code"]}')
        assert response.status_code == 200, response.text
        visible = next(item for item in response.json()['definition']['widgets'] if item['id'] == 'list')
        assert visible['listSettings']['columns'] == columns
        assert visible['listSettings']['displayGroups'][0]['approvalStatusConfigured'] is True
        assert visible['filterSettings']['schemes'][0]['groups'][0]['columns'] == [field]

    path = f'/pages/{page["code"]}/data'
    condition = {'field': APPROVAL_STATUS_FIELD, 'op': 'equals', 'value': 'pending'}
    valid = await client.post(path, json={'filter_queries': {'approval-filter': {'filters': [condition]}}})
    assert valid.status_code == 200, valid.text
    invalid = await client.post(path, json={'filter_queries': {'approval-filter': {'filters': [{**condition, 'value': 'active'}]}}})
    assert invalid.status_code == 422
    assert invalid.headers['X-Error-Code'] == 'COMPONENT_QUERY_INVALID'

    user['is_admin'] = True
    value['widgets'][-1]['targetWidgetIds'] = ['total']
    unsupported = await client.post(f'/pages/{page["code"]}/publish',
        json={'definition': value, 'expectedRevision': page['revision']})
    assert unsupported.status_code == 422
    assert unsupported.headers['X-Error-Code'] == 'COMPONENT_QUERY_INVALID'


@pytest.mark.asyncio
async def test_record_list_metadata_uses_separate_display_and_filter_configuration(pages_environment):
    _, _, user, client = pages_environment
    value = definition()
    columns = ['_record_id', 'title', '_created_by', '_created_at', '_updated_by', '_updated_at']
    group = {'id': 'system', 'name': 'System columns', 'userIds': [1], 'columns': columns,
             'recordMetadataConfigured': True, 'approvalStatusConfigured': True}
    value['widgets'][-1]['listSettings'] = {'displayGroups': [group]}
    page = await create_publish(client, user, value)
    user['is_admin'] = False
    response = await client.get(f'/pages/{page["code"]}')
    assert response.status_code == 200, response.text
    visible = next(item for item in response.json()['definition']['widgets'] if item['id'] == 'list')
    assert visible['listSettings']['columns'] == columns
    projected = visible['listSettings']['displayGroups'][0]
    assert projected['recordMetadataConfigured'] is True and projected['approvalStatusConfigured'] is True

    user['is_admin'] = True
    group['sortableColumns'] = ['_record_id']
    before = await client.post(f'/pages/{page["code"]}/publish',
        json={'definition': value, 'expectedRevision': page['revision']})
    assert before.status_code == 422 and before.headers['X-Error-Code'] == 'COMPONENT_QUERY_INVALID'
    group.pop('sortableColumns')
    value['widgets'][-1]['listSettings']['displayGroups'].append({
        'id': 'business', 'name': 'Business columns', 'userIds': [2], 'columns': ['title']})
    value['widgets'][-1]['filterSettings'] = {'schemes': [{'id': 'metadata-filters', 'name': 'Metadata filters',
        'groups': [{'id': 'metadata', 'name': 'Metadata', 'columns': ['_updated_at'], 'userIds': [1]},
                   {'id': 'title', 'name': 'Title', 'columns': ['title'], 'userIds': [2]}]}]}
    page = await create_publish(client, user, value)
    user['is_admin'] = False
    for uid, expected in [(1, ['_updated_at']), (2, ['title'])]:
        user['uid'] = uid
        result = (await client.get(f'/pages/{page["code"]}')).json()
        widget = next(item for item in result['definition']['widgets'] if item['id'] == 'list')
        assert widget['filterSettings']['schemes'][0]['groups'][0]['columns'] == expected
        assert widget['filterSettings']['schemes'][0]['groups'][0]['columns'] != columns

    user['uid'] = 1
    user['is_admin'] = True
    value['widgets'].append({'id': 'metadata-filter', 'type': 'record-filter', 'title': 'Metadata filter',
        'targetWidgetIds': ['list'], 'filterSettings': value['widgets'][-1]['filterSettings']})
    linked = await create_publish(client, user, value)
    path = f'/pages/{linked["code"]}/data'
    filter_request = {'schemeId': 'metadata-filters', 'filters': [
        {'field': '_updated_at', 'op': 'between', 'value': ['2026-11-17', '2026-11-18']}]}
    assert (await client.post(path, json={'filter_queries': {'metadata-filter': filter_request}})).status_code == 200
    filter_request['filters'][0]['op'] = 'contains'
    invalid = await client.post(path, json={'filter_queries': {'metadata-filter': filter_request}})
    assert invalid.status_code == 422 and invalid.headers['X-Error-Code'] == 'COMPONENT_QUERY_INVALID'
    value['widgets'][-1]['targetWidgetIds'] = ['total']
    unsupported = await client.post(f'/pages/{linked["code"]}/publish',
        json={'definition': value, 'expectedRevision': linked['revision']})
    assert unsupported.status_code == 422 and unsupported.headers['X-Error-Code'] == 'COMPONENT_QUERY_INVALID'


def test_system_display_columns_preserve_the_business_column_limit():
    from pydantic import ValidationError
    from app.services.component_page_definitions import DisplayGroup, ListSettings, SYSTEM_DISPLAY_COLUMNS

    regular = [f'field_{index}' for index in range(100)]
    all_columns = sorted(SYSTEM_DISPLAY_COLUMNS) + regular
    assert len(all_columns) == 106
    assert DisplayGroup(id='system', name='System columns', columns=all_columns).columns == all_columns
    assert ListSettings(columns=all_columns).columns == all_columns

    with pytest.raises(ValidationError):
        DisplayGroup(id='over-limit', name='Over limit', columns=regular + ['extra_field'])
    with pytest.raises(ValidationError):
        ListSettings(columns=regular + ['extra_field'])
    with pytest.raises(ValidationError):
        ListSettings(columns=[])
