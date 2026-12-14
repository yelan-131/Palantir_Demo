const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const path = require('node:path');
const fs = require('node:fs');
const ts = require('typescript');
const { createMemoryRouter } = require('react-router-dom');

const scripts = new Map();
function load(file, imports) {
  if (!scripts.has(file)) {
    const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
    const src = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
    scripts.set(file, new vm.Script(ts.transpileModule(src, { compilerOptions }).outputText, { filename: file }));
  }
  const exports = {};
  scripts.get(file).runInNewContext({
    exports, require: id => imports[id] ?? {}, window: new EventTarget(), document: new EventTarget(),
  });
  return exports;
}

function mount(api = {}) {
  const slots = [], effects = [], props = [], setters = [];
  let cursor;
  const react = {
    useRef: current => slots[cursor++] ??= { current },
    useState(initial) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial;
      setters[i] ??= value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value; };
      return [slots[i], setters[i]];
    },
    useCallback(fn, deps) {
      const i = cursor++;
      if (!slots[i]?.deps.every((x, k) => x === deps[k])) slots[i] = { deps, fn };
      return slots[i].fn;
    },
    useEffect(start, deps) {
      const i = cursor++;
      if (!slots[i]?.deps.every((x, k) => x === deps[k])) {
        effects.push(() => { slots[i]?.stop?.(); slots[i] = { deps, stop: start() }; });
      }
    },
  };
  const router = createMemoryRouter([{ path: '*' }], { initialEntries: ['/assets?view=data', '/assets?view=connections'] });
  let values;
  const form = {
    getFieldsValue: () => values,
    getFieldValue: key => values[key],
    setFieldValue: (key, value) => { values[key] = value; },
    setFieldsValue: changes => Object.assign(values ??= {}, changes),
    validateFields: async () => values, focusField() {}, scrollToField() {},
  };
  const element = (type, p) => {
    if (p.initialValues && !values) values = { ...p.initialValues };
    props.push(p);
    return { type, props: p };
  };
  const imports = {
    react,
    'react/jsx-runtime': { jsx: element, jsxs: element },
    'react-router-dom': { useNavigate() {}, useLocation: () => router.state.location, useBlocker: fn => router.getBlocker('modal', fn) },
    '@/services/api': api, '@/services/mappedFormSyncApi': api,
    '@/utils/dateTime': { formatServerDateTime: value => value },
    '@/stores/authStore': { useAuthStore: fn => fn({ user: { is_admin: true } }) },
    '@/hooks/useListMemory': { useListMemory: (_, initial) => react.useState(initial) },
    '@/hooks/useRequestEffect': { useRequestEffect: react.useEffect },
    antd: {
      Form: { useForm: () => [form], useWatch: key => values?.[key] },
      Input: {}, message: { success() {}, error() {} }, Typography: {}, Checkbox: {}, Select: {}, Dropdown: {}, Empty: {},
    },
  };
  const src = file => load('pages/DataSource/' + file, imports);
  const { useSourcePreview } = src('useSourcePreview.ts');
  imports['./useDiscardChanges'] = load('hooks/useDiscardChanges.tsx', imports);
  imports['@/hooks/useEditorExit'] = load('hooks/useEditorExit.ts', imports);
  const { useConnectionDialog } = src('useConnectionDialog.ts');
  Object.assign(imports, {
    './useConnectionDialog': { useConnectionDialog }, './useSourcePreview': { useSourcePreview },
    '@/hooks/useDiscardChanges': imports['./useDiscardChanges'], '@/utils/refresh': load('utils/refresh.ts', imports),
  });
  function render(callback) {
    props.length = cursor = 0;
    const result = callback();
    effects.splice(0).forEach(start => start());
    return result;
  }
  return {
    router,
    page(file, options = {}) {
      const Page = src(file).default;
      const refresh = () => render(() => Page({ onClose() {}, ...options }));
      refresh();
      return {
        refresh,
        find: callback => props.find(callback),
        button: text => props.find(p => p.children === text),
        change(patch) {
          form.setFieldsValue(patch);
          props.find(p => p.onValuesChange).onValuesChange(patch);
          refresh();
        },
      };
    },
    unmount: () => slots.forEach(slot => slot?.stop?.()),
    preview: () => render(useSourcePreview),
    modal: (dirty, busy = false, release = () => {}) => render(() => useConnectionDialog(dirty, busy, release)),
  };
}

function requests() {
  const queue = [];
  const source = id => ({ id, name: 'source ' + id });
  const page = mount({
    previewData: (id, limit) => new Promise((resolve, reject) => {
      assert.equal(limit, 50);
      queue.push({
        id, fail: reject,
        reply: (data = { columns: ['value'], rows: [{ value: id }] }) => resolve({ data }),
      });
    }),
  });
  return { queue, open: id => page.preview().show(source(id)), ...page };
}

test('switching previews and retrying never associate a different source with old rows', async () => {
  const page = requests();
  const a = page.open(1);
  page.queue[0].reply();
  await a;
  assert.equal(page.preview().preview.rows[0].value, 1);
  const b = page.open(2);
  assert.equal(page.preview().preview.status, 'loading');
  assert.equal(page.preview().preview.rows, undefined);
  page.queue[1].fail();
  await b;
  const failed = page.preview().preview;
  assert.equal(failed.status, 'failed');
  assert.equal(failed.rows, undefined);
  assert.equal(failed.name, 'source 2');
  const retry = page.preview().show(failed);
  assert.equal(page.queue[2].id, 2);
  page.queue[2].reply([{ value: 2 }]);
  await retry;
  assert.equal(page.preview().preview.columns[0], 'value');
  assert.equal(page.preview().preview.rows[0].value, 2);
});

test('unexpected columns and invalid rows show an error and permit retry', async () => {
  const page = requests();
  for (const [index, bad] of [
    { columns: [{ name: 'id' }], rows: [{ id: 1 }] },
    { columns: ['id'], rows: [null] },
  ].entries()) {
    const pending = page.open(7);
    page.queue[index].reply(bad);
    await pending;
    assert.equal(page.preview().preview.status, 'failed');
  }
  const retry = page.preview().show(page.preview().preview);
  page.queue[2].reply();
  await retry;
  assert.equal(page.preview().preview.rows[0].value, 7);
});

test('late preview successes and failures cannot replace a newer response', async () => {
  const page = requests();
  const stale = page.open(1);
  const staleError = page.open(2);
  const latest = page.open(3);
  page.queue[2].reply();
  await latest;
  page.queue[0].reply();
  page.queue[1].fail();
  await Promise.all([stale, staleError]);
  const result = page.preview().preview;
  assert.equal(result.name, 'source 3');
  assert.equal(result.rows[0].value, 3);
});

test('exit preserves the snapshot until afterClose and does not clear a rapid reopen of the same source', async () => {
  const page = requests();
  const a = page.open(1);
  page.queue[0].reply();
  await a;
  page.preview().close();
  assert.equal(page.preview().preview.open, false);
  assert.equal(page.preview().preview.rows[0].value, 1);
  page.preview().afterClose();
  assert.equal(page.preview().preview, undefined);
  const b = page.open(1);
  page.preview().close();
  const ending = page.preview().afterClose;
  const c = page.open(1);
  ending();
  page.queue[1].reply();
  await b;
  assert.equal(page.preview().preview.status, 'loading');
  page.queue[2].reply([]);
  await c;
  assert.equal(page.preview().preview.rows.length, 0);
  const d = page.open(2);
  page.unmount();
  page.queue[3].reply();
  await d;
  assert.equal(page.preview().preview.status, 'loading');
});

test('discard is explicit, continue keeps the editor, clean exit releases the parent after motion', () => {
  const page = mount();
  let releases = 0;
  const show = dirty => page.modal(dirty, false, () => { releases++; });
  show(true).modalProps.onCancel();
  assert.equal(show(true).confirming, true);
  assert.equal(show(true).modalProps.keyboard, false);
  show(true).discardDialog.props.onContinue();
  assert.equal(show(true).modalProps.open, true);
  show(false).requestClose();
  assert.equal(show(false).confirming, false);
  assert.equal(show(false).modalProps.open, false);
  assert.equal(releases, 0);
  show(false).modalProps.afterClose();
  assert.equal(releases, 1);
});

test('switching assets tabs through browser history waits for an explicit discard', async () => {
  const { router, modal } = mount();
  modal(true);
  await router.navigate(-1);
  modal(true);
  assert.equal(router.state.location.search, '?view=connections');
  modal(true).discardDialog.props.onContinue();
  modal(true);
  assert.equal(router.state.location.search, '?view=connections');
  await router.navigate(-1);
  modal(true);
  modal(true).discardDialog.props.onDiscard();
  await new Promise(setImmediate);
  assert.equal(router.state.location.search, '?view=data');
  router.dispose();
});

test('wizard compares preserved steps to their original values and keeps the final step through exit', async () => {
  const commits = [];
  const savedIds = [];
  const page = mount({
    updateDataSource: async (id, payload) => {
      commits.push([id, JSON.parse(payload.connection_config)]);
      return { data: { id } };
    },
  }).page('ConnectionWizard.tsx', {
    source: { id: 4, name: 'Line', config: { selected_tables: ['table1'], sensitivity: 'restricted', sync_scope: ['metadata', 'sample'] } },
    onSaved: id => savedIds.push(id),
  });
  const dialog = () => page.find(p => p.onContinue);
  const modal = () => page.find(p => p.afterClose);
  page.change({ name: 'Updated' });
  modal().onCancel();
  page.refresh();
  assert.equal(dialog().open, true);
  dialog().onContinue();
  page.change({ name: 'Line' });
  await page.button('下一步').onClick();
  page.refresh();
  await page.button('下一步').onClick();
  page.refresh();
  page.change({ business_domain: '设备' });
  await page.button('保存修改').onClick();
  page.refresh();
  assert.equal(commits[0][0], 4);
  assert.deepEqual(commits[0][1].selected_tables, ['table1']);
  assert.deepEqual(commits[0][1].sync_scope, ['metadata']);
  assert.equal(commits[0][1].business_domain, '设备');
  assert.deepEqual(savedIds, [4]);
  assert.equal(modal().open, false);
  assert.equal(page.find(p => p.current != null).current, 2);
});

test('a reverted wizard field needs no discard prompt', () => {
  const page = mount().page('ConnectionWizard.tsx');
  page.change({ name: 'Updated' });
  page.change({ name: '' });
  page.button('取消').onClick();
  page.refresh();
  assert.equal(page.find(p => p.afterClose).open, false);
});

test('malformed connection lists are errors, not empty results, and preserve the last valid page', async () => {
  let data = {};
  const page = mount({ listDataSources: async () => ({ data }) }).page('index.tsx');
  await new Promise(setImmediate);
  page.refresh();
  const retry = () => page.find(p => p.action && p.type === 'error');
  assert.ok(retry());
  data = Array.from({ length: 15 }, (_, id) => ({ id }));
  page.button('重试').onClick();
  await new Promise(setImmediate);
  page.refresh();
  const list = () => page.find(p => p.rowKey === 'id');
  list().pagination.onChange(2);
  page.refresh();
  data = {};
  assert.equal(await page.find(p => p.onRefresh).onRefresh(), false);
  page.refresh();
  assert.equal(list().pagination.current, 2);
  assert.equal(list().dataSource.length, 15);
});

test('refresh retains current page until the newest data arrives and clears the list if access is denied', async () => {
  const reads = [];
  const page = mount({
    listDataSources: () => new Promise((resolve, reject) => reads.push({ resolve, reject })),
  }).page('index.tsx');
  const list = () => page.find(p => p.rowKey === 'id');
  const control = () => page.find(p => p.onRefresh);
  reads[0].resolve({ data: Array.from({ length: 15 }, (_, id) => ({ id })) });
  await new Promise(setImmediate);
  page.refresh();
  list().pagination.onChange(2);
  page.refresh();
  const stale = control().onRefresh();
  const latest = control().onRefresh();
  page.refresh();
  assert.equal(control().busy, true);
  assert.equal(list().pagination.current, 2);
  assert.equal(list().dataSource.length, 15);
  reads[2].resolve({ data: [{ id: 9 }] });
  assert.equal(await latest, true);
  reads[1].resolve({ data: [] });
  assert.equal(await stale, false);
  page.refresh();
  assert.equal(list().pagination.current, 1);
  assert.equal(list().dataSource[0].id, 9);
  const retry = control().onRefresh();
  reads[3].reject({ response: { status: 503 } });
  assert.equal(await retry, false);
  page.refresh();
  assert.equal(list().dataSource[0].id, 9);
  const denied = control().onRefresh();
  reads[4].reject({ response: { status: 403 } });
  await denied;
  page.refresh();
  assert.equal(list(), undefined);
});

test('preloaded sync bindings are clean, typing a run key requires confirmation and dismissal waits for exit', async () => {
  const response = data => async () => ({ data: { data } });
  const binding = { id: 2, entity_name: 'lines', object_code: 'machine', form_id: 9 };
  const api = {
    getDataSourceMetadata: response([]), getDataSourceSyncStatus: response({}),
    listSemanticOntologyMappings: response([]), listSemanticOntologyObjects: response([]),
    listPlatformForms: response([]), listMappedFormSyncBindings: response([binding]),
    listMappedFormSyncRuns: response([]),
  };
  let releases = 0;
  const page = mount(api).page('MappedFormSyncDialog.tsx', {
    sourceId: 3, sourceName: 'Demo', onClose: () => releases++,
  });
  await new Promise(setImmediate);
  page.refresh();
  page.refresh();
  const modal = () => page.find(p => p.afterClose);
  const dialog = () => page.find(p => p.onContinue);
  page.change({ source_key: 'x' });
  page.refresh();
  page.button('关闭').onClick();
  page.refresh();
  assert.equal(dialog().open, true);
  dialog().onContinue();
  page.change({ source_key: '' });
  page.refresh();
  modal().onCancel();
  page.refresh();
  assert.equal(modal().open, false);
  assert.equal(releases, 0);
  modal().afterClose();
  assert.equal(releases, 1);
});

async function openExistingSource(type, detail) {
  const record = { id: 7, name: 'Source', source_type: type };
  const page = mount({
    listDataSources: async () => ({ data: [record] }),
    getDataSource: async id => ({ data: detail }),
  }).page('index.tsx');
  await new Promise(setImmediate);
  page.refresh();
  const list = page.find(p => p.rowKey === 'id');
  list.columns.find(column => column.key === 'actions').render(null, list.dataSource[0]);
  page.button('编辑').onClick();
  await new Promise(setImmediate);
  page.refresh();
  return page.find(p => p.onSaved);
}

test('editing a source cannot fall back to an empty, malformed, mock or unrelated configuration', async () => {
  const valid = { id: 7, connection_config: JSON.stringify({ host: 'example.test', database: 'line', username: 'demo' }) };
  for (const detail of [
    undefined, {}, { id: 7 }, { ...valid, source: 'fallback' }, { ...valid, id: 8 },
    ...[null, '', '{', 'null', '[]', '{}', '{"host":"example.test"}'].map(connection_config => ({ id: 7, connection_config })),
  ]) {
    assert.equal(await openExistingSource('postgresql', detail), undefined);
  }
  assert.equal(await openExistingSource('api', { id: 7, connection_config: '{}' }), undefined);
});

test('existing PostgreSQL and API source details reach the correct editor with the persisted configuration', async () => {
  for (const [type, config] of [
    ['postgresql', { host: 'example.test', database: 'line', username: 'demo', selected_tables: ['line'] }],
    ['api', { url: 'https://example.test/options' }],
    ['rest_api', { endpoint: 'https://example.test/options' }],
    ['rest_api', { base_url: 'https://example.test/options' }],
  ]) {
    const editor = await openExistingSource(type, {
      id: 7, name: 'Current', schedule: '每日', source_type: type, connection_config: JSON.stringify(config),
    });
    assert.equal(editor.source.id, 7);
    assert.equal(editor.source.name, 'Current');
    assert.equal(editor.source.schedule, '每日');
    assert.deepEqual(JSON.parse(JSON.stringify(editor.source.config)), config);
  }
});
