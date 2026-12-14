const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');

const read = file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
const run = (source, globals) => vm.runInNewContext(ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, globals);
const tick = () => new Promise(setImmediate);
const ignore = () => {};

// Isolate the page's request statements from its large editor and Ant Design tree.
// Both the effect callback and the setup/cleanup wrapper come from production code.
async function replay(file, component, select, globals, expose = 'undefined') {
  const source = ts.createSourceFile(file, read(file), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const page = source.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === component);
  const body = page.body.statements.map(node => node.getText(source)).filter(text => select.test(text));
  const effects = [], layouts = [];
  const useEffect = start => effects.push(start);
  const useLayoutEffect = start => layouts.push(start);
  const utils = { exports: {}, queueMicrotask };
  run(read('utils/deferEffect.ts'), utils);
  const hooks = { exports: {}, require: key => key === 'react' ? { useEffect } : utils.exports };
  run(read('hooks/useRequestEffect.ts'), hooks);
  const query = run([...body, expose].join('\n'), { ...globals, useEffect, useLayoutEffect, useRef: current => ({ current }), ...utils.exports, ...hooks.exports });
  assert.ok(effects.length);
  const discarded = [...layouts, ...effects].map(start => start());
  discarded.forEach(stop => stop?.());
  const layoutCleanups = layouts.map(start => start());
  const leave = () => layoutCleanups.splice(0).forEach(cleanup => cleanup?.());
  const live = effects.map(start => start());
  await tick();
  return { query, leave, stop: () => { leave(); live.forEach(stop => stop?.()); } };
}

test('the designer restores a numeric route once using the resolved name, fields and layout', async () => {
  const calls = [], busy = [];
  const fields = [{ key: 'amount' }];
  const stored = [{ id: 'amount', width: 12 }];
  const readRows = (key, data = []) => async id => {
    calls.push([key, id]);
    return { data: { data } };
  };
  let resolved, layout, flow;
  const { stop } = await replay('pages/FormSettings/index.tsx', 'FormSettingsPage',
    /^useRequestEffect\([\s\S]*const loadPersistedFlow/, {
      staticBaseConfig: { id: '7', name: '旧名称', fields: [] }, aiFormDraft: undefined,
      editSourceForm: true, designerReloadKey: 0, setResolvingPlatformConfig: value => busy.push(value),
      setFlowLoadError: error => assert.equal(error, ''), message: {error: assert.fail},
      resolvePlatformFormForConfig: async id => {
        calls.push(['form', id]);
        return {id: 7, code:'report', name:'报表', fields, config:{}};
      },
      platformFieldsToDesignerFields: value => value, inferFormDesignerKind: () => 'analysis',
      listPlatformFormLayouts: readRows('layout', [{layout_type:'form', config:stored}]),
      getViewConfigMeta: () => ({}), restoreDesignerLayout: (_, __, ___, saved) => saved,
      initialLayoutHistory: value => value, setLayout: value => {layout=value;},
      setResolvedForm: value => {resolved=value;}, setDatabaseFieldsByForm: ignore, setPlatformForm: ignore,
      setFormAppearance: ignore, normalizeFormAppearance: ignore, setCanvasSettings: ignore,
      setSelectedControlId: ignore, setSelectedAssetKey: ignore, setAnalyticsDesign: ignore,
      getStoredAnalyticsDesign: ignore, setPermissionDrafts: ignore, permissionDraftsFromConfig: ignore,
      listPlatformFormPermissions: readRows('permissions'), setFormPermissionRows: ignore,
      getStoredViewConfig: () => ({}), setViewConfig: ignore, getWorkflowDesignerMeta: () => ({}),
      setWorkflowMeta: ignore, listWorkflowBindings: readRows('bindings'),
      makeProfessionalFlowConfig: config => config, setProfessionalFlowConfig: value => {flow=value;},
      setOtherChanges: ignore,
    });
  assert.deepEqual(calls, [['form','7'],['layout',7],['permissions',7],['bindings',7]]);
  assert.deepEqual(busy, [true,false]);
  assert.equal(resolved.route, '7');
  assert.equal(resolved.config.kind, 'analysis');
  assert.equal(flow.kind, 'business');
  assert.equal(flow.id, 'report');
  assert.equal(flow.name, '报表');
  assert.equal(flow.fields, fields);
  assert.equal(layout, stored);
  stop();
});

test('a late form response cannot start the next layout read after leaving the designer', async () => {
  let complete, layouts = 0;
  const { stop } = await replay('pages/FormSettings/index.tsx', 'FormSettingsPage',
    /^useRequestEffect\([\s\S]*const loadPersistedFlow/, {
      staticBaseConfig: { id: '7' }, aiFormDraft: undefined, editSourceForm: false, designerReloadKey: 0,
      setResolvingPlatformConfig: ignore, setFlowLoadError: ignore,
      resolvePlatformFormForConfig: () => new Promise(resolve => {complete=resolve;}),
      platformFieldsToDesignerFields: ignore, inferFormDesignerKind: ignore,
      listPlatformFormLayouts: async () => {layouts++;return {data:{}};},
    });
  stop();
  complete({id:7});
  await tick();
  assert.equal(layouts, 0);
});

for (const failed of [false, true]) test(`designer ignores late directory ${failed ? 'errors' : 'results'} on exit`, async () => {
  const reads = [], writes = [];
  let settle;
  const pending = new Promise((resolve,reject) => {
    settle = failed ? () => reject(new Error('unavailable')) : () => resolve({data:{data:[]}});
  });
  const load = name => () => {reads.push(name);return pending;};
  const record = () => writes.push('updated');
  const {leave,stop} = await replay('pages/FormSettings/index.tsx', 'FormSettingsPage',
    /^const directoryMounted =|^useLayoutEffect\([\s\S]*directoryMounted|^useRequestEffect\([\s\S]*(adminListUsers|getFormOptionSources)/, {
      adminListUsers:load('users'), adminListRoles:load('roles'), adminListOrgUnits:load('units'),
      getFormOptionSources:load('options'), listPlatformForms:load('forms'),
      setIdentityUsers:record, setIdentityRoleRecords:record, setIdentityRoles:record, setIdentityOrgUnits:record,
      setOptionCatalog:record, setReferenceForms:record, message:{warning:record,error:record},
    });
  assert.deepEqual(reads.sort(), ['forms','options','roles','units','users']);
  leave(); // React has committed the next screen, but passive cleanup has not yet run.
  settle();
  await tick();
  assert.deepEqual(writes, []);
  stop();
});

test('a read receipt cannot reload an old inbox page after navigation or unmount', async () => {
  const calls = [];
  let complete;
  const mark = () => new Promise(resolve => {complete=resolve;});
  const {query,leave,stop} = await replay('components/NotificationCenter/index.tsx','NotificationCenter',
    /^const (?:load = useCallback|openNotice =|markAll =)|^useLayoutEffect\([\s\S]*viewRevision|^useEffect\(\(\) => deferEffect/, {
      user:{id:7}, page:1, PAGE_SIZE:20, openRef:{current:true}, document:{hidden:false},
      pending:{current:false}, generation:{current:0}, viewRevision:{current:0}, useCallback: fn=>fn,
      setLoading:ignore, setItems:ignore, setTotal:ignore, setUnread:ignore, setError:ignore,
      window:{setInterval:ignore, clearInterval:ignore, addEventListener:ignore, removeEventListener:ignore},
      onWindowReturn:()=>ignore, APPROVAL_NOTIFICATIONS_CHANGED:'changed',
      markNotificationRead:mark, markAllNotificationsRead:mark, navigate:()=>calls.push('navigate'), setOpen:ignore,
      listNotifications:async ({page})=>{calls.push(page);return {data:{}};},
    }, '({openNotice,markAll})');
  const one = query.openNotice({id:8, is_read:false, target_url:'/tasks'});
  const finishOne = complete;
  const all = query.markAll();
  leave();
  finishOne();
  complete();
  await Promise.all([one,all]);
  assert.deepEqual(calls, [1]);
  stop();
});

test('the notification list supplies the badge count and hidden or overlapping polls are skipped', async () => {
  const calls = [], counts = [], openRef = { current: false }, document = {hidden:false};
  let poll, complete;
  const {query: load, stop} = await replay('components/NotificationCenter/index.tsx', 'NotificationCenter',
    /^const load = useCallback|^useLayoutEffect\([\s\S]*viewRevision|^useEffect\(\(\) => deferEffect/, {
      user:{id:7}, page:1, PAGE_SIZE:20, openRef, document, pending:{current:false}, generation:{current:0}, viewRevision:{current:0},
      useCallback: fn => fn, setLoading: ignore, setItems: ignore, setTotal: ignore,
      setUnread: count => counts.push(count), setError: message => assert.equal(message,''),
      window:{setInterval: fn => {poll=fn;}, clearInterval:ignore, addEventListener:ignore, removeEventListener:ignore},
      onWindowReturn: () => ignore, APPROVAL_NOTIFICATIONS_CHANGED:'changed',
      getUnreadCount: async () => {calls.push('count');return {data:{unread_count:2}};},
      listNotifications: () => {calls.push('list');return new Promise(resolve => {complete=resolve;});},
    }, 'load');
  openRef.current = true;
  const reading = load();
  poll();
  complete({data:{unread_count:5, data:[], total:0}});
  await reading;
  document.hidden = true;
  poll();
  assert.deepEqual(calls, ['count','list']);
  assert.deepEqual(counts, [2,5]);
  document.hidden = false;
  poll();
  stop();
  complete({data:{unread_count:8}});
  await tick();
  assert.deepEqual(calls, ['count','list','list']);
  assert.deepEqual(counts, [2,5]);
});

for (const businessData of [true, false]) {
  test(`${businessData ? 'business data' : 'applications'} reads each required list once on mount`, async () => {
    const calls = [];
    let menuPending = false;
    const get = (name, data = []) => async () => { calls.push(name); return { data: { data, items: [] } }; };
    const { stop } = await replay('pages/SystemAdmin/AppMenuManagement.tsx', 'AppMenuManagement',
      /^use(?:Request)?Effect\([\s\S]*(?:listPlatformForms|adminListUsers|api\.get<)/, {
        businessData, initialFormId: undefined, loadAttempt: 0, api: { get: get('pages') },
        adminListUsers: get('users'), listPlatformForms: get('forms'),
        adminListRoles: get('roles'), adminListApplications: get('applications', [{ id: 3 }]),
        selectedAppId: 0, setApplications: ignore, setSelectedAppId: ignore,
        setMenuSyncing: value => { menuPending = value; },
        unwrapApiList: () => [], setLoading: ignore, setLoadError: error => assert.equal(error, ''),
        setCreatorNames: ignore, setMenuPages: ignore,
      });
    assert.deepEqual(calls.sort(), businessData ? ['forms', 'users'] : ['applications', 'forms', 'pages', 'roles']);
    assert.equal(menuPending, !businessData);
    stop();
  });
}

test('audit pagination shares the mounted directory and can retry a failed lookup', async () => {
  let users = 0, logs = 0, names;
  const ui = {
    directory: {}, requestId: { current: 0 }, page: 1, pageSize: 100,
    appliedFilters: { category: 'all', action: 'all', resource_type: 'all', operation_source: 'all', keyword: '' },
    listAuditLogs: async () => { logs++; return { data: {} }; },
    adminListUsers: async () => {
      if (++users === 1) throw new Error('directory unavailable');
      return { data: { data: [{ id: 7, display_name: '审核员' }] } };
    },
    setUsersById: rows => { names = rows; },
    setLoading: ignore, setLoadFailed: ignore, setAppliedFilters: ignore,
    setLogs: ignore, setTotal: ignore, setSummary: ignore, setPage: ignore, setPageSize: ignore,
  };
  const { stop, query } = await replay('pages/AccountCenter/index.tsx', 'AuditPanel',
    /^const (?:loadDirectory|fetchAuditLogs|auditContinuation) =|^use(?:Request)?Effect\(/, ui, 'fetchAuditLogs');
  assert.equal(logs, 1);
  assert.equal(users, 1);
  assert.equal(names[7], undefined);
  await query(2);
  assert.equal(names[7], '审核员');
  await query(1, 100, { ...ui.appliedFilters, keyword: '导出' });
  assert.equal(users, 2);
  assert.equal(logs, 3);
  stop();
});

test('the active knowledge viewer can open a document when the card index fails', async () => {
  let selected, loaded;
  const calls = [];
  const { stop } = await replay('pages/SystemAdmin/KnowledgeCenter.tsx', 'KnowledgeCenter',
    /^const loadKnowledge =|^use(?:Request)?Effect\([\s\S]*loadKnowledge\(\)/, {
      listKnowledgeDocuments: async () => { calls.push('documents'); return { data: { data: [{ id: 'file' }] } }; },
      listKnowledgeCards: async () => { calls.push('cards'); throw new Error('card index unavailable'); },
      setCards: ignore, setDocuments: ignore,
      setSelectedDocumentId: update => { selected = typeof update === 'function' ? update('') : update; },
      setLibraryLoaded: value => { loaded = value; },
    });
  assert.deepEqual(calls, ['documents', 'cards']);
  assert.equal(selected, 'file');
  assert.equal(loaded, true);
  stop();
});

test('AI settings load once and keep global configuration restricted to administrators', async () => {
  for (const canManageGlobalSettings of [true, false]) {
    const calls = [];
    const { stop } = await replay('pages/AccountCenter/index.tsx', 'AISettingsPanel',
      /^use(?:Request)?Effect\([\s\S]*loadBackendSettings/, {
        canManageGlobalSettings, defaultSettings: {}, savedSettings: {}, form: { setFieldsValue: ignore },
        getAISettings: async () => { calls.push('settings'); return { data: { settings: {} } }; },
        getAIAgentRegistry: async () => { calls.push('registry'); return { data: { data: {} } }; },
        normalizeAISettings: settings => settings, saveLocalAISettings: ignore, setRuntimeStatus: ignore,
        setPersistedSettings: ignore, setLoaded: ignore, setDirty: ignore, setRegistryLoaded: ignore,
        setLoadError: assert.fail, setRegistryLoadError: assert.fail,
      });
    assert.deepEqual(calls, canManageGlobalSettings ? ['settings', 'registry'] : ['registry']);
    stop();
  }
});

test('reopening audit issues one read at the committed page and ignores unsubmitted input', async () => {
  const requests = [];
  const filters = { category: 'auth', action: 'all', resource_type: 'all', operation_source: 'all', keyword: '登录' };
  const ui = {
    directory: {}, requestId: { current: 0 }, page: 3, pageSize: 25, appliedFilters: filters,
    filters: { ...filters, keyword: '未提交' },
    listAuditLogs: async params => { requests.push(params); return { data: { page: 3, total: 80, data: [] } }; },
    adminListUsers: async () => ({ data: [] }), setUsersById: ignore, setLoading: ignore, setLoadFailed: ignore,
    setAppliedFilters: ignore, setLogs: ignore, setTotal: ignore, setSummary: ignore, setPage: ignore, setPageSize: ignore,
  };
  const { stop } = await replay('pages/AccountCenter/index.tsx', 'AuditPanel',
    /^const (?:loadDirectory|fetchAuditLogs|auditContinuation) =|^use(?:Request)?Effect\(/, ui);
  assert.equal(requests.length, 1);
  assert.deepEqual({ ...requests[0] }, { page: 3, page_size: 25, group_batches: true, category: 'auth', keyword: '登录' });
  stop();
});

test('audit retry repeats the failed page and filters even after the draft changed', async () => {
  const requests = [];
  let failed;
  const ui = {
    directory: {}, requestId: { current: 0 }, page: 3, pageSize: 25,
    appliedFilters: { category: 'auth', action: 'all', resource_type: 'all', operation_source: 'all', keyword: '登录' },
    filters: { keyword: '新草稿' },
    listAuditLogs: async params => {
      requests.push(params);
      if (requests.length === 1) throw new Error('unavailable');
      return { data: { page: 3, total: 80, data: [] } };
    },
    adminListUsers: async () => ({ data: [] }), setUsersById: ignore, setLoading: ignore, setLoadFailed: value => { failed = value; },
    setAppliedFilters: ignore, setLogs: ignore, setTotal: ignore, setSummary: ignore, setPage: ignore, setPageSize: ignore,
  };
  const { stop, query } = await replay('pages/AccountCenter/index.tsx', 'AuditPanel',
    /^const (?:loadDirectory|fetchAuditLogs|auditContinuation) =|^use(?:Request)?Effect\(/, ui, 'fetchAuditLogs');
  ui.filters.keyword = '尚未提交';
  await query(...failed);
  assert.deepEqual(requests[1], requests[0]);
  assert.equal(requests[1].keyword, '登录');
  assert.equal(failed, false);
  stop();
});

test('audit sequential paging skips a recount and invalidates the cursor on a jump or filter change', async () => {
  const requests = [], totals = [], summaries = [];
  const filters = { category: 'all', action: 'all', resource_type: 'all', operation_source: 'all', keyword: '' };
  const ui = {
    directory: {}, requestId: { current: 0 }, page: 1, pageSize: 25, appliedFilters: filters,
    listAuditLogs: async params => {
      requests.push(params);
      const skip = params.include_summary === false;
      return { data: {
        data: [], total: skip ? null : 900, summary: skip ? null : { category_counts: { auth: 18 } },
        next_cursor: 'after-' + params.page, page: params.page,
      } };
    },
    adminListUsers: async () => ({ data: [] }), setUsersById: ignore,
    setLoading: ignore, setLoadFailed: () => {}, setAppliedFilters: ignore, setLogs: ignore,
    setTotal: total => totals.push(total), setSummary: value => summaries.push(value), setPage: ignore, setPageSize: ignore,
  };
  const { stop, query } = await replay('pages/AccountCenter/index.tsx', 'AuditPanel',
    /^const (?:loadDirectory|fetchAuditLogs|auditContinuation) =|^use(?:Request)?Effect\(/, ui, 'fetchAuditLogs');
  await query(2);
  await query(3);
  assert.deepEqual(totals, [900]);
  assert.equal(summaries.length, 1);
  assert.equal(summaries[0].category_counts.auth, 18);
  await query(8);
  await query(9, 50);
  await query(10, 50, { ...filters, keyword: '导出' });
  await query(1);
  assert.deepEqual(requests.map(q => q.cursor), [undefined, 'after-1', 'after-2', undefined, undefined, undefined, undefined]);
  assert.deepEqual(requests.map(q => q.include_summary === false), [false, true, true, false, false, false, false]);
  assert.equal(totals.length, 5);
  stop();
});
