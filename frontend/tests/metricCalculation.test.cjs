const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');

const exportsObject = {};
const source = readFileSync(path.join(__dirname, '../src/pages/ComponentPages/metricCalculation.ts'), 'utf8');
vm.runInNewContext(ts.transpileModule(source, {
  compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022},
}).outputText, {exports: exportsObject});
const {readMetricCalculation, metricCalculationPatch, metricCalculationExpression, newMetricCalculation} = exportsObject;
const plain = value => JSON.parse(JSON.stringify(value));

const widget = {id: 'metric', type: 'metric', title: '生产指标', width: 6, aggregate: 'count'};
const fields = [
  {field_name: 'line', label: '产线', field_type: 'integer', business_type: 'code'},
  {field_name: 'actual', label: '实际产量', field_type: 'decimal'},
  {field_name: 'target', label: '计划产量', field_type: 'integer'},
  {field_name: 'status', label: '状态', field_type: 'string'},
  {field_name: 'released', label: '已发布', field_type: 'boolean'},
  {field_name: 'old', label: '归档字段', field_type: 'integer', archived: true},
  {field_name: 'tags', label: '标签', field_type: 'enum', ui_config: {typeSettings: {selectionMode: 'multiple'}}},
];

function renderCalculationEditor(metric, renderSharedPicker) {
  const editorExports = {};
  const editorSource = readFileSync(path.join(__dirname, '../src/pages/ComponentPages/MetricCalculationEditor.tsx'), 'utf8');
  vm.runInNewContext(ts.transpileModule(editorSource, {
    compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX},
  }).outputText, {
    exports: editorExports,
    require(name) {
      if (name === './metricCalculation') return exportsObject;
      if (name.endsWith('.css')) return {};
      if (name === '@/components/PropertyInspector') {
        return {PropertyRow: ({children}) => children};
      }
      return require(name);
    },
  });
  return renderToStaticMarkup(React.createElement(editorExports.default, {
    widget: metric, fields, renderSharedPicker, onApply() {},
  }));
}

test('the sidebar renders the calculation controls directly without a second disclosure', () => {
  const html = renderCalculationEditor({...widget, expression: 'count(*)'});
  assert.match(html, /role="radiogroup" aria-label="口径类别"|aria-label="口径类别"[^>]*role="radiogroup"/);
  assert.match(html, /记录数/);
  assert.doesNotMatch(html, /metric-calculation-entry|统计筛选范围内的记录数|编辑口径|收\s*起|应用到组件/);
});

test('the sidebar renders the active shared metric picker with its current binding', () => {
  const shared = {...widget, expression: 'sum(actual)', sharedMetricId: 'm1', sharedMetricVersion: 2};
  const html = renderCalculationEditor(shared, binding =>
    React.createElement('span', null, `共享指标选择器 ${binding.sharedMetricId} · v${binding.sharedMetricVersion}`));
  assert.match(html, /共享指标选择器 m1 · v2/);
  assert.doesNotMatch(html, /编辑口径|<textarea/);
});

test('committing a formula while clicking trial preserves the trial instance for the same calculation', () => {
  const trialExports = {};
  const trialSource = readFileSync(path.join(__dirname, '../src/pages/ComponentPages/MetricTrial.tsx'), 'utf8');
  vm.runInNewContext(ts.transpileModule(trialSource, {
    compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX},
  }).outputText, {
    exports: trialExports,
    require(name) {
      if (name === '@/components/Icon/ant' || name === '../AppPrograms/analyticsExploration' || name === './metricValueDisplay') return {};
      if (name.endsWith('.css')) return {};
      return require(name);
    },
  });
  const MetricTrial = trialExports.default;
  const candidate = {expression: 'sum(actual) / sum(target) + 0.01', aggregate: 'count', measure: null, format: 'percent'};
  const props = {widget, context: {signature: 'all-visible'}, disabled: false};
  const pendingKey = MetricTrial({...props, candidate}).key;

  assert.equal(MetricTrial({...props, widget: {...widget, ...candidate}, candidate: {}}).key, pendingKey);
  assert.equal(MetricTrial({...props, widget: {...widget, decimalPlaces: 1, percentDisplay: 'progress', percentTarget: 95, unit: '件'}, candidate}).key, pendingKey);
  assert.notEqual(MetricTrial({...props, candidate: {...candidate, format: 'number'}}).key, pendingKey);
  assert.notEqual(MetricTrial({...props, candidate: {}}).key, pendingKey);
  assert.notEqual(MetricTrial({...props, candidate: null}).key, pendingKey);
  assert.notEqual(MetricTrial({...props, candidate, context: {signature: 'filtered'}}).key, pendingKey);
});

test('recognizes historical count, basic aggregation and sum-of-fields ratio without rewriting the widget', () => {
  const count = {...widget, expression: 'COUNT( * )'};
  assert.equal(readMetricCalculation(count, fields).mode, 'count');
  assert.equal(count.expression, 'COUNT( * )');
  assert.deepEqual(plain(readMetricCalculation({...widget, expression: 'sum ( actual )'}, fields)),
    {mode: 'aggregate', aggregate: 'sum', field: 'actual'});

  const rate = {...widget, expression: 'actual / target', format: 'percent'};
  const calculation = readMetricCalculation(rate, fields);
  assert.equal(calculation.mode, 'ratio');
  assert.equal(metricCalculationExpression(calculation, fields), 'sum(actual) / sum(target)');
  assert.equal(rate.expression, 'actual / target');
});

test('keeps expressions that cannot be faithfully represented in the advanced editor', () => {
  for (const expression of ['sum(actu al)', 'actu al / target', 'count ( ) + 1', 'count_if(actual >= 0 and target > 0)', 'COUNT()']) {
    assert.deepEqual(plain(readMetricCalculation({...widget, expression}, fields)), {mode: 'advanced', expression});
  }
});

test('combination templates reject incomplete or inapplicable fields and emit one explicit patch', () => {
  const saved = readMetricCalculation(widget, fields);
  const ratio = newMetricCalculation('ratio');
  assert.equal(metricCalculationPatch(ratio, widget, saved, fields), null);
  ratio.numerator.field = 'line';
  ratio.denominator.field = 'target';
  assert.equal(metricCalculationPatch(ratio, widget, saved, fields), null);
  ratio.numerator.field = 'old';
  assert.equal(metricCalculationPatch(ratio, widget, saved, fields), null);
  ratio.numerator.field = 'actual';
  assert.deepEqual(plain(metricCalculationPatch(ratio, widget, saved, fields)), {
    aggregate: 'count', expression: 'sum(actual) / sum(target)', measure: null, format: 'percent',
  });
  assert.equal(metricCalculationExpression({mode: 'distinct', field: 'line'}, fields), 'count_distinct(line)');
  assert.equal(metricCalculationExpression({mode: 'aggregate', aggregate: 'sum', field: 'line'}, fields), undefined);
});

test('changing a shared widget explicitly clears its binding and restores plain counting', () => {
  const shared = {...widget, expression: 'sum(actual) / sum(target)', sharedMetricId: 'm1', sharedMetricVersion: 2, sharedFields: ['actual', 'target'], format: 'percent'};
  const saved = readMetricCalculation(shared, fields);
  assert.equal(saved.mode, 'shared');
  assert.deepEqual(plain(metricCalculationPatch({mode: 'count'}, shared, saved, fields)), {
    aggregate: 'count', expression: null, measure: null,
    sharedMetricId: null, sharedMetricVersion: null, sharedFields: [], format: 'number',
  });
});

test('serializes typed conditions and treats condition strings as literals', () => {
  const textCondition = {mode: 'conditional', field: 'status', operator: '==', value: '异常"复查'};
  const textExpression = metricCalculationExpression(textCondition, fields);
  assert.equal(textExpression, `count_if(status == ${JSON.stringify(textCondition.value)})`);
  assert.deepEqual(plain(readMetricCalculation({...widget, expression: textExpression}, fields)), textCondition);
  assert.equal(metricCalculationExpression({mode: 'conditional', field: 'actual', operator: '>=', value: '01.20'}, fields),
    'count_if(actual >= 1.2)');
  assert.equal(metricCalculationExpression({mode: 'conditional', field: 'actual', operator: '>=', value: 'NaN'}, fields), undefined);
  assert.equal(metricCalculationExpression({mode: 'conditional', field: 'released', operator: '!=', value: 'True'}, fields),
    'count_if(released != True)');
  assert.equal(metricCalculationExpression({mode: 'conditional', field: 'line', operator: '==', value: '22'}, fields),
    'count_if(line == 22)');
  assert.equal(metricCalculationExpression({mode: 'conditional', field: 'line', operator: '>', value: '22'}, fields), undefined);
  assert.equal(metricCalculationExpression({mode: 'conditional', field: 'tags', operator: '==', value: '合格'}, fields), undefined);
  assert.equal(metricCalculationExpression({mode: 'conditional', field: 'status', operator: '>', value: '合格'}, fields), undefined);
});
