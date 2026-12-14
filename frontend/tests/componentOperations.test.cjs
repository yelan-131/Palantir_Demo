const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');

function load(name, dependencies = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src/pages/ComponentPages', name + '.ts'), 'utf8');
  const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } });
  const exports = {};
  vm.runInNewContext(outputText, { exports, require: key => dependencies[key] });
  return exports;
}

const widgetRegistry = load('widgetRegistry');
const { applyComponentOperations, newComponent } = load('componentOperations', {
  './model': load('model'), './widgetRegistry': widgetRegistry,
});
const fields = id => id === 7 || id === 8 ? ['status'] : undefined;
const initial = () => ({
  title: '巡检', sourceFormId: 7, filterFields: ['status'], roleIds: [],
  widgets: [{ id: 'records', type: 'record-list', title: '巡检记录', appearance: { radius: 4 }, width: 24 }],
});

test('the component catalog keeps its existing order and limits workspace modules to the workspace', () => {
  const { listWidgets, isWidgetAvailable } = widgetRegistry;
  assert.deepEqual(Array.from(listWidgets(), widget => widget.type), ['record-list', 'metric', 'chart', 'record-tree', 'record-filter']);
  assert.deepEqual(Array.from(listWidgets(true), widget => widget.type), ['record-list', 'metric', 'chart', 'record-tree', 'record-filter', 'workspace']);
  assert.equal(isWidgetAvailable('workspace'), false);
  assert.equal(isWidgetAvailable('workspace', true), true);
  assert.equal(isWidgetAvailable('constructor', true), false);
});

test('each registered type resolves its renderer through the plug-in loader', async () => {
  const renderers = {
    RecordListRenderer: () => null,
    RecordTreeRenderer: () => null,
    FilterRenderer: () => null,
    StatisticalRenderer: () => null,
    WorkspaceRenderer: () => null,
  };
  const {widgetRegistry: registered} = load('widgetRegistry', {'./widgetRenderers': renderers});
  const expected = {
    'record-list': renderers.RecordListRenderer,
    metric: renderers.StatisticalRenderer,
    chart: renderers.StatisticalRenderer,
    'record-tree': renderers.RecordTreeRenderer,
    'record-filter': renderers.FilterRenderer,
    workspace: renderers.WorkspaceRenderer,
  };
  for (const [type, renderer] of Object.entries(expected)) {
    assert.equal((await registered[type].loadRenderer()).default, renderer);
  }
});

test('record trees start with a page filter or suggested field and stay configurable on a blank page', () => {
  const add = (filterFields, firstField) => newComponent({...initial(), filterFields}, 'tree', 'record-tree', firstField);
  assert.deepEqual(Array.from(add(['status'], 'unit').groupByFields), ['status']);
  assert.deepEqual(Array.from(add([], 'unit').groupByFields), ['unit']);
  assert.deepEqual(Array.from(add([]).groupByFields), []);
});

test('catalog factories retain defaults for metrics, charts, and the workspace', () => {
  const metric = newComponent(initial(), 'indicator', 'metric');
  assert.equal(metric.title, '指标卡');
  assert.equal(metric.width, 6);
  assert.equal(metric.aggregate, 'count');
  assert.equal(newComponent(initial(), 'chart', 'chart', 'fallback').dimension, 'status');
  assert.equal(newComponent({ ...initial(), filterFields: [] }, 'chart', 'chart', 'fallback').dimension, 'fallback');
  const workspace = newComponent(initial(), 'home', 'workspace');
  assert.equal(workspace.title, '工作台模块');
  assert.equal(workspace.showFilters, false);
  assert.throws(() => applyComponentOperations(initial(), [
    { action: 'add', widget_id: 'home', widget_type: 'workspace' },
  ], fields), /不支持此组件类型/);
});

test('add, style, rename and link components in one editable draft without altering its input', () => {
  const page = initial();
  const draft = applyComponentOperations(page, [
    { action: 'add', widget_id: 'summary', widget_type: 'metric' },
    { action: 'add', widget_id: 'conditions', widget_type: 'chart' },
    { action: 'edit', widget_id: 'conditions', interaction: { targetWidgetIds: ['records', 'summary'] } },
    { action: 'edit', widget_id: 'records',
      properties: { title: '当班记录', showFilters: true, filterFields: ['status'] },
      appearance: { titleColor: '#264c64' },
      list_settings: { pageSize: 20 }, filter_settings: { queryMode: 'change' } },
  ], fields);
  assert.equal(page.widgets.length, 1);
  assert.equal(page.widgets[0].title, '巡检记录');
  assert.equal(draft.widgets[0].appearance.radius, 4);
  assert.equal(draft.widgets[0].appearance.titleColor, '#264c64');
  assert.equal(draft.widgets[0].listSettings.pageSize, 20);
  assert.equal(draft.widgets[0].filterSettings.queryMode, 'change');
  assert.equal(draft.widgets[0].showFilters, true);
  assert.equal(draft.widgets[2].targetWidgetIds.join(','), 'records,summary');
});

test('an invalid link rejects the entire batch without partially changing the page', () => {
  const page = initial();
  assert.throws(() => applyComponentOperations(page, [
    { action: 'add', widget_id: 'conditions', widget_type: 'chart' },
    { action: 'edit', widget_id: 'conditions', properties: { dataBinding: { formId: 8 } },
      interaction: { targetWidgetIds: ['records'] } },
  ], fields), /同一业务来源/);
  assert.equal(page.widgets.length, 1);
});

test('the page editor creates an unconfigured standalone filter without broadening automation add types', () => {
  const created = newComponent(initial(), 'conditions', 'record-filter');
  assert.equal(created.title, '联动筛选');
  assert.equal(created.standaloneFilter, true);
  assert.equal(created.filterFields.length, 0);
  assert.equal(created.targetWidgetIds.length, 0);
  assert.equal(created.filterSettings.showKeyword, false);
  assert.equal(created.showFilters, undefined);
  assert.throws(() => applyComponentOperations(initial(), [
    { action: 'add', widget_id: 'conditions', widget_type: 'record-filter' },
  ], fields), /不支持此组件类型/);
});

test('editing a standalone filter accepts valid same-source links and rejects unrelated properties', () => {
  const page = initial();
  page.widgets.push(
    { id: 'conditions', type: 'record-filter', targetWidgetIds: [] },
    { id: 'foreign', type: 'metric', dataBinding: { formId: 8 } },
  );
  const draft = applyComponentOperations(page, [{
    action: 'edit', widget_id: 'conditions', properties: { filterFields: ['status'] },
    interaction: { targetWidgetIds: ['records'] }, filter_settings: { queryMode: 'change' },
  }], fields);
  const filter = draft.widgets[1];
  assert.equal(filter.standaloneFilter, true);
  assert.deepEqual(filter.filterFields, ['status']);
  assert.deepEqual(filter.targetWidgetIds, ['records']);
  assert.equal(filter.filterSettings.queryMode, 'change');
  assert.deepEqual(page.widgets[1].targetWidgetIds, []);

  assert.throws(() => applyComponentOperations(page, [{
    action: 'edit', widget_id: 'conditions', interaction: { targetWidgetIds: ['foreign'] },
  }], fields), /同一业务来源/);
  assert.throws(() => applyComponentOperations(page, [{
    action: 'edit', widget_id: 'conditions', properties: { chartType: 'line' },
  }], fields), /联动筛选只支持修改/);
});
