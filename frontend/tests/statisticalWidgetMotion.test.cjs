const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, imports = {}, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const {outputText} = ts.transpileModule(source, {compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
  }});
  const exports = {};
  vm.runInNewContext(outputText, {exports, require: name => imports[name] ?? require(name), ...globals});
  return exports;
}

test('motion preference supports live changes, cleanup and environments without matchMedia', () => {
  const media = Object.assign(new EventTarget(), {matches: false});
  const react = {useSyncExternalStore: (subscribe, read, server) => ({subscribe, read, server})};
  const loadHook = globals => load('hooks/useReducedMotion.ts', {react}, globals).useReducedMotion();
  const store = loadHook({window: {matchMedia: query => {
    assert.equal(query, '(prefers-reduced-motion: reduce)');
    return media;
  }}});
  assert.equal(store.read(), false);
  const changes = [];
  const unsubscribe = store.subscribe(() => changes.push(store.read()));
  media.matches = true;
  media.dispatchEvent(new Event('change'));
  unsubscribe();
  media.dispatchEvent(new Event('change'));
  assert.deepEqual(changes, [true]);
  assert.equal(loadHook({window: {}}).read(), false);
  assert.equal(loadHook({}).server(), true);
});

const cards = load('theme/cards.ts');
const appearance = load('pages/AppPrograms/analyticsWidgetAppearance.ts');
const reading = load('pages/ComponentPages/readingMeasure.ts', {
  './model': load('pages/ComponentPages/model.ts'),
  './metricCalculation': load('pages/ComponentPages/metricCalculation.ts'),
});
function renderChart(reduced = false) {
  const render = load('pages/ComponentPages/StatisticalWidget.tsx', {
    antd: {}, 'echarts-for-react': {default: 'chart'},
    '@/hooks/useReducedMotion': {useReducedMotion: () => reduced},
    '@/theme/ThemeCardProvider': {useThemeCard: () => ({card: cards.getThemeCard()})},
    '@/theme/cards': cards, '../AppPrograms/analyticsWidgetAppearance': appearance,
    './metricValueDisplay': {formatWidgetMetricValue: String, thresholdColor: () => undefined, MetricPercentProgress:'progress'},
    './readingMeasure': reading,
    './SeriesTable': { default: 'series-table' },
  }).default;
  return (chartType, appearance, value = 3, options = {}) => render({
    widget: {type: 'chart', id: 'qty', title: '数量', chartType, appearance},
    result: {series: [{name: 'A', qty: value}]}, labels: {},
    ...options,
  });
}

test('switching to a data table preserves chart instance, series and settings', () => {
  const chart = renderChart();
  const options = {dashboard: true, visibleTitle: '数量', interactive: false};
  const plot = chart('bar', {}, 12, options);
  const rows = chart('bar', {}, 12, {...options, chartAsTable: true});
  const [hidden, table] = rows.props.children;
  assert.equal(hidden.props['aria-hidden'], true);
  assert.equal(hidden.props.children.key, plot.props.children[0].props.children.key);
  assert.equal(hidden.props.children.props.option.legend.show, false);
  assert.equal(table.props.children.props.series[0].qty, 12);
  assert.equal(table.props.children.props.interact, undefined);
  const configured = chart('line', {showLegend:true, showTooltip:false}, 1, options).props.children[0].props.children.props.option;
  assert.equal(configured.legend.show, true);
  assert.equal(configured.tooltip.show, false);
  assert.equal(chart('pie', {}, 1, options).props.children[0].props.children.props.option.legend.show, true);
});

test('comparison bars share a zero, rank missing values last and keep the chart order intact', () => {
  const {seriesRows} = load('pages/ComponentPages/seriesRows.ts');
  const points = [null, -2, 0, 6, '2', ''].map((qty,i) => ({name:String(i), qty}));
  const sorted = seriesRows(points, 'qty', 'desc');
  assert.equal(sorted.map(x=>x.rowId).join(), '3,4,2,1,0,5');
  assert.equal(sorted[0].zero, .25);
  assert.equal(sorted[0].size, .75);
  assert.equal(sorted[3].start, 0);
  assert.equal(sorted[3].size, .25);
  assert.equal(seriesRows(points, 'qty', 'asc')[0].number, -2);
  assert.equal(seriesRows(points, 'qty')[0].value, null);
  assert.equal(seriesRows([{name:'A',qty:0}], 'qty')[0].size, 0);
});

test('compact pies use a paged legend without hiding labels when tooltips are disabled', () => {
  const chart = renderChart();
  const normal = chart('pie');
  assert.equal(normal.props.option.legend.type, 'scroll');
  assert.equal(normal.props.option.media[0].option.series[0].label.show, false);
  assert.equal(normal.props.option.media[1].option.series[0].label.show, true);
  const noTooltip = chart('pie', {showTooltip:false});
  assert.notEqual(normal.key, noTooltip.key);
  assert.equal(noTooltip.props.option.media, undefined);
  assert.equal(noTooltip.props.option.series[0].label.show, true);
  assert.equal(renderChart(true)('pie').props.option.legend.animationDurationUpdate, 0);
});

test('linked categories keep a static outline and the table selection even with motion disabled', () => {
  const chart = renderChart(true);
  for (const type of ['line','pie','bar']) {
    const props = {dashboard:true, chartAsTable:true, activeCategory:'A'};
    const [plot, table] = chart(type, {}, 9, props).props.children;
    const series = plot.props.children.props.option.series[0];
    assert.equal(series.animation, false);
    assert.equal(series.data[0].value, 9);
    assert.equal(series.data[0].itemStyle.borderWidth, 2);
    assert.equal(table.props.children.props.activeCategory, 'A');
    if (type === 'line') assert.equal(series.markPoint.data[0].coord.join(), '0,9');
    const clear = chart(type, {}, 9, {...props, activeCategory:undefined}).props.children[0].props.children.props.option.series[0];
    assert.equal(clear.data[0].itemStyle, undefined);
    if (type === 'line') assert.equal(clear.markPoint.data.length, 0);
  }
});

test('a configured single-series legend uses the calculated measure, and date context shares the fixed chart height', () => {
  const chart = renderChart();
  const props = {
    dashboard:true, visibleTitle:'趋势', labels:{qty:'数量'},
    widget:{type:'chart', chartType:'bar', id:'metric', title:'趋势', aggregate:'sum', measure:'qty', unit:'件', appearance:{showLegend:true}},
    result:{series:[{name:'2026-06-05',metric:15},{name:'2026-11-25',metric:8}]},
  };
  const wrapper = chart('bar', {}, 15, props);
  const [plot,,context] = wrapper.props.children;
  const {option, style} = plot.props.children.props;
  assert.equal(option.legend.data[0], '数量合计（件）');
  assert.equal(option.legend.data[0], option.series[0].name);
  assert.equal(context.props.title, '2026-06-05 至 11-25 · 仅列有记录的日期');
  assert.equal(wrapper.props.style.height - style.height, 24);
});

test('shared measures keep the version in the explanation, with meaningful chart and rank headings', () => {
  const chart = renderChart();
  const binding = {sharedMetricId:'qty', sharedMetricVersion:2, unit:'千件'};
  const card = {...binding, type:'metric', title:'实际产量', id:'actual'};
  const trend = {...binding, type:'chart', chartType:'line', id:'qty', title:'趋势', appearance:{showLegend:true}};
  const props = {dashboard:true, definition:{sourceFormId:5, widgets:[card, trend]}};
  const plot = widget => chart('line', {}, 9, {...props, widget, visibleTitle:widget.title}).props.children[0].props.children.props.option;
  assert.equal(plot(trend).legend.data[0], '实际产量（千件）');
  assert.equal(plot(trend).series[0].name, '实际产量（千件）');
  assert.equal(plot({...trend, title:'实际产量'}).legend.show, false);
  const rank = widget => chart('rank-table', {}, 9, {...props, widget:{...widget, chartType:'rank-table'}}).props.valueLabel;
  assert.equal(rank(trend), '实际产量');
  assert.equal(rank({...trend, sharedMetricVersion:3}), '数值（千件）');
  const metric = chart('metric', {}, 9, {...props, widget:card, result:{metricValues:{actual:9}}});
  assert.match(metric.props.children[2].props.children, /共享指标 v2/);
});

test('chart updates reuse the instance without delaying successive data points', () => {
  const chart = renderChart();
  for (const type of ['line', 'bar', 'pie']) {
    const first = chart(type);
    const next = chart(type, {}, 9);
    assert.equal(first.key, next.key);
    assert.notEqual(next.props.notMerge, true);
    const {option} = next.props;
    const [series] = option.series;
    assert.equal(series.animationDuration, 180);
    assert.equal(series.animationDurationUpdate, 120);
    if (type === 'pie') assert.equal(series.animationType, 'scale');
    else assert.equal(series.animationDelay(50), 0);
    assert.equal(type === 'pie' ? series.data[0].value : series.data[0], 9);
  }
  assert.notEqual(chart('line').key, chart('pie').key);
  assert.notEqual(chart('bar').key, chart('bar', {horizontal: true}).key);
});

test('both user and widget preferences disable chart, state and tooltip motion', () => {
  for (const [reduced, animate] of [[true, true], [false, false]]) {
    const chart = renderChart(reduced);
    for (const type of ['line', 'bar', 'pie']) {
      const {option} = chart(type, {animate}).props;
      assert.equal(option.animation, false);
      assert.equal(option.series[0].animationDuration, 0);
      assert.equal(option.series[0].animationDurationUpdate, 0);
      assert.equal(option.stateAnimation.duration, 0);
      assert.equal(option.tooltip.transitionDuration, 0);
      assert.equal(option.tooltip.axisPointer.animation, false);
    }
  }
});
