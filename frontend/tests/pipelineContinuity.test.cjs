const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const ts = require('typescript');

const flush = () => new Promise(setImmediate);
const compiled = new Map();
const pipeline = 'pages/Pipeline/index.tsx';
const reference = 'pages/SystemAdmin/ReferenceDataManagement.tsx';

// Capture the real page handlers. Settle API responses in arbitrary order without writing to a live tenant.
function page(file, api, memory = {}) {
  const hooks = [], props = [];
  let index, mount, guard;
  const useRef = current => hooks[index++] ??= { current };
  const useState = initial => {
    const slot = useRef(initial);
    return [slot.current, next => { slot.current = typeof next === 'function' ? next(slot.current) : next; }];
  };
  const element = (_, attributes) => { props.push(attributes); return attributes; };
  const imports = {
    react: { useRef, useState, useCallback: fn => fn, useMemo: fn => fn(), useEffect() {} },
    'react/jsx-runtime': { jsx: element, jsxs: element },
    antd: { Grid: { useBreakpoint: () => ({}) }, Form: { useForm: () => [{}] }, Typography: {}, Input: {},
      Select: {}, Descriptions: {}, Empty: {}, message: { success() {}, error() {} } },
    '@/hooks/useListMemory': { useListMemory: (key, initial) => useState(memory[key] ?? initial) },
    '@/hooks/useEditorExit': { useEditorExit: options => { guard = options; return {}; } },
    '@/hooks/useRequestEffect': { useRequestEffect: effect => { mount = effect; } },
    '@/hooks/useReducedMotion': { useReducedMotion: () => false },
    '@/services/api': api,
  };
  function load(path) {
    const exports = {};
    if (!compiled.has(path)) {
      const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
      compiled.set(path, ts.transpileModule(readFileSync(join(__dirname, '../src', path), 'utf8'), { compilerOptions }).outputText);
    }
    runInNewContext(compiled.get(path), { exports, require: key => imports[key] ?? {}, URLSearchParams });
    return exports;
  }
  imports['@/utils/refresh'] = load('utils/refresh.ts');
  imports['@/hooks/useDiscardChanges'] = load('hooks/useDiscardChanges.tsx');
  const Component = load(file).default;
  function render() {
    index = props.length = 0;
    Component();
    return {
      guard,
      list: props.find(p => p.columns && p.size !== 'small'),
      history: props.find(p => p.columns && p.size === 'small'),
      refresh: props.find(p => p.onRefresh).onRefresh,
      create: props.find(p => ['新建管线', '新建字典', '新建'].includes(p.children)),
      form: props.find(p => p.onFinish), editor: props.find(p => p.open !== undefined),
      detail: props.find(p => p.footer === null), tabs: props.find(p => p.activeKey),
    };
  }
  render();
  mount();
  return render;
}

test('pipeline loading, failures, empty responses and refresh have distinct states and preserve valid pages', async () => {
  const pending = [];
  const render = page(pipeline, { listPipelines: () => new Promise((resolve, reject) => pending.push({ resolve, reject })) },
    { 'pipeline-page': 2 });
  assert.equal(render().list.locale.emptyText.role, 'status');
  assert.equal(pending.length, 1);
  pending[0].reject(new Error());
  await flush();
  assert.equal(render().list.locale.emptyText.kind, 'error');
  render().list.locale.emptyText.action.onClick();
  pending[1].resolve({ data: { data: Array.from({ length: 12 }, (_, id) => ({ id })) } });
  await flush();
  assert.equal(render().list.pagination.current, 2);
  const slow = render().refresh();
  const last = render().refresh();
  assert.equal(render().list.dataSource.length, 12);
  pending[3].resolve({ data: { items: [{ id: 9 }] } });
  assert.equal(await last, true);
  pending[2].resolve({ data: [{ id: 5 }] });
  assert.equal(await slow, false);
  assert.equal(render().list.dataSource[0].id, 9);
  assert.equal(render().list.pagination.current, 1);
  const denied = render().refresh();
  pending[4].reject({ response: { status: 403 } });
  assert.equal(await denied, false);
  assert.equal(render().list.dataSource.length, 0);
  assert.equal(render().list.locale.emptyText.kind, 'error');
  const empty = render().refresh();
  pending[5].resolve({ data: [] });
  await empty;
  assert.equal(render().list.locale.emptyText.kind, 'empty');
});

test('history from a closed pipeline cannot replace the next pipeline’s runs', async () => {
  const runs = {};
  const render = page(pipeline, {
    listPipelines: async () => ({ data: [] }),
    listPipelineRuns: id => new Promise(resolve => { runs[id] = resolve; }),
  });
  const view = id => render().list.columns.find(column => column.key === 'actions')
    .render(null, { id }).children[1].onClick();
  const first = view(1);
  render().detail.onCancel();
  assert.equal(render().detail.open, false);
  assert.ok(render().history);
  render().detail.afterClose();
  assert.equal(render().history, undefined);
  const second = view(2);
  assert.equal(render().history.locale.emptyText.role, 'status');
  runs[2]({ data: [{ id: 20 }] });
  await second;
  runs[1]({ data: [{ id: 10 }] });
  await first;
  assert.equal(render().history.dataSource[0].id, 20);
});

test('pipeline tracks actual changes, guards the workspace tab, sends ordered config and keeps failed edits', async () => {
  let sent;
  const render = page(pipeline, {
    listPipelines: async () => ({ data: [] }),
    createPipeline: async values => { sent = values; throw new Error(); },
  });
  render().create.onClick();
  assert.equal(render().guard.changesRecord('?view=connections'), true);
  assert.equal(render().guard.changesRecord('?view=pipelines'), false);
  render().form.onValuesChange({}, { name: 'A' });
  assert.equal(render().guard.dirty, true);
  render().form.onValuesChange({}, { name: '', steps: [] });
  assert.equal(render().guard.dirty, false);
  const values = { name: 'A', source_id: '2', target_type: 'graph', steps: ['extract', 'load'] };
  render().form.onValuesChange({}, values);
  await render().form.onFinish(values);
  const config = JSON.parse(sent.config);
  assert.equal(config.source_id, '2');
  assert.equal(config.target_type, 'graph');
  assert.deepEqual(config.steps.map(step => [step.order, step.type]), [[0, 'extract'], [1, 'load']]);
  assert.equal(render().guard.open, true);
  assert.equal(render().guard.dirty, true);
  assert.equal(render().form.clearOnDestroy, true);
});

test('reference drawers avoid partial replacements, preserve other entries and stay open after a failed save', async () => {
  let saved;
  const current = { dictionaries: [{ id: 'old' }], masterData: [{ id: 'master', fields: [] }] };
  const render = page(reference, {
    getReferenceData: async () => ({ data: { data: current } }),
    saveReferenceData: async next => { saved = next; throw new Error(); },
  });
  assert.equal(render().create, undefined);
  await flush();
  render().create.onClick();
  const values = { dictName: 'A', dictCode: 'a', options: '低、 高' };
  render().form.onValuesChange({}, values);
  assert.equal(render().editor.dirty, true);
  await render().form.onFinish(values);
  assert.equal(render().editor.open, true);
  assert.equal(render().form.clearOnDestroy, true);
  assert.equal(saved.dictionaries[0].id, 'old');
  assert.equal(saved.dictionaries[1].options[1].value, '高');
  assert.equal(saved.masterData, current.masterData);
  const incomplete = page(reference, { getReferenceData: async () => ({ data: { data: { dictionaries: [] } } }) });
  await flush();
  assert.equal(incomplete().create, undefined);
});

test('creating a pipeline refreshes exactly once and only marks the new row', async () => {
  let reads = 0;
  const render = page(pipeline, {
    listPipelines: async () => ({ data: ++reads === 1 ? [{ id: 1 }] : [{ id: 2 }, { id: 1 }] }),
    createPipeline: async () => ({ data: { id: 2, source: 'database' } }),
  });
  await flush();
  render().create.onClick();
  await render().form.onFinish({ name: 'A', source_type: 'csv', source_id: '2' });
  await flush();
  const { list, editor } = render();
  assert.equal(reads, 2);
  assert.equal(editor.open, false);
  assert.equal(list.rowClassName(list.dataSource[0]), 'mf-row-updated');
  assert.equal(list.rowClassName(list.dataSource[1]), '');
});

test('pipeline creation keeps page two on refresh failure and never dismisses for a mock receipt', async () => {
  let reads = 0, source;
  const render = page(pipeline, {
    listPipelines: async () => {
      if (reads++) throw new Error('offline');
      return { data: Array.from({ length: 15 }, (_, id) => ({ id })) };
    },
    createPipeline: async () => ({ data: { id: 20, source } }),
  }, { 'pipeline-page': 2 });
  await flush();
  render().create.onClick();
  await render().form.onFinish({ name: 'A' });
  assert.equal(render().editor.open, true);
  assert.equal(reads, 1);
  source = 'database';
  await render().form.onFinish({ name: 'A' });
  await flush();
  assert.equal(render().list.pagination.current, 2);
  assert.equal(render().list.dataSource.length, 15);
  assert.equal(render().editor.open, false);
});

test('master data restores the selected tab, ignores reverted edits and selects a successfully created entry', async () => {
  const current = { dictionaries: [{ id: 'old' }], masterData: [{ id: 'master', fields: [] }] };
  let saved;
  const render = page(reference, {
    getReferenceData: async () => ({ data: { data: current } }),
    saveReferenceData: async next => { saved = next; return { data: { data: next } }; },
  }, { 'reference-mode': 'master', 'reference-tab': 'records' });
  await flush();
  assert.equal(render().tabs.activeKey, 'records');
  render().create.onClick();
  render().form.onValuesChange({}, { name: 'A' });
  assert.equal(render().editor.dirty, true);
  render().form.onValuesChange({}, { name: '' });
  assert.equal(render().editor.dirty, false);
  await render().form.onFinish({ name: 'A', code: 'a' });
  assert.equal(render().editor.open, false);
  assert.equal(render().tabs.activeKey, 'fields');
  assert.equal(saved.dictionaries, current.dictionaries);
  assert.equal(saved.masterData[1].name, 'A');
});
