const { test, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { createRoot } = require('react-dom/client');
const { act } = React;

// Render real StrictMode effects. Ant controls capture their props and produce no DOM.
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
globalThis.window = { HTMLIFrameElement: class {} };
after(() => { delete globalThis.IS_REACT_ACT_ENVIRONMENT; delete globalThis.window; });

function widget(t, name, api) {
  const timers = new Set();
  let props;
  const capture = value => { props = value; return null; };
  const childrenOnly = ({ children }) => children;
  const imports = {
    '@/services/api': api, '@/utils/uuid': {}, '@/components/Icon/ant': {}, '@/utils/formControls': {},
    '@/components/FieldProtection': childrenOnly,
    antd: { Select: capture, Table: capture, Space: childrenOnly, Spin: () => null, message: { error: assert.fail } },
  };
  function load(file) {
    const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
    const context = { exports: {}, require: key => imports[key] || require(key), queueMicrotask,
      setTimeout: fn => { timers.add(fn); return fn; }, clearTimeout: fn => timers.delete(fn) };
    vm.runInNewContext(ts.transpileModule(source, { fileName: file, compilerOptions: {
      target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
    } }).outputText, context);
    return context.exports;
  }
  imports['@/utils/deferEffect'] = load('utils/deferEffect.ts');
  imports['@/hooks/useRequestEffect'] = load('hooks/useRequestEffect.ts');
  const Component = load('components/FormWidgets/' + name + '.tsx').default;
  const root = createRoot({ nodeType: 1, tagName: 'DIV', addEventListener() {}, ownerDocument: { nodeType: 9, addEventListener() {} } });
  t.after(async () => { await act(async () => root.unmount()); });
  return {
    get props() { return props; },
    render: input => act(async () => root.render(React.createElement(React.StrictMode, null, React.createElement(Component, input)))),
    scroll: () => act(async () => props.onPopupScroll({ currentTarget: { scrollHeight: 100, scrollTop: 20, clientHeight: 80 } })),
    timers: () => act(async () => { for (const timer of timers) { timers.delete(timer); timer(); } }),
  };
}
const options = id => ({ data: { data: [{ id, label: 'item-' + id }], has_more: true } });

test('initial list and selected item each load once, and unchanged search never resets a scrolled list', async t => {
  const calls = [];
  const picker = widget(t, 'RelationPicker', {});
  const loadOptions = async ({ query, page, selected }) => {
    calls.push(selected ?? [query, page]);
    return options(selected ?? page);
  };
  await picker.render({ modelName: '', loadOptions, value: 77 });
  await picker.scroll();
  await picker.timers();
  assert.deepEqual(calls, [['', 1], 77, ['', 2]]);
  await act(async () => picker.props.onSearch('x'));
  await act(async () => picker.props.onSearch(''));
  await picker.timers();
  assert.equal(calls.length, 3);
  await act(async () => picker.props.onSearch('A'));
  await picker.timers();
  assert.deepEqual(calls, [['', 1], 77, ['', 2], ['A', 1]]);
  assert.deepEqual(Array.from(picker.props.options, option => option.value), [77, 1]);
});

test('a different filter starts at page one, discarding late results from both previous requests', async t => {
  const calls = [];
  let resolvePage, resolveSelection;
  const picker = widget(t, 'RelationPicker', {
    getFormReferenceOptions: async (id, field, { region }, { selected, page }) => {
      calls.push([region, selected ?? page]);
      if (region === 'A' && selected) return new Promise(done => { resolveSelection = done; });
      if (region === 'A' && page === 2) return new Promise(done => { resolvePage = done; });
      return options(selected ?? region);
    },
  });
  const render = region => picker.render({ modelName: '', formId: 1, fieldName: 'plant', value: 77, contextData: { region } });
  await render('A');
  await picker.scroll();
  await render('B');
  await render('B');
  await act(async () => {
    resolveSelection({ data: { data: [{ id: 77, label: 'old label' }] } });
    resolvePage(options('old row'));
  });
  assert.deepEqual(calls, [['A', 1], ['A', 77], ['A', 2], ['B', 1], ['B', 77]]);
  assert.deepEqual(Array.from(picker.props.options, option => option.label), ['item-77', 'item-B']);
});

test('retry after a failed keyword clears the failed query only once', async t => {
  const calls = [];
  const picker = widget(t, 'RelationPicker', {});
  await picker.render({ modelName: '', loadOptions: async ({ query }) => {
    calls.push(query);
    if (query) throw new Error('failed');
    return options(1);
  } });
  await act(async () => picker.props.onSearch('bad'));
  await picker.timers();
  assert.equal(picker.props.status, 'error');
  await act(async () => picker.props.onOpenChange(true));
  await picker.timers();
  assert.deepEqual(calls, ['', 'bad', '']);
  assert.equal(picker.props.status, undefined);
});

test('local options load once and updated draft controls start a fresh preview', async t => {
  const calls = [];
  const picker = widget(t, 'RelationPicker', {
    getFieldOptions: async (model, { label_field }) => { calls.push([model, label_field]); return options(11); },
    previewFormReferenceOptions: async (id, field, controls, context, { page }) => {
      calls.push([controls[0].name, context.unit, page]);
      return options(page);
    },
  });
  await picker.render({ modelName: 'plants', labelField: 'title', value: 11 });
  assert.equal(picker.props.filterOption('ITEM', picker.props.options[0]), true);
  const preview = name => picker.render({ modelName: '', formId: 3, fieldName: 'plant',
    contextData: { unit: 2 }, draftControls: [{ name }] });
  await preview('A');
  await picker.scroll();
  await preview('B');
  assert.deepEqual(calls, [['plants', 'title'], ['A', 2, 1], ['A', 2, 2], ['B', 2, 1]]);
});

test('a related table never reads a new source at the previous page or applies the old response', async t => {
  const calls = [];
  let finish;
  const rows = id => ({ data: { data: [{ data: { id } }], total: 40 } });
  const table = widget(t, 'FieldControl', {
    listPlatformDynamicRecords: async (id, { page }) => {
      calls.push([id, page]);
      if (page === 3) return new Promise(done => { finish = done; });
      return rows(id);
    },
  });
  const render = sourceFormId => table.render({ type: 'readonly-table', settings: { sourceFormId } });
  await render(4);
  await act(async () => table.props.pagination.onChange(3));
  await render(8);
  await act(async () => finish(rows(4)));
  assert.deepEqual(calls, [[4, 1], [4, 3], [8, 1]]);
  assert.equal(table.props.pagination.current, 1);
  assert.equal(table.props.dataSource[0].id, 8);
  await table.render({ type: 'editable-table', settings: { sourceFormId: 4, allowAdd: false } });
  assert.equal(calls.length, 3);
});
