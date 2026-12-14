const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

const tick = () => new Promise(setImmediate);
const compiled = new Map();
function load(file, imports = {}) {
  if (!compiled.has(file)) {
    const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
    const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
    compiled.set(file, new vm.Script(ts.transpileModule(source, { compilerOptions }).outputText));
  }
  const exports = {};
  compiled.get(file).runInNewContext({
    exports, require: key => imports[key] ?? {}, queueMicrotask, URLSearchParams, AbortController,
  });
  return exports;
}

// Keep request completion under test control, including requests the UI already cancelled.
function endpoint() {
  const calls = [];
  const read = (...args) => new Promise((resolve, reject) => calls.push({
    args, reply: data => resolve({ data: { data } }), fail: status => reject({ response: { status } }),
  }));
  return Object.assign(read, { calls, last: () => calls.at(-1) });
}

// Exercise the production JSX callbacks, effect cleanup, request deferral and keyed panel remounts.
function mount(file, api, query = '') {
  const props = [], effects = [];
  const user = { id: 1, tenant_id: 1 };
  const options = { form: { id: 12 }, open: true, busy: false, hasUnsavedChanges: false, isAdmin: false };
  let params = new URLSearchParams(query), slots = [], cursor, panelKey;
  const same = (i, deps) => slots[i]?.deps.every((item, k) => Object.is(item, deps[k]));
  const react = {
    useState(initial) {
      const i = cursor++, state = slots;
      if (!(i in state)) state[i] = initial;
      return [state[i], next => { state[i] = typeof next === 'function' ? next(state[i]) : next; }];
    },
    useRef: current => slots[cursor++] ??= { current },
    useCallback(fn, deps) {
      const i = cursor++;
      if (!same(i, deps)) slots[i] = { fn, deps };
      return slots[i].fn;
    },
    useEffect(start, deps) {
      const i = cursor++;
      if (same(i, deps)) return;
      effects.push(() => { slots[i]?.stop?.(); slots[i] = { deps, stop: start() }; });
    },
  };
  react.useLayoutEffect = react.useEffect;
  const element = (type, attributes, key) => {
    props.push(attributes);
    return { type, props: attributes, key };
  };
  const Page = load(file, {
    '@/hooks/useListMemory': { useListMemory: (_, initial) => react.useState(initial) },
    react, 'react/jsx-runtime': { jsx: element, jsxs: element },
    antd: { Input: {}, Empty: {}, Typography: {} },
    'react-router-dom': { useSearchParams: () => [params, next => { params = next; }] },
    '@/hooks/useRequestEffect': load('hooks/useRequestEffect.ts', { react, '@/utils/deferEffect': load('utils/deferEffect.ts') }),
    '@/utils/refresh': load('utils/refresh.ts'), '@/stores/authStore': { useAuthStore: select => select({ user }) },
    '../../utils/dateTime': { formatServerDateTime: value => value },
    './versionUtils': load('pages/FormSettings/versionUtils.ts'),
    './analysisModel': load('pages/DataCenterWorkspace/analysisModel.ts', { '../../services/objectRuntime': api }),
    '@/services/api': api, '../../services/objectRuntime': api,
  }).default;
  function render() {
    cursor = props.length = effects.length = 0;
    const root = Page(options);
    if (typeof root.type === 'function') {
      if (root.key !== panelKey) {
        slots.forEach(slot => slot?.stop?.());
        slots = [];
        panelKey = root.key;
      }
      root.type(root.props);
    }
    effects.forEach(start => start());
  }
  render();
  return {
    user, options, render, find: match => props.find(match),
    refresh: () => props.find(p => p.onRefresh),
    rows: () => props.find(p => p.dataSource)?.dataSource,
    versions: () => props.filter(p => p.className?.startsWith('vm-record ')),
    settle: async () => { await tick(); render(); },
  };
}

const model = { id: 6, version: 2, name: '工单', status: 'published', record_bound: true, fields: [] };
const list = key => ({ items: [{ key, values: {} }], total: 1 });
async function objects(query) {
  const catalog = endpoint(), records = endpoint(), detail = endpoint();
  const page = mount('pages/DataCenterWorkspace/ObjectBrowser.tsx', {
    loadObjectTypes: catalog, listObjectRecords: records, readObjectRecord: detail, readObjectInstance: detail,
    objectTypeId: item => item.id, objectRuntimeError: (_, fallback) => fallback,
  }, query);
  await tick();
  catalog.last().reply([model]);
  await tick();
  if (query) detail.last().reply({ key: 'A', values: { amount: 8 }, relations: [] });
  else records.last().reply(list('A'));
  await page.settle();
  return { page, catalog, records, detail };
}

test('object refresh keeps rows and stays busy until both the catalog and records finish', async () => {
  const { page, catalog, records } = await objects();
  const old = page.rows();
  let completed = false;
  const refresh = page.refresh().onRefresh().then(ok => { completed = true; return ok; });
  page.render();
  assert.equal(page.rows(), old);
  assert.equal(page.refresh().busy, true);
  assert.equal(records.calls.length, 1);
  catalog.last().reply([model]);
  await page.settle();
  assert.equal(records.calls.length, 2);
  assert.equal(page.rows(), old);
  assert.equal(page.refresh().busy, true);
  assert.equal(completed, false);
  records.last().reply(list('B'));
  assert.equal(await refresh, true);
  page.render();
  assert.equal(page.rows()[0].key, 'B');
  assert.equal(page.refresh().busy, false);
});

test('object errors distinguish an outage from denied data and a denied catalog', async () => {
  const { page, catalog, records } = await objects();
  const refresh = page.refresh().onRefresh();
  catalog.last().reply([model]);
  await tick();
  records.last().fail(503);
  assert.equal(await refresh, false);
  page.render();
  assert.equal(page.rows()[0].key, 'A');
  const retry = page.find(p => p.type === 'warning').action.props.onClick();
  catalog.last().reply([model]);
  await tick();
  records.last().fail(403);
  assert.equal(await retry, false);
  page.render();
  assert.equal(page.rows(), undefined);
  assert.ok(page.find(p => p.type === 'error'));
  const denied = page.refresh().onRefresh();
  catalog.last().fail(401);
  assert.equal(await denied, false);
  page.render();
  assert.equal(page.find(p => p['aria-label'] === '对象类型'), undefined);
  assert.equal(page.rows(), undefined);
});

test('an older object response cannot overwrite a new search or report refresh success', async () => {
  const { page, catalog, records } = await objects();
  const refresh = page.refresh().onRefresh();
  catalog.last().reply([model]);
  await tick();
  const slow = records.last();
  page.find(p => p['aria-label'] === '搜索对象').onSearch('  B ');
  page.render();
  assert.equal(page.rows().length, 0);
  assert.equal(slow.args[2].aborted, true);
  await tick();
  assert.equal(records.last().args[1].q, 'B');
  records.last().reply(list('B'));
  await page.settle();
  slow.reply(list('stale'));
  assert.equal(await refresh, false);
  page.render();
  assert.equal(page.rows()[0].key, 'B');
  assert.equal(page.find(p => p.type === 'error'), undefined);
});

test('object details remain readable on retry but are not reused for a different model version', async () => {
  const { page, catalog, detail } = await objects('objectType=6&objectInstance=99');
  const retry = page.refresh().onRefresh();
  catalog.last().reply([model]);
  await page.settle();
  assert.equal(page.rows()[0].value, 8);
  assert.equal(page.refresh().busy, true);
  detail.last().fail(500);
  assert.equal(await retry, false);
  page.render();
  assert.equal(page.rows()[0].value, 8);
  const changed = page.refresh().onRefresh();
  catalog.last().reply([{ ...model, version: 3 }]);
  await page.settle();
  assert.equal(page.rows(), undefined);
  detail.last().fail(503);
  assert.equal(await changed, false);
  page.render();
  assert.ok(page.find(p => p.type === 'error'));
  assert.equal(page.rows(), undefined);
});

const version = number => ({ id: number, version: number, status: 'published' });
async function history() {
  const versions = endpoint(), snapshots = endpoint();
  const page = mount('pages/FormSettings/VersionManager.tsx', {
    listPlatformFormVersions: versions, getPlatformFormVersion: snapshots,
  });
  await tick();
  versions.last().reply([version(1), version(2)]);
  await page.settle();
  return { page, versions, snapshots };
}
async function expand(page, snapshots) {
  page.versions()[0].onClick();
  page.render();
  for (const call of snapshots.calls) call.reply({ ...version(call.args[1]), snapshot: { fields: [{ key: 'item' }] } });
  await page.settle();
  assert.ok(page.find(p => p.className === 'vm-field-row'));
}

test('version refresh preserves search, expanded snapshot and tab until that version disappears', async () => {
  const { page, versions, snapshots } = await history();
  const search = () => page.find(p => p['aria-label'] === '搜索版本号');
  search().onChange({ target: { value: 'v2' } });
  page.render();
  await expand(page, snapshots);
  page.find(p => p.options && p.value === 'fields').onChange('changes');
  page.render();
  const refresh = page.refresh().onRefresh();
  page.render();
  assert.equal(page.refresh().busy, true);
  assert.equal(page.versions().length, 1);
  assert.equal(page.versions()[0]['aria-expanded'], true);
  assert.ok(page.find(p => p.className === 'vm-changes'));
  versions.last().reply([version(3), version(2), version(1)]);
  assert.equal(await refresh, true);
  page.render();
  assert.equal(search().value, 'v2');
  assert.equal(page.versions()[0]['aria-expanded'], true);
  assert.ok(page.find(p => p.className === 'vm-changes'));
  assert.equal(snapshots.calls.length, 2);
  const removed = page.refresh().onRefresh();
  versions.last().reply([version(3)]);
  assert.equal(await removed, true);
  page.render();
  assert.equal(page.find(p => p.className === 'vm-detail'), undefined);
  assert.equal(page.versions().length, 0);
  assert.ok(page.find(p => p.description === '没有匹配的版本号'));
});

test('a transient history failure keeps the selection read-only, a denial clears it', async () => {
  const { page, versions, snapshots } = await history();
  await expand(page, snapshots);
  const refresh = page.refresh().onRefresh();
  versions.last().fail(503);
  assert.equal(await refresh, false);
  page.render();
  assert.equal(page.versions()[0]['aria-expanded'], true);
  assert.ok(page.find(p => p.className === 'vm-field-row'));
  assert.ok(page.find(p => p.children === '恢复到草稿').disabled);
  const retry = page.find(p => p.type === 'warning').action.props.onClick();
  versions.last().fail(403);
  assert.equal(await retry, false);
  page.render();
  assert.equal(page.versions().length, 0);
  assert.equal(page.find(p => p.className === 'vm-detail'), undefined);
  assert.ok(page.find(p => p.type === 'error'));
});

test('snapshot denial invalidates an overlapping history refresh', async () => {
  const { page, versions, snapshots } = await history();
  page.versions()[0].onClick();
  page.render();
  const refresh = page.refresh().onRefresh();
  snapshots.last().fail(403);
  await page.settle();
  assert.equal(page.refresh().busy, false);
  assert.equal(page.versions().length, 0);
  versions.last().reply([version(2)]);
  assert.equal(await refresh, false);
  page.render();
  assert.ok(page.find(p => p.type === 'error'));
  assert.equal(page.versions().length, 0);
  assert.equal(page.find(p => p.className === 'vm-detail'), undefined);
});

test('collapsing a pending snapshot still honors a later denial for the same open panel', async () => {
  const { page, versions, snapshots } = await history();
  const refresh = page.refresh().onRefresh();
  page.versions()[0].onClick();
  page.render();
  page.versions()[0].onClick();
  page.render();
  snapshots.last().fail(403);
  await page.settle();
  versions.last().reply([version(2)]);
  assert.equal(await refresh, false);
  page.render();
  assert.equal(page.versions().length, 0);
  assert.ok(page.find(p => p.type === 'error'));
});

test('new form, tenant or account never inherits old versions or a late success', async () => {
  const { page, versions } = await history();
  for (const change of [
    () => { page.options.form = { id: 13 }; },
    () => { page.user.tenant_id++; },
    () => { page.user.id++; },
    () => { page.user.roles = ['viewer']; },
  ]) {
    const refresh = page.refresh().onRefresh();
    const old = versions.last();
    change();
    page.render();
    assert.equal(page.versions().length, 0);
    await tick();
    assert.equal(versions.last().args[0], 13);
    versions.last().reply([version(3)]);
    await page.settle();
    old.reply([version(7), version(8)]);
    assert.equal(await refresh, false);
    page.render();
    assert.equal(page.versions().length, 1);
    assert.equal(page.refresh().busy, false);
  }
});
