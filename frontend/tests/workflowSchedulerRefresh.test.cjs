const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

const tick = () => new Promise(setImmediate);
const changeEvent = 'approval-notifications-changed';
function load(file, imports = {}, globals = {}) {
  const exports = {};
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const options = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: options }).outputText, {
    exports, require: key => imports[key] ?? {}, queueMicrotask, URLSearchParams, ...globals,
  });
  return exports;
}

// Run the pages' actual handlers with controlled responses and replay the initial effects.
function mount(name, api, { search = '', memory = new Map() } = {}) {
  const window = Object.assign(new EventTarget(), { setTimeout, clearTimeout });
  const user = { id: 1 };
  let params = new URLSearchParams(search), locationKey = 0;
  const writes = [];
  const navigate = search => { params = new URLSearchParams(search); locationKey++; };
  const setParams = next => { writes.push(next.toString()); navigate(next); };
  const slots = [], props = [], effects = [];
  let cursor, confirm, confirmationOpen = false;
  const element = (_, attributes) => { props.push(attributes); return attributes; };
  const react = {
    createRef: () => ({ current: null }),
    useState(initial) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = initial;
      return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value; }];
    },
    useRef: current => slots[cursor++] ??= { current },
    useMemo(read, deps) {
      const i = cursor++;
      if (!slots[i]?.deps.every((item, k) => Object.is(item, deps[k]))) slots[i] = { deps, value: read() };
      return slots[i].value;
    },
    useCallback(fn, deps) {
      const i = cursor++;
      if (!slots[i]?.deps.every((item, k) => Object.is(item, deps[k]))) slots[i] = { deps, fn };
      return slots[i].fn;
    },
    useEffect(start, deps) {
      const i = cursor++;
      if (slots[i]?.deps.every((item, k) => Object.is(item, deps[k]))) return;
      effects.push(() => { slots[i]?.stop?.(); slots[i] = { deps, stop: start() }; });
    },
  };
  react.useLayoutEffect = react.useEffect;
  const runtime = require('./recordFormRuntime.cjs');
  const formHooks = load('components/RecordDetail/useRecordFormSchema.ts', {
    react,
    '@/hooks/useRequestEffect': load('hooks/useRequestEffect.ts', {
      react, '@/utils/deferEffect': load('utils/deferEffect.ts'),
    }),
    '@/services/api': { getPlatformForm: async id => ({ data: { id, fields: [] } }), ...api },
    '@/utils/recordFormPresentation': load('utils/recordFormPresentation.ts'),
    './RecordFormFields': runtime.formFields,
  }, { window });
  const page = load(`pages/${name}/index.tsx`, {
    '@/components/RecordDetail/useRecordFormSchema': formHooks,
    '@/components/RecordDetail/RecordFormFields': runtime.formFields,
    '@/hooks/useListMemory': { useListMemory(key, initial) {
      const state = react.useState(memory.has(key) ? memory.get(key) : initial);
      react.useLayoutEffect(() => { memory.set(key, state[0]); }, [key, state[0]]);
      return state;
    } },
    react, 'react/jsx-runtime': { jsx: element, jsxs: element },
    antd: {
      message: { useMessage: () => [], success() {} }, Modal: { confirm: options => {
        confirm = options;
        confirmationOpen = true;
        return { destroy() { confirmationOpen = false; } };
      } },
      Form: { useForm: () => [] }, Input: {}, Typography: {}, Empty: {},
    },
    'react-router-dom': {
      useSearchParams: () => [params, setParams], useNavigate: () => navigate,
      useLocation: () => ({ key: String(locationKey) }),
    },
    '../../stores/authStore': { useAuthStore: () => user },
    '@/components/NotificationCenter': { APPROVAL_NOTIFICATIONS_CHANGED: changeEvent },
    '@/config/navigation': load('config/navigation.ts'),
    '../Workspace/workspaceData': load('pages/Workspace/workspaceData.ts'),
    './fieldDisplay': load('pages/Workflow/fieldDisplay.ts', { '@/utils/formControls': load('utils/formControls.ts') }),
    '@/utils/dateTime': load('utils/dateTime.ts'),
    '@/utils/deferEffect': load('utils/deferEffect.ts'),
    '@/utils/refresh': load('utils/refresh.ts'),
    '@/services/api': api,
  }, { window }).default;
  function render(replay = false) {
    cursor = props.length = effects.length = 0;
    page();
    effects.forEach(start => start());
    if (replay) effects.forEach(start => start());
  }
  render(true);
  return {
    get params() { return params; }, window, render, navigate, writes, user,
    get confirmationOpen() { return confirmationOpen; },
    findAll: predicate => props.filter(predicate),
    find: predicate => props.find(predicate), approve: () => confirm.onOk(),
    unmount: () => slots.forEach(slot => slot?.stop?.()),
  };
}

const row = p => p.className === 'workflow-inbox-row';
const drawer = p => p.className === 'workflow-detail-drawer workflow-approval-drawer mf-canon-form';
const tabs = p => p.className === 'workflow-approval-tabs';
const tabCounts = page => Object.fromEntries(page.find(tabs).items.map(item => [item.key, item.label.children[1].children]));
const rowTitles = page => page.findAll(p => p.className === 'workflow-inbox-title').map(p => p.children);

test('all is a local view of every authorized submission, including overlapping categories and prior instances', async () => {
  let calls = 0;
  const shared = {
    form: { id: 1 }, record: { id: 5 },
    created_at: new Date(2026, 8, 14, 9, 5, 42).toISOString(),
    updated_at: new Date(2026, 8, 15, 10, 6, 53).toISOString(),
  };
  const items = [
    { id: 'new', title: '补交', ...shared, views: ['pending', 'initiated'], status: 'pending', can_approve: true, workflow: { id: 9 } },
    { id: 'old', title: '原申请', ...shared, views: ['initiated', 'processed'], status: 'returned', workflow: { id: 8 } },
    { id: 'done', title: '已办', views: ['processed'], status: 'done', workflow: {
      id: 7, approvals: [{ id: 1, action: 'approve', acted_at: '2026-09-15T10:06:53' }],
    } },
    { id: 'other', title: '待办', views: ['pending'], status: 'running', can_approve: false, workflow: { id: 6 } },
  ];
  const page = mount('Workflow', { wfListBusinessItems: async () => { calls++; return { data: { data: { items } } }; } });
  await tick();
  page.render();
  assert.equal(page.find(tabs).activeKey, 'pending');
  assert.deepEqual(rowTitles(page), ['补交', '待办']);
  assert.equal(page.find(row).children[2].children[1], '2026-09-14 09:05');
  page.find(tabs).onChange('all');
  page.render();
  assert.equal(page.params.get('tab'), 'all');
  assert.deepEqual(tabCounts(page), { all: 4, pending: 2, initiated: 2, processed: 2 });
  assert.deepEqual(rowTitles(page), ['补交', '原申请', '已办', '待办']);
  assert.equal(page.find(row).children[2].children[1], '2026-09-15 10:06');
  assert.equal(page.find(row).children[3]['data-tone'], 'info');
  page.find(row).onClick();
  page.render();
  assert.ok(page.find(p => p.children === '通过'));
  page.find(drawer).onClose();
  page.navigate('tab=all&instance_id=7');
  page.render();
  page.render();
  assert.equal(page.find(drawer).title.children[0].children, '已办');
  const timeline = page.find(p => p.title === '审批记录' && p.entries);
  assert.equal(timeline.entries[0].time, '2026-09-15 10:06');
  assert.equal(page.find(p => p.children === '通过'), undefined);
  assert.equal(page.find(tabs).activeKey, 'all');
  page.find(drawer).onClose();
  page.render();
  assert.equal(page.params.toString(), 'tab=all');
  page.navigate('tab=pending&instance_id=7');
  page.render();
  page.render();
  assert.equal(page.find(tabs).activeKey, 'processed');
  await tick();
  assert.equal(calls, 1);
});

test('duplicate IDs count once per view before keyword matching without merging stale fields or permissions', async () => {
  let calls = 0;
  const entry = {
    id: 'record:4:5', title: '轮班申请', summary: '早班', status: 'running', views: ['initiated', 'processed'],
    workflow: { id: 10 }, form: { id: 4 }, record: { id: 5 }, can_approve: false,
  };
  const items = [
    entry, { ...entry },
    { ...entry, summary: '失效快照', views: ['pending', 'initiated'], can_approve: true },
    { ...entry, id: 'workflow:9', workflow: { id: 9 }, summary: '夜班', views: ['processed'] },
    { ...entry, id: 'workflow:8', workflow: { id: 8 }, title: '其他申请', summary: '请假', views: ['pending'] },
  ];
  const page = mount('Workflow', { wfListBusinessItems: async () => { calls++; return { data: { items } }; } });
  page.navigate('tab=all');
  await tick();
  page.render();
  assert.deepEqual(tabCounts(page), { all: 3, pending: 1, initiated: 1, processed: 2 });
  assert.deepEqual(rowTitles(page), ['轮班申请', '轮班申请', '其他申请']);
  const search = value => {
    page.find(p => p['aria-label'] === '搜索申请').onChange({ target: { value } });
    page.render();
  };
  search('轮班');
  assert.deepEqual(tabCounts(page), { all: 2, pending: 0, initiated: 1, processed: 2 });
  assert.equal(page.find(p => p.role === 'status').children.join(''), '匹配 2 条，共 3 条');
  search('失效快照');
  assert.deepEqual(rowTitles(page), []);
  search('早班');
  assert.deepEqual(tabCounts(page), { all: 1, pending: 0, initiated: 1, processed: 1 });
  page.find(tabs).onChange('processed');
  page.render();
  assert.deepEqual(rowTitles(page), ['轮班申请']);
  assert.equal(page.find(p => p.role === 'status').children.join(''), '匹配 1 条，共 2 条');
  page.find(row).onClick();
  page.render();
  assert.equal(page.find(p => p.children === '通过'), undefined);
  assert.equal(calls, 1);
});

test('search and form filters update all counts, expose no matches, and clear within the active view', async () => {
  let calls = 0;
  const items = [
    { id: 'a', title: '申请A', views: ['processed'], status: 'done', form: { id: 2 } },
    { id: 'b', title: '申请B', views: ['processed'], status: 'done', form: { id: 3 } },
    { id: 'c', title: '申请C', views: ['initiated'], status: 'running', form: { id: 2 } },
  ];
  const page = mount('Workflow', { wfListBusinessItems: async () => { calls++; return { data: { items } }; } });
  await tick();
  page.render();
  assert.equal(page.find(p => p.kind === 'empty').title, '暂无待审批');
  page.find(tabs).onChange('processed');
  page.render();
  const form = () => page.find(p => p['aria-label'] === '来源表单');
  const search = () => page.find(p => p['aria-label'] === '搜索申请');
  form().onChange(2);
  page.render();
  assert.deepEqual(tabCounts(page), { all: 2, pending: 0, initiated: 1, processed: 1 });
  assert.deepEqual(rowTitles(page), ['申请A']);
  search().onChange({ target: { value: '  申请b ' } });
  page.render();
  assert.equal(page.find(p => p.kind === 'no-match').title, '没有匹配的记录');
  assert.equal(page.find(p => p.role === 'status').children.join(''), '匹配 0 条，共 2 条');
  assert.equal(tabCounts(page).processed, 0);
  let focused = false;
  search().ref.current = { focus() { focused = true; } };
  page.find(p => p.children === '清除筛选').onClick();
  page.render();
  assert.ok(focused);
  assert.equal(form().value, undefined);
  assert.equal(search().value, '');
  assert.equal(page.params.toString(), 'tab=processed');
  assert.deepEqual(rowTitles(page), ['申请A', '申请B']);
  await tick();
  assert.equal(calls, 1);
});

test('ordinary records show saved status in row and detail without a fictitious approval timeline', async () => {
  const forms = [{ id: 1, name: '记录表', approval_configured: false }];
  const item = {
    id: 'record:1:4', title: '普通填报', status: 'draft', form: forms[0], views: ['initiated'], current_node: '未提交',
    fields: [{ field_name: 'quantity', label: '数量', old_value: 0, value: 10 }],
  };
  const page = mount('Workflow', {
    wfListBusinessItems: async () => ({ data: { items: [item], forms } }),
    getPlatformForm: async id => ({ data: { id, fields: [{ field_name: 'quantity', label: '数量', field_type: 'integer' }] } }),
  });
  page.navigate('tab=all');
  await tick();
  page.render();
  assert.equal(page.find(row).children[3].children, '已保存');
  page.find(row).onClick();
  page.render();
  assert.equal(page.find(drawer).title.children[1].children, '已保存');
  assert.ok(page.find(p => p.children === '普通填报，无需审批'));
  assert.equal(page.find(p => p.children === '未提交' || p.children === '通过'), undefined);
  assert.equal(page.find(p => p.className === 'workflow-detail-tabs').items.length, 1);
  await tick();
  page.render();
  const props = page.find(p => p.previousValues && p.formId === 1);
  const { readOnlyForm } = require('./recordFormRuntime.cjs');
  const html = require('react-dom/server').renderToStaticMarkup(require('react').createElement(readOnlyForm.default, props));
  assert.match(html, /aria-label="查看数量变更前的值".*<span>0<\/span>/s);
});

test('source links limit both the list and requested details, then clear on identity change or permission loss', async () => {
  const fromSource = { id: '1', title: '原申请', status: 'done', views: [], form: { id: 2 }, record: { id: 3 }, workflow: { id: 5 } };
  const other = { ...fromSource, title: '异源申请', form: { id: 8 }, workflow: { id: 6 } };
  let denied = false;
  const page = mount('Workflow', {
    wfListBusinessItems: async () => {
      if (denied) throw { response: { status: 403 } };
      return { data: { items: [other, fromSource, { ...fromSource }] } };
    },
  });
  page.navigate('tab=all&source_form_id=2&source_record_id=3&instance_id=6');
  page.render();
  await tick();
  page.render();
  page.render();
  assert.equal(page.find(tabs), undefined);
  assert.deepEqual(rowTitles(page), ['原申请']);
  assert.equal(page.find(drawer).open, false);
  assert.ok(page.find(p => p.type === 'warning'));
  page.navigate('tab=all&source_form_id=2&source_record_id=3&instance_id=5');
  page.render();
  page.render();
  await tick(); // Wait for the selected form's layout before the drawer chooses its width.
  page.render();
  assert.equal(page.find(drawer).open, true);
  assert.equal(page.find(p => p.children === '通过'), undefined);
  denied = true;
  await page.find(p => p.onRefresh).onRefresh();
  page.render();
  assert.equal(page.find(drawer).open, false);
  assert.deepEqual(rowTitles(page), []);
  assert.ok(page.find(p => p.type === 'error'));
  assert.equal(page.find(p => p.kind === 'empty'), undefined);
  denied = false;
  await page.find(p => p.onRefresh).onRefresh();
  page.render();
  assert.deepEqual(rowTitles(page), ['原申请']);
  page.user.id = 3;
  page.render();
  assert.deepEqual(rowTitles(page), []);
  assert.equal(page.find(drawer).open, false);
});

test('return to the same source restores applied controls and row, but not the drawer or another source’s results', async () => {
  const memory = new Map();
  const search = 'tab=all&source_form_id=2&source_record_id=3';
  const form = { id: 2, name: '申请单' };
  const item = { id: 'a', form, title: '轮班', views: [], record: { id: 3 }, workflow: { id: 5 } };
  const items = [item, { ...item, id: 'b', title: '请假', workflow: { id: 6 } },
    { ...item, id: 'c', title: '归档', record: { id: 7 }, workflow: { id: 8 } }];
  const requests = [];
  const api = { wfListBusinessItems: async source => {
    requests.push([source.source_form_id, source.source_record_id]);
    return { data: { forms: [form], items } };
  } };
  const keyword = page => page.find(p => p['aria-label'] === '搜索申请');
  const filter = page => page.find(p => p['aria-label'] === '来源表单');
  const first = mount('Workflow', api, { search, memory });
  await tick();
  first.render();
  keyword(first).onChange({ target: { value: '轮班' } });
  filter(first).onChange(2);
  first.find(row).onClick();
  first.render();
  first.unmount();

  const page = mount('Workflow', api, { search, memory });
  await tick();
  page.render();
  assert.equal(keyword(page).value, '轮班');
  assert.equal(filter(page).value, 2);
  assert.deepEqual(rowTitles(page), ['轮班']);
  assert.equal(page.find(row)['aria-current'], true);
  assert.equal(page.find(drawer).open, false);
  page.navigate(search + '&instance_id=6');
  page.render();
  page.render();
  assert.equal(page.find(drawer).title.children[0].children, '请假');
  page.navigate('tab=all&source_form_id=2&source_record_id=7');
  page.render();
  await tick();
  page.render();
  assert.equal(keyword(page).value, '');
  assert.equal(filter(page).value, undefined);
  assert.deepEqual(rowTitles(page), ['归档']);
  assert.equal(page.find(row)['aria-current'], undefined);
  assert.deepEqual(requests, [[2, 3], [2, 3], [2, 7]]);
  keyword(page).onChange({ target: { value: '归档' } });
  filter(page).onChange(2);
  page.find(row).onClick();
  page.render();
  page.user.id = 3;
  page.render();
  await tick();
  page.render();
  assert.equal(keyword(page).value, '');
  assert.equal(filter(page).value, undefined);
  assert.equal(page.find(row)['aria-current'], undefined);
  assert.equal(page.find(drawer).open, false);
});

test('source details use only the requested record, but any conflicting copy of its ID vetoes approval', async () => {
  const item = {
    id: 'workflow:5', title: '指定来源', status: 'pending', views: ['pending'], can_approve: true,
    form: { id: 2 }, record: { id: 3 }, workflow: { id: 5 },
  };
  const conflict = {
    ...item, record: undefined, can_approve: false, title: '缺少来源', summary: '异源摘要',
    fields: [{ field_name: 'owner', label: '异源字段', value: 9, ui_config: { relation_config: { target_model: 'user' } } }],
  };
  const source = 'tab=all&source_form_id=2&source_record_id=3&instance_id=5';
  for (const [url, items] of [
    ['tab=all&instance_id=5', [item, conflict]],
    [source, [item, conflict]],
    [source, [conflict, item]],
    [source, [{ ...conflict, record: { id: 8 } }, item]],
  ]) {
    let labelRequests = 0;
    const page = mount('Workflow', {
      wfListBusinessItems: async () => ({ data: { items } }),
      getFormReferenceOptions: async () => { labelRequests++; return { data: {} }; },
    });
    page.navigate(url);
    page.render();
    await tick();
    page.render();
    page.render();
    assert.deepEqual(rowTitles(page), ['指定来源']);
    assert.equal(page.find(drawer).title.children[0].children, '指定来源');
    assert.equal(page.find(row).children[4].children[0], '查看详情');
    assert.equal(page.find(p => ['通过', '驳回', '异源字段'].includes(p.children)), undefined);
    assert.equal(labelRequests, 0);
    page.find(drawer).onClose();
    page.find(p => p['aria-label'] === '搜索申请').onChange({ target: { value: '异源摘要' } });
    page.render();
    assert.deepEqual(rowTitles(page), []);
  }
});

test('a source refresh that adds a conflicting copy also invalidates an open confirmation', async () => {
  const item = {
    id: 'workflow:5', title: '指定来源', status: 'pending', views: ['pending'], can_approve: true,
    form: { id: 2 }, record: { id: 3 }, workflow: { id: 5 },
  };
  let items = [item], writes = 0;
  const page = mount('Workflow', {
    wfListBusinessItems: async () => ({ data: { items } }),
    wfApproveOrReject: async () => { writes++; },
  });
  page.navigate('tab=all&source_form_id=2&source_record_id=3&instance_id=5');
  page.render();
  await tick();
  page.render();
  page.render();
  page.find(p => p.children === '通过').onClick();
  assert.equal(page.confirmationOpen, true);
  items = [item, { ...item, record: undefined, can_approve: false }];
  await page.find(p => p.onRefresh).onRefresh();
  page.render();
  assert.equal(page.find(drawer).open, true);
  assert.equal(page.confirmationOpen, false);
  await page.approve();
  assert.equal(writes, 0);
});

test('a denied refresh or changed roles invalidate an approval confirmation opened from all', async () => {
  for (const change of ['denied', 'roles']) {
    let denied = false, writes = 0;
    const item = { id: '1', title: '申请', views: ['pending'], status: 'pending', can_approve: true, workflow: { id: 1 } };
    const page = mount('Workflow', {
      wfListBusinessItems: async () => {
        if (denied) throw { response: { status: 403 } };
        return { data: { items: [item] } };
      },
      wfApproveOrReject: async () => { writes++; },
    });
    page.navigate('tab=all');
    await tick();
    page.render();
    page.find(row).onClick();
    page.render();
    page.find(p => p.children === '通过').onClick();
    assert.equal(page.confirmationOpen, true);
    if (change === 'denied') {
      denied = true;
      await page.find(p => p.onRefresh).onRefresh();
    } else {
      page.user.roles = [{ name: 'reader' }];
    }
    page.render();
    assert.equal(page.confirmationOpen, false);
    assert.equal(page.find(drawer).open, false);
    await page.approve();
    assert.equal(writes, 0);
  }
});

async function pendingApproval() {
  let calls = 0, finish;
  const item = { id: '1', title: '申请', status: 'pending', views: ['pending'], can_approve: true, workflow: { id: 1 } };
  const other = { ...item, id: '2', title: '另一项申请', workflow: { id: 2 }, form: { id: 7 }, record: { id: 8 } };
  const page = mount('Workflow', {
    wfListBusinessItems: async source => {
      calls++;
      if (source) return { data: { items: [other] } };
      if (calls === 1) return { data: { items: [item, other] } };
      return new Promise(resolve => { finish = resolve; });
    },
    wfApproveOrReject: async () => {
      page.window.dispatchEvent(new Event(changeEvent));
      return { data: { status: 'done' } };
    },
  });
  await tick();
  assert.equal(calls, 1);
  page.render();
  page.find(row).onClick();
  page.render();
  page.find(p => p.children === '通过').onClick();
  let closed = false;
  const action = page.approve().then(() => { closed = true; });
  await tick();
  assert.equal(calls, 2);
  assert.equal(closed, false);
  page.render();
  assert.ok(page.find(row));
  return { page, other, complete: async items => { finish({ data: { items } }); await action; } };
}

test('approval waits for the single notification refresh and keeps the inbox visible', async () => {
  const { page, complete } = await pendingApproval();
  await complete([]);
  page.render();
  assert.equal(page.find(row), undefined);
  assert.equal(page.find(drawer).open, false);
});

test('an approval refresh cannot close another selected item in the same inbox', async () => {
  const { page, other, complete } = await pendingApproval();
  page.find(p => row(p) && p.children[0].children[0].children === other.title).onClick();
  page.render();
  await complete([other]);
  page.render();
  assert.equal(page.find(drawer).open, true);
  assert.equal(page.find(drawer).title.children[0].children, other.title);
  assert.deepEqual(page.writes, []);
});

test('a new notification route survives completion of the previous approval', async () => {
  const { page, other, complete } = await pendingApproval();
  page.navigate('tab=pending&instance_id=2');
  page.render();
  await complete([other]);
  page.render();
  page.render();
  assert.deepEqual(page.writes, []);
  assert.equal(page.params.get('instance_id'), '2');
  assert.equal(page.find(drawer).title.children[0].children, other.title);
});

test('a source-scoped workflow that loaded first keeps its detail and route', async () => {
  const { page, other, complete } = await pendingApproval();
  page.navigate('source_form_id=7&source_record_id=8&instance_id=2');
  page.render();
  await tick();
  page.render();
  page.render();
  assert.equal(page.find(drawer).title.children[0].children, other.title);
  await complete([]);
  page.render();
  assert.equal(page.find(drawer).open, true);
  assert.equal(page.find(drawer).title.children[0].children, other.title);
  assert.deepEqual(page.writes, []);
});

test('leaving workflow while its approval refresh is pending never rewrites the URL', async () => {
  const { page, complete } = await pendingApproval();
  page.unmount();
  await complete([]);
  assert.deepEqual(page.writes, []);
});

test('only a complete source filter reloads and superseded items never fetch field labels', async () => {
  let labels = 0;
  const pending = [];
  const page = mount('Workflow', {
    wfListBusinessItems: () => new Promise(resolve => pending.push(resolve)),
    getFormReferenceOptions: async () => { labels++; return { data: {} }; },
  });
  await tick();
  pending[0]({ data: { items: [] } });
  await tick();
  page.params.set('tab', 'processed');
  page.params.set('source_form_id', '1');
  page.render();
  await tick();
  assert.equal(pending.length, 1);
  page.params.set('source_record_id', '2');
  page.render();
  assert.ok(page.find(p => p.role === 'status' && p.children === '正在加载流程记录…'));
  await tick();
  page.params.set('source_record_id', '3');
  page.render();
  await tick();
  assert.equal(pending.length, 3);
  pending[2]({ data: { items: [] } });
  pending[1]({ data: { items: [{ form: { id: 1 }, fields: [{
    field_name: 'owner', value: 1, ui_config: { relation_config: { target_model: 'user' } },
  }] }] } });
  await tick();
  assert.equal(labels, 0);
});

test('scheduled jobs load once, filter locally, and support an explicit refresh', async () => {
  let requests = 0, finish;
  const job = { id: 1, name: '报表', job_type: 'report', is_active: false };
  const page = mount('Scheduler', {
    listScheduledJobs: async () => ++requests === 1 ? { data: { data: [job] } } : new Promise(resolve => { finish = resolve; }),
  });
  await tick();
  page.render();
  page.find(p => p['aria-label'] === '任务状态筛选').onChange('paused');
  page.render();
  await tick();
  assert.equal(requests, 1);
  const refresh = page.find(p => p.onRefresh).onRefresh();
  page.render();
  assert.equal(requests, 2);
  assert.equal(page.find(p => p.onRefresh).busy, true);
  assert.equal(page.find(p => p.dataSource).dataSource[0], job);
  finish({ data: { data: [] } });
  assert.equal(await refresh, true);
});

test('only the open workflow loads published layout and a stale response cannot change the active submission', async () => {
  const pending = [];
  const items = [7, 8].map(id => ({
    id: 'approval-' + id, title: '申请' + id, status: 'done', views: ['processed'],
    workflow: { id }, form: { id, name: '表单' + id }, record: { id: 1 },
    fields: [{ field_name: 'name', value: '提交值' + id }],
  }));
  const page = mount('Workflow', {
    wfListBusinessItems: async () => ({ data: { items } }),
    getPlatformForm: (id, params) => new Promise(resolve => pending.push({ id, params, resolve })),
  }, { search: 'tab=processed' });
  await tick();
  page.render();
  assert.equal(pending.length, 0);
  page.findAll(row)[0].onClick();
  page.render();
  await tick();
  page.findAll(row)[1].onClick();
  page.render();
  await tick();
  assert.deepEqual(pending.map(p => [p.id, p.params.schema, p.params.scope]), [[7, 'published', 'edit'], [8, 'published', 'edit']]);
  const deliver = ({ id, resolve }) => resolve({ data: { data: {
    id, fields: [{ field_name: 'name', label: '字段' + id, field_type: 'string' }],
    config: { formLayout: { version: 2, nodes: [{ id: 'section', kind: 'group' }] } },
  } } });
  deliver(pending[1]);
  await tick();
  page.render();
  const form = () => page.find(p => p.formId && p.previousValues);
  assert.equal(form().record.name, '提交值8');
  assert.equal(form().fields[0].label, '字段8');
  assert.equal(page.find(drawer).width, 720);
  deliver(pending[0]);
  await tick();
  page.render();
  assert.equal(form().formId, 8);
  assert.equal(form().fields[0].label, '字段8');
  page.find(drawer).onClose();
  page.render();
  assert.equal(page.find(drawer).open, false);
  assert.equal(page.find(drawer).width, 720);
  assert.equal(form().record.name, '提交值8');
  page.find(drawer).afterOpenChange(false);
  page.render();
  assert.equal(form(), undefined);
  assert.equal(pending.length, 2);
  page.unmount();
});

test('a failed workflow layout can retry without showing an unrelated form or replacing workflow values', async () => {
  const item = {
    id: 'approval-13', title: '审批单', status: 'pending', views: ['pending'],
    workflow: { id: 13 }, form: { id: 7, name: '单据' }, record: { id: 3 },
    fields: [{ field_name: 'name', value: '初次提交' }],
  };
  let requests = 0;
  const page = mount('Workflow', {
    wfListBusinessItems: async () => ({ data: { items: [item] } }),
    getPlatformForm: async () => ({ data: {
      id: ++requests === 1 ? 99 : 7, fields: [{ field_name: 'name', label: '名称', field_type: 'string' }],
    } }),
  }, { search: 'tab=pending' });
  await tick();
  page.render();
  page.find(row).onClick();
  page.render();
  await tick();
  page.render();
  assert.equal(page.find(p => p.previousValues), undefined);
  const alert = page.find(p => p.message === '详情字段配置加载失败');
  assert.equal(alert.action.children, '重试');
  alert.action.onClick();
  page.render();
  await tick();
  page.render();
  assert.equal(requests, 2);
  assert.equal(page.find(p => p.previousValues).record.name, '初次提交');
  assert.equal(page.find(drawer).width, 560);
  page.unmount();
});

test('object approvals keep their submitted evidence without requesting a business form', async () => {
  let forms = 0;
  const item = {
    id: 'object:7', title: '对象申请', status: 'pending', views: ['pending'], workflow: { id: 7 },
    route_path: '/data-center/objects?object=7', fields: [{ field_name: 'key', label: '依据', value: '对象标签' }],
  };
  const page = mount('Workflow', {
    wfListBusinessItems: async () => ({ data: { items: [item] } }),
    getPlatformForm: () => { forms++; },
  });
  await tick();
  page.render();
  page.find(row).onClick();
  page.render();
  await tick();
  assert.equal(page.find(p => p.className === 'workflow-detail-tabs').items[0].label, '申请依据');
  assert.equal(page.find(p => p.children === '对象标签').children, '对象标签');
  assert.equal(forms, 0);
  page.unmount();
});
