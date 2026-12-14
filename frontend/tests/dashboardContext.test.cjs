const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');
const ts = require('typescript');

function load(name, imports = {}) {
  const source = readFileSync(join(__dirname, '../src/pages/ComponentPages', name + '.ts'), 'utf8');
  const output = ts.transpileModule(source, {compilerOptions: {target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS}});
  const exports = {};
  runInNewContext(output.outputText, {exports, require: key => imports[key]});
  return exports;
}
const model = load('model');
const {aggregateLinks, chartLinkText, dashboardScopes, fieldLabels, querySummary, statisticalResultComplete, widgetQueryKeys} =
  load('dashboardContext', {'./model':model, './businessComponents':load('businessComponents')});
const {readingMeasure, dateExtent} = load('readingMeasure', {'./model': model, './metricCalculation':load('metricCalculation')});
const source = {fields: ['日期', '班次', '产线', '实际产量', '计划产量'].map((label, i) => ({
  label, field_name:['date', 'shift', 'line', 'qty', 'plan'][i],
}))};
const labels = fieldLabels(source);
const filter = {type:'record-filter', id:'scope', targetWidgetIds:['actual', 'trend']};
const widgets = [
  {type:'metric', id:'actual', title:'产量'},
  {type:'metric', id:'count', title:'记录'},
  {type:'chart', id:'trend', title:'趋势', dimension:'date', interaction:'filter', targetWidgetIds:['detail']},
  {type:'record-list', id:'detail', title:'明细', showFilters:false},
];
const page = {sourceFormId:5, widgets:[filter,...widgets]};
const night = {field:'shift', op:'equals', value:'夜班'};
const submitted = {scope:{search:'', filters:[night], ready:true}};

test('scope follows visible configured targets and keeps records outside the selected shift explicit', () => {
  const notes = dashboardScopes(page, submitted, [], {}, {5:source});
  assert.equal(notes.get('scope').text, '班次 夜班 · 部分组件');
  assert.match(notes.get('scope').detail, /产量、趋势/);
  assert.equal(notes.get('count').text, '全部班次');
  assert.equal(notes.get('detail').text, '全部班次');
  assert.equal(notes.has('actual'), false);
  assert.equal(model.componentQuery(page, submitted, {}, 'actual').filters[0].value, '夜班');
  assert.equal(model.componentQuery(page, submitted, {}, 'detail').filters.length, 0);
  const all = {...page, widgets:[{...filter, targetWidgetIds:widgets.map(w=>w.id)}, ...widgets]};
  assert.equal(dashboardScopes(all, submitted, [], {}, {5:source}).get('scope').text, '班次 夜班 · 全部组件');
  assert.equal(dashboardScopes(page, {}, [], {}, {5:source}).has('detail'), false);
});

test('an overlapping page, chart, local list or different source never claims a full unfiltered range', () => {
  assert.equal(dashboardScopes(page, submitted, [night], {}, {5:source}).has('count'), false);
  const linked = {...page, widgets:[...page.widgets,{type:'chart', id:'shift', dimension:'shift',targetWidgetIds:['detail']}]};
  assert.equal(dashboardScopes(linked, submitted, [], {shift:'早班'}, {5:source}).has('detail'), false);
  const mixed = {...page, widgets:[...page.widgets, {type:'record-list', id:'local'}, {type:'metric',id:'foreign',dataBinding:{formId:7}}]};
  const notes = dashboardScopes(mixed, submitted, [], {}, {5:source});
  assert.equal(notes.has('foreign'), false);
  assert.equal(notes.get('local').text, '未跟随班次');
});

test('list-only interaction preserves the aggregate request identity and retains the detail query', () => {
  const dates = {trend:'2026-06-07'};
  assert.equal(JSON.stringify(aggregateLinks(page, dates)), '{}');
  assert.equal(aggregateLinks(page, submitted).scope, submitted.scope);
  assert.equal(model.componentQuery(page, submitted, dates, 'detail').filters[0].value, dates.trend);
  const mixed = {...page, widgets:page.widgets.map(w=>w.id==='trend' ? {...w,targetWidgetIds:['detail','count']} : w)};
  assert.equal(aggregateLinks(mixed, dates).trend, dates.trend);
  assert.equal(chartLinkText(dates.trend), '6月7日');
  assert.equal(chartLinkText('2026-06-A'), '2026-06-A');
});

test('source drawer describes the submitted filters, keyword, ranges and zero without duplicate conditions', () => {
  const text = querySummary({search:'批次A', filters:[night, night, {field:'qty',op:'gte',value:0},
    {field:'date',op:'between',value:['2026-06-01','2026-06-07']}, {field:'line',op:'in',value:['甲','乙']}]}, labels);
  assert.equal(text.join(' / '), '班次 夜班 / 实际产量 ≥ 0 / 日期 2026-06-01 至 2026-06-07 / 产线 甲、乙 / 关键词 批次A');
});

test('numeric filter summaries retain a zero bound on either side', () => {
  const filters = [[0,100],[-100,0],[null,0],[0,null]].map(value => ({field:'qty',op:'between',value}));
  assert.equal(querySummary({filters}, labels).join(' / '), '实际产量 0 至 100 / 实际产量 -100 至 0 / 实际产量 截至 0 / 实际产量 自 0');
});

test('unaffected chart and card keep their identity while changed targets wait for their own response', () => {
  const before = widgetQueryKeys(page, {}, {});
  const after = widgetQueryKeys(page, submitted, {});
  assert.equal(after.get('count'), before.get('count'));
  assert.notEqual(after.get('actual'), before.get('actual'));
  assert.notEqual(after.get('trend'), before.get('trend'));
  assert.equal(after.has('detail'), false);
  const mixed = {...page, widgets:page.widgets.map(w=>w.id==='trend' ? {...w,targetWidgetIds:['detail','count']} : w)};
  const clicked = widgetQueryKeys(mixed, submitted, {trend:'2026-06-07'});
  assert.equal(after.get('trend'), clicked.get('trend'));
  assert.notEqual(after.get('count'), clicked.get('count'));
});

test('only complete statistical responses qualify for advancing the last success time', () => {
  const ok = {widgets:{actual:{}, count:{}, trend:{}}};
  assert.equal(statisticalResultComplete(page, ok), true);
  assert.equal(statisticalResultComplete(page, {...ok, widgetErrors:{trend:['权限不足']}}), false);
  assert.equal(statisticalResultComplete(page, {...ok, errors:['部分数据不可用']}), false);
  assert.equal(statisticalResultComplete(page, {widgets:{actual:{}}}), false);
  assert.equal(statisticalResultComplete(page, undefined), false);
});

test('record counts, unique values, scaled sums and ratio units come from the formula rather than a business title', () => {
  const count = {title:'监控产线',expression:'COUNT( * )'};
  assert.equal(readingMeasure(count, labels).withUnit, '记录数（条）');
  assert.equal(readingMeasure({...count, unit:'笔'}, labels).unit, '笔');
  assert.equal(readingMeasure({expression:'count_distinct(line)'}, labels).label, '产线去重数');
  assert.equal(readingMeasure({title:'达成排行',expression:'sum(qty) / 1000',unit:'千件'}, labels).withUnit, '实际产量合计 ÷ 1,000（千件）');
  assert.equal(readingMeasure({expression:'qty / plan',format:'percent'},labels).withUnit, '实际产量合计 ÷ 计划产量合计（%）');
  assert.equal(readingMeasure({aggregate:'avg',measure:'qty'},labels).label, '实际产量平均值');
  assert.equal(count.expression, 'COUNT( * )');
});

test('shared chart measures use a unique card name only for the same pinned metric and source', () => {
  const binding = {sharedMetricId:'rev', sharedMetricVersion:4, unit:'千件'};
  const chart = {...widgets[2], ...binding};
  const card = {...widgets[0], ...binding, title:'实际产量', dataBinding:{formId:5}};
  const read = (peers, item = chart) => readingMeasure(item, labels, [], {...page, widgets:[item, ...peers]});
  const otherVersion = {...card, sharedMetricVersion:3, title:'旧版'};
  const otherSource = {...card, dataBinding:{formId:7}, title:'另一工厂'};
  const otherMetric = {...card, sharedMetricId:'plan', title:'计划产量'};
  const result = read([otherVersion, otherSource, otherMetric, card]);
  assert.equal(result.withUnit, '实际产量（千件）');
  assert.equal(result.reference, '共享指标 v4');
  assert.equal(read([card, {...card, title:'实际产量 '}]).label, '实际产量');
  for (const peers of [[], [otherVersion], [otherSource], [otherMetric], [card, {...card, title:'其他口径'}]]) {
    assert.equal(read(peers).withUnit, '数值（千件）');
  }
  assert.equal(read([{...card, sharedMetricVersion:null}], {...chart, sharedMetricVersion:null}).label, '数值');
});

test('date range is derived from actual categories, does not assume ordering and distinguishes gaps', () => {
  const extent = (...names) => dateExtent(names.map(name=>({name})));
  assert.equal(extent('2026-11-25','2026-06-05').gap, true);
  assert.equal(extent('2026-11-25','2026-06-05').text, '2026-06-05 至 11-25');
  assert.equal(extent('2025-12-31','2026-01-01').gap, false);
  assert.equal(extent('2025-12-31','2026-01-01').text, '2025-12-31 至 2026-01-01');
  assert.equal(extent('2026-11-25','夜班'), undefined);
  assert.equal(extent('2026-02-31'), undefined);
});
