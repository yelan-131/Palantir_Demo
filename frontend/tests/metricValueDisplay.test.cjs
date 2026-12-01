const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');

function load(relative, resolve = require) {
  const exports = {};
  const source = readFileSync(path.join(__dirname, relative), 'utf8');
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX},
  }).outputText, {exports, require: resolve});
  return exports;
}

const analytics = load('../src/pages/AppPrograms/analyticsExploration.ts');
const {formatWidgetMetricValue, MetricPercentProgress} = load('../src/pages/ComponentPages/metricValueDisplay.tsx', name => {
  if (name === '../AppPrograms/analyticsExploration') return analytics;
  if (name.endsWith('.css')) return {};
  return require(name);
});

const percent = {id: 'completion', title: '计划达成率', format: 'percent'};

test('percent precision keeps existing automatic rounding and supports explicit trailing decimal places', () => {
  assert.equal(formatWidgetMetricValue(94.126, percent), '94.13%');
  assert.equal(formatWidgetMetricValue(94.126, {...percent, decimalPlaces: 0}), '94%');
  assert.equal(formatWidgetMetricValue(94.1, {...percent, decimalPlaces: 4}), '94.1000%');
  assert.equal(formatWidgetMetricValue(null, {...percent, decimalPlaces: 4}), '—');
  assert.equal(formatWidgetMetricValue(94.1, {...percent, format: 'number', unit: '件', decimalPlaces: 4}), '94.1 件');
});

test('percent progress fills relative to its target and preserves negative and above-target values for readers', () => {
  const progress = (value, settings) => renderToStaticMarkup(React.createElement(MetricPercentProgress, {
    widget: {...percent, percentDisplay: 'progress', ...settings}, value,
  }));
  assert.match(progress(60, {percentTarget: 80}), /aria-valuemax="80" aria-valuenow="60".*width:75%/s);
  assert.match(progress(106.5), /aria-valuenow="100" aria-valuetext="106\.5%，目标 100%".*width:100%/s);
  assert.match(progress(-1, {percentTarget: 80}), /aria-valuenow="0" aria-valuetext="-1%，目标 80%".*width:0%/s);
  assert.equal(progress(null), '');
  assert.equal(progress(60, {format: 'number'}), '');
});
