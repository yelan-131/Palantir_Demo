const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');
const { createMemoryRouter } = require('react-router-dom');

const tick = () => new Promise(setImmediate);
const response = data => ({ data: { data, total: data.length } });
const failed = status => ({ response: { status } });
const row = { id: 7, request_no: 'RQ-7', title: '新增轴承', part_no: 'P-7', status: 'draft', can_edit: true, can_submit: true };
const job = { id: 4, name: '月报', job_type: 'report', cron: '0 7 1 * *', is_active: false };

const scripts = new Map();
function load(file, imports) {
  if (!scripts.has(file)) {
    const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
    const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
    scripts.set(file, new vm.Script(ts.transpileModule(source, { compilerOptions }).outputText, { filename: file }));
  }
  const exports = {};
  scripts.get(file).runInNewContext({
    exports, require: name => imports[name] ?? {}, URLSearchParams, queueMicrotask,
    window: new EventTarget(), document: new EventTarget(),
    requestAnimationFrame: callback => callback(), cancelAnimationFrame() {},
  });
  return exports;
}

// Exercise the page callbacks and shared discard hook. Ant portals and real focus are checked in the browser.
function mount(name, api = {}, search = '') {
  const pathname = name === 'Scheduler' ? '/scheduler' : '/program/material-application';
  const router = createMemoryRouter([{ path: '*' }], {
    initialEntries: [name === 'Scheduler' ? '/' : pathname + '?record_id=8', pathname + (search ? '?' + search : '')],
  });
  const params = () => new URLSearchParams(router.state.location.search);
  let cursor;
  const slots = [], effects = [], props = [], focused = [];
  const form = { submit() {}, focusField: key => focused.push(key), scrollToField: key => focused.push(key[0]) };
  function element(type, attributes) {
    props.push(attributes);
    return typeof type === 'function' ? type(attributes) : attributes;
  }
  const react = {
    useRef: current => slots[cursor++] ??= { current },
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [slots[index], value => {
        slots[index] = typeof value === 'function' ? value(slots[index]) : value;
      }];
    },
    useCallback(fn, deps) {
      const i = cursor++;
      if (!slots[i]?.deps.every((v, k) => v === deps[k])) slots[i] = { deps, fn };
      return slots[i].fn;
    },
    useEffect(start, deps) {
      const i = cursor++;
      if (!slots[i]?.deps.every((v, k) => v === deps[k])) {
        effects.push(() => { slots[i]?.stop?.(); slots[i] = { deps, stop: start() }; });
      }
    },
  };
  const imports = {
    '@/hooks/useListMemory': { useListMemory: (_, initial) => react.useState(initial) },
    react, 'react/jsx-runtime': { jsx: element, jsxs: element },
    antd: {
      message: { useMessage: () => [{ success() {}, info() {} }], success() {}, info() {} }, theme: { useToken: () => ({ token: {} }) },
      Form: { useForm: () => [form] }, Input: {}, Typography: {}, Empty: {},
    },
    'react-router-dom': {
      useNavigate: () => router.navigate,
      useSearchParams: () => [params(), (next, options) => router.navigate('?' + next.toString(), options)],
      useBlocker: predicate => router.getBlocker('editor', predicate),
    },
    axios: { isAxiosError: e => Boolean(e.response) },
    '../../stores/authStore': { useAuthStore: () => api.user ?? { id: 2 } },
    '../../utils/dateTime': { formatServerDateTime: v => v },
    '@/components/AiChatWidget/workspaceReadiness': { useReportWorkspaceReadiness() {} },
    '@/services/api': { listScheduledJobs: async () => response([job]), ...api },
    '../../services/materialApplications': {
      listMaterialApplications: async () => response([row]), getMaterialApplication: async () => response(row),
      materialError: error => '请求失败 ' + error.response.status, ...api,
    },
  };
  imports['@/utils/deferEffect'] = load('utils/deferEffect.ts', imports);
  imports['@/utils/refresh'] = load('utils/refresh.ts', imports);
  imports['@/hooks/useRequestEffect'] = load('hooks/useRequestEffect.ts', imports);
  imports['./useDiscardChanges'] = load('hooks/useDiscardChanges.tsx', imports);
  imports['@/hooks/useEditorExit'] = load('hooks/useEditorExit.ts', imports);
  const renderPage = load('pages/' + name + '/index.tsx', imports).default;
  const find = predicate => props.find(predicate);
  function render() {
    props.length = cursor = effects.length = 0;
    renderPage({});
    effects.forEach(start => start());
  }
  render();
  return {
    find, render, focused, flush: async () => { await tick(); render(); },
    text: text => find(p => p.children === text),
    guard: () => find(p => p.onContinue),
    table: () => find(p => p.dataSource),
    drawer: () => find(p => p.onRequestClose),
    refresh: () => find(p => p.onRefresh),
    form: () => find(p => p.initialValues),
    modal: () => find(p => p.onOk),
    params, router,
  };
}

test('task editor compares actual field values, reveals invalid JSON and blocks dismissal while confirming', async () => {
  const page = mount('Scheduler');
  await page.flush();
  page.text('新建任务').onClick();
  page.render();
  const initial = page.form().initialValues;
  const rule = page.find(p => p.name === 'config').rules[0];
  await assert.rejects(rule.validator(null, '[]'), /JSON 对象/);
  const advanced = () => page.find(p => p['aria-controls'] === 'scheduler-advanced');
  assert.equal(advanced()['aria-expanded'], false);
  page.form().onFinishFailed({ errorFields: [{ name: ['config'], errors: ['JSON 错误'] }] });
  page.render();
  assert.equal(advanced()['aria-expanded'], true);
  assert.deepEqual(page.focused, ['config']);
  page.form().onValuesChange({}, { ...initial, is_active: false });
  page.render();
  page.modal().onCancel();
  page.render();
  assert.equal(page.guard().open, true);
  assert.equal(page.modal().keyboard, false);
  assert.equal(page.modal().maskClosable, false);
  page.guard().onContinue();
  page.render();
  page.form().onValuesChange({}, initial);
  page.render();
  page.modal().onCancel();
  page.render();
  assert.equal(page.modal().open, false);
});

test('task filters reset locally, existing jobs retain paused state and a failed save can be retried', async () => {
  const writes = [];
  const page = mount('Scheduler', {
    updateScheduledJob: async (id, payload) => {
      writes.push([id, payload]);
      if (writes.length === 1) throw failed(503);
      return response(job);
    },
  });
  await page.flush();
  page.find(p => p['aria-label'] === '任务状态筛选').onChange('active');
  page.render();
  assert.equal(page.table().locale.emptyText.kind, 'no-match');
  page.table().locale.emptyText.action.onClick();
  page.render();
  assert.equal(page.table().dataSource[0], job);
  page.table().columns.find(c => c.key === 'actions').render(null, job);
  assert.ok(page.text('记录触发'));
  page.text('编辑').onClick();
  page.render();
  const values = { ...page.form().initialValues, config: '{"mode":"daily"}' };
  await page.form().onFinish(values);
  page.render();
  assert.equal(page.modal().open, true);
  assert.match(page.modal().footer(null).children[0].message, /保存任务失败/);
  await page.form().onFinish(values);
  page.render();
  assert.equal(page.modal().open, false);
  assert.equal(writes.length, 2);
  assert.equal(writes[1][0], job.id);
  assert.equal(writes[1][1].is_active, false);
  assert.equal(writes[1][1].config.mode, 'daily');
});

for (const status of [403, 409]) {
  test('task write ' + status + ' prevents stale resubmission, including after a list reload', async () => {
    let reads = 0, writes = 0, finish;
    const page = mount('Scheduler', {
      listScheduledJobs: async () => ++reads === 1 ? response([job]) : new Promise((resolve, reject) => {
        finish = () => status === 403 ? reject(failed(403)) : resolve(response([{ ...job }]));
      }),
      updateScheduledJob: async () => { writes++; throw failed(status); },
    });
    await page.flush();
    page.table().columns.find(c => c.key === 'actions').render(null, job);
    page.text('编辑').onClick();
    page.render();
    const values = { ...page.form().initialValues, name: '未保存的任务名称' };
    page.form().onValuesChange({}, values);
    page.render();
    const submit = page.form().onFinish;
    await submit(values);
    await submit(values);
    page.render();
    assert.equal(reads, 2);
    assert.equal(page.modal().open, true);
    assert.match(page.modal().footer(null).children[0].message, /取消.*刷新/);
    assert.equal(page.modal().okButtonProps.disabled, true);
    finish();
    await page.flush();
    assert.equal(page.table().dataSource.length, status === 403 ? 0 : 1);
    assert.equal(page.modal().okButtonProps.disabled, true);
    await page.form().onFinish(values);
    assert.equal(writes, 1);
    page.modal().onCancel();
    page.render();
    assert.equal(page.guard().open, true);
    page.guard().onContinue();
    page.render();
    assert.equal(page.modal().open, true);
    assert.equal(page.modal().okButtonProps.disabled, true);
  });
}

test('material refresh keeps results only on transient failure within the same query', async () => {
  const requests = [];
  const page = mount('MaterialApplications', {
    listMaterialApplications: query => new Promise((resolve, reject) => requests.push({ query, resolve, reject })),
  });
  await tick();
  requests[0].resolve(response([row]));
  await page.flush();
  const stale = page.refresh().onRefresh();
  page.render();
  assert.equal(page.refresh().busy, true);
  assert.equal(page.table().dataSource[0], row);
  requests[1].reject(failed(503));
  assert.equal(await stale, false);
  page.render();
  assert.equal(page.table().dataSource[0], row);
  const previous = page.refresh().onRefresh();
  page.find(p => p['aria-label'] === '申请状态').onChange('rejected');
  page.render();
  assert.equal(page.table().dataSource.length, 0);
  await tick();
  requests[3].resolve(response([]));
  requests[2].resolve(response([row]));
  assert.equal(await previous, false);
  await page.flush();
  assert.equal(page.table().locale.emptyText.kind, 'no-match');
  page.table().locale.emptyText.action.onClick();
  page.render();
  await tick();
  assert.equal(requests[4].query.status, '');
  requests[4].resolve(response([row]));
  await page.flush();
  const denied = page.refresh().onRefresh();
  requests[5].reject(failed(403));
  assert.equal(await denied, false);
  page.render();
  assert.equal(page.table().dataSource.length, 0);
  assert.equal(page.table().locale.emptyText.kind, 'error');
});

test('an older task save cannot reload or replace another account’s results', async () => {
  const user = { id: 2, tenant_id: 8 };
  const other = { ...job, id: 5, name: '另一任务' };
  let complete, calls = 0;
  const page = mount('Scheduler', {
    user,
    listScheduledJobs: async () => { calls++; return response([user.id === 2 ? job : other]); },
    createScheduledJob: () => new Promise(resolve => { complete = resolve; }),
  });
  await page.flush();
  page.text('新建任务').onClick();
  page.render();
  const save = page.form().onFinish({ ...page.form().initialValues, name: '原账号任务' });
  user.id = 3;
  page.render();
  assert.equal(page.table().dataSource.length, 0);
  await page.flush();
  complete(response(job));
  await save;
  await page.flush();
  assert.equal(calls, 2);
  assert.equal(page.table().dataSource[0], other);
});

test('material refresh waits for the detail and never confirms partial success', async () => {
  let finish, calls = 0;
  const page = mount('MaterialApplications', {
    getMaterialApplication: async () => ++calls === 1 ? response(row) : new Promise((_, reject) => { finish = reject; }),
  }, 'record_id=7');
  await page.flush();
  let settled = false;
  const refresh = page.refresh().onRefresh().then(result => { settled = true; return result; });
  await page.flush();
  assert.equal(page.refresh().busy, true);
  assert.equal(settled, false);
  finish(failed(503));
  assert.equal(await refresh, false);
  page.render();
  assert.equal(page.refresh().busy, false);
  assert.equal(page.table().dataSource[0], row);
  assert.equal(page.drawer().open, true);
  assert.ok(page.text('修改申请'));
});

test('new application uses the drawer, protects changes on cancel and mask, and restores a clean exit', async () => {
  const page = mount('MaterialApplications');
  await page.flush();
  page.text('登记申请').onClick();
  page.render();
  assert.equal(page.drawer().open, true);
  assert.equal(page.modal().open, false);
  const initial = page.form().initialValues;
  page.form().onValuesChange({}, { ...initial, title: '测试申请' });
  page.render();
  assert.equal(page.drawer().onRequestClose(), false);
  page.render();
  assert.equal(page.guard().open, true);
  assert.equal(page.drawer().keyboard, false);
  assert.equal(page.drawer().maskClosable, false);
  page.guard().onContinue();
  page.render();
  page.text('取消').onClick();
  page.render();
  assert.equal(page.guard().open, true);
  page.guard().onContinue();
  page.render();
  page.form().onValuesChange({}, initial);
  page.render();
  page.drawer().onRequestClose();
  page.render();
  assert.equal(page.drawer().open, false);
  assert.equal(page.guard().open, false);
});

test('editing keeps the same record and prevents replay after a status conflict', async () => {
  const writes = [];
  const page = mount('MaterialApplications', {
    getMaterialApplication: async () => response(writes.length ? { ...row, status: 'pending', can_edit: false, can_submit: false } : row),
    editMaterialApplication: async (id, payload) => { writes.push({ id, payload }); throw failed(409); },
  }, 'record_id=7');
  await page.flush();
  page.text('修改申请').onClick();
  page.render();
  const values = { ...page.form().initialValues, title: ' 改名 ' };
  page.form().onValuesChange({}, values);
  page.render();
  await page.form().onFinish(values);
  await page.flush();
  assert.equal(writes[0].id, row.id);
  assert.equal(writes[0].payload.expected_status, row.status);
  assert.equal(writes[0].payload.title, '改名');
  assert.equal(page.text('保存草稿').disabled, true);
  await page.form().onFinish(values);
  assert.equal(writes.length, 1);
  page.drawer().onRequestClose();
  page.render();
  page.guard().onDiscard();
  page.render();
  assert.equal(page.drawer().open, true);
  assert.equal(page.params().get('record_id'), '7');
  assert.equal(page.text('修改申请'), undefined);
});

test('approval remains a separate decision, guards the comment and preserves approval preconditions', async () => {
  const pending = { ...row, status: 'pending', can_edit: false, can_submit: false, can_approve: true, workflow_id: 58, current_step: 0 };
  let write;
  const page = mount('MaterialApplications', {
    getMaterialApplication: async () => response(pending),
    actOnMaterialApplication: async (...args) => { write = args; return response({ ...pending, status: 'rejected' }); },
  }, 'record_id=7');
  await page.flush();
  assert.equal(page.text('修改申请'), undefined);
  page.text('驳回申请').onClick();
  page.render();
  assert.equal(page.modal().open, true);
  assert.equal(page.drawer().keyboard, false);
  const approval = () => page.find(p => p.name === 'material-approval');
  const values = { comment: ' 修正标题 ' };
  approval().onValuesChange({}, values);
  page.render();
  page.modal().onCancel();
  page.render();
  assert.equal(write, undefined);
  page.guard().onContinue();
  page.render();
  await approval().onFinish(values);
  assert.deepEqual(JSON.parse(JSON.stringify(write)), [7, 'reject', {
    comment: '修正标题', expected_status: 'pending', expected_workflow_id: 58, expected_step: 0,
  }]);
});

test('closing before detail arrives releases the refresh button and ignores stale response', async () => {
  let finish;
  const page = mount('MaterialApplications', {
    getMaterialApplication: () => new Promise(resolve => { finish = resolve; }),
  }, 'record_id=7');
  await page.flush();
  assert.equal(page.refresh().busy, true);
  page.drawer().onClose();
  page.render();
  await page.flush();
  assert.equal(page.refresh().busy, false);
  finish(response(row));
  await page.flush();
  assert.equal(page.drawer().open, false);
  assert.equal(page.text('修改申请'), undefined);
});

test('an in-flight row update and list refresh lock editing, and a stale or denied editor cannot submit', async () => {
  let calls = 0, writes = 0, finishToggle;
  const waiting = [];
  const page = mount('Scheduler', {
    listScheduledJobs: async () => ++calls === 1 ? response([job]) : new Promise((resolve, reject) => waiting.push({ resolve, reject })),
    updateScheduledJob: () => { writes++; return new Promise(resolve => { finishToggle = resolve; }); },
  });
  const actions = () => page.table().columns.find(c => c.key === 'actions').render(null, page.table().dataSource[0]);
  await page.flush();
  actions();
  page.text('启用').onClick();
  page.render();
  actions();
  assert.equal(page.text('编辑').disabled, true);
  finishToggle(response(job));
  await page.flush();
  actions();
  assert.equal(page.text('编辑').disabled, true);
  page.text('编辑').onClick();
  page.render();
  assert.equal(page.modal(), undefined);
  waiting[0].resolve(response([{ ...job, is_active: true }]));
  await page.flush();
  actions();
  page.text('编辑').onClick();
  page.render();
  const original = page.form().initialValues;
  assert.equal(original.is_active, true);
  const refresh = page.refresh().onRefresh();
  page.render();
  assert.equal(page.modal().okButtonProps.disabled, true);
  waiting[1].resolve(response([job]));
  await refresh;
  page.render();
  assert.equal(page.modal().okButtonProps.disabled, true);
  await page.form().onFinish(original);
  const denied = page.refresh().onRefresh();
  waiting[2].reject(failed(403));
  await denied;
  page.render();
  assert.equal(page.table().dataSource.length, 0);
  assert.equal(page.form().disabled, true);
  await page.form().onFinish(original);
  assert.equal(writes, 1);
});

for (const status of [403, 409]) {
  test('material write ' + status + ' invalidates detail even when the next read fails transiently', async () => {
    let calls = 0;
    const page = mount('MaterialApplications', {
      getMaterialApplication: async () => {
        if (++calls === 2) throw failed(503);
        return response(row);
      },
      editMaterialApplication: async () => { throw failed(status); },
    }, 'record_id=7');
    await page.flush();
    page.text('修改申请').onClick();
    page.render();
    const values = { ...page.form().initialValues, title: '新标题' };
    page.form().onValuesChange({}, values);
    page.render();
    await page.form().onFinish(values);
    await page.flush();
    assert.equal(page.text('保存草稿').disabled, true);
    page.drawer().onRequestClose();
    page.render();
    page.guard().onDiscard();
    page.render();
    assert.equal(page.text('修改申请'), undefined);
    assert.equal(page.text('提交审批'), undefined);
    page.find(p => p.message === '请求失败 503').action.onClick();
    await page.flush();
    assert.ok(page.text('修改申请'));
  });
}

test('task history stays blocked until the user discards the changed form', async () => {
  const page = mount('Scheduler');
  await page.flush();
  page.text('新建任务').onClick();
  page.render();
  page.form().onValuesChange({}, { ...page.form().initialValues, name: '未保存' });
  page.render();
  await page.router.navigate(-1);
  page.render();
  page.render();
  assert.equal(page.router.state.location.pathname, '/scheduler');
  assert.equal(page.guard().open, true);
  page.guard().onContinue();
  page.render();
  assert.equal(page.router.state.blockers.get('editor').state, 'unblocked');
  await page.router.navigate(-1);
  page.render();
  page.render();
  page.guard().onDiscard();
  await tick();
  assert.equal(page.router.state.location.pathname, '/');
});

for (const approval of [false, true]) {
  test('material history preserves ' + (approval ? 'approval comments' : 'drafts') + ' until discard, then reads only the requested record', async () => {
    const reads = [];
    const page = mount('MaterialApplications', {
      getMaterialApplication: async id => {
        reads.push(id);
        return response({ ...row, id, can_approve: approval, status: approval ? 'pending' : 'draft' });
      },
    }, 'recordId=7');
    await page.flush();
    page.text(approval ? '驳回申请' : '修改申请').onClick();
    page.render();
    const form = () => approval ? page.find(p => p.name === 'material-approval') : page.form();
    form().onValuesChange({}, approval ? { comment: '需补充' } : { ...form().initialValues, title: '新标题' });
    page.render();
    await page.router.navigate(-1);
    page.render();
    page.render();
    assert.equal(page.params().get('recordId'), '7');
    assert.equal(page.guard().open, true);
    page.guard().onContinue();
    await page.flush();
    assert.equal(page.guard().open, false);
    assert.ok(form());
    assert.deepEqual(reads, [7]);
    await page.router.navigate('?record_id=9');
    page.render();
    page.render();
    page.guard().onDiscard();
    await page.flush();
    await page.flush();
    assert.equal(page.params().get('record_id'), '9');
    assert.equal(page.guard().open, false);
    assert.deepEqual(reads, [7, 9]);
  });
}

test('saving blocks external selection while a successful create can open its own detail', async () => {
  let complete;
  const reads = [];
  const page = mount('MaterialApplications', {
    getMaterialApplication: async id => { reads.push(id); return response({ ...row, id }); },
    createMaterialApplication: () => new Promise(resolve => { complete = resolve; }),
  });
  await page.flush();
  page.text('登记申请').onClick();
  page.render();
  const values = { part_no: 'P-7', title: '测试' };
  page.form().onValuesChange({}, values);
  page.render();
  const save = page.form().onFinish(values);
  page.render();
  await page.router.navigate('?record_id=9');
  page.render();
  page.render();
  assert.equal(page.params().has('record_id'), false);
  assert.equal(page.guard().open, false);
  complete(response(row));
  await save;
  await page.flush();
  await page.flush();
  assert.equal(page.params().get('record_id'), '7');
  assert.deepEqual(reads, [7]);
  assert.equal(page.guard().open, false);
});
