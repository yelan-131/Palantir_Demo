const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');
const ts = require('typescript');

const flush = () => new Promise(resolve => setImmediate(resolve));
const compiled = new Map();

// Replay mount effects before microtasks, as React StrictMode does. Expose only
// the component's rendered controls, with a controllable clock and API.
function dashboard(file, api = {}) {
  const hooks = [], timers = new Set(), intervals = new Set();
  let index, effects, now = 0;
  const window = Object.assign(new EventTarget(), {
    setTimeout: fn => timers.add(fn) && fn, clearTimeout: fn => timers.delete(fn),
    setInterval: fn => intervals.add(fn) && fn, clearInterval: fn => intervals.delete(fn),
  });
  const document = Object.assign(new EventTarget(), {hidden: false});
  const useRef = current => hooks[index++] ??= {current};
  const useMemo = (create, deps) => {
    const slot = useRef();
    if (!slot.deps || deps.some((dep, i) => !Object.is(slot.deps[i], dep))) {
      slot.deps = deps;
      slot.current = create();
    }
    return slot.current;
  };
  const useEffect = (start, deps) => {
    const slot = useRef();
    useMemo(() => effects.push({slot, start}), deps);
  };
  const react = {
    useRef, useMemo, useEffect, useLayoutEffect: useEffect, useCallback: (fn, deps) => useMemo(() => fn, deps),
    useState: initial => {
      const state = useRef(initial);
      return [state.current, value => { state.current = typeof value === 'function' ? value(state.current) : value; }];
    },
  };
  const jsx = (type, props, key) => ({type, props, key});
  const imports = {
    react: {...react, default: react}, 'react/jsx-runtime': {jsx, jsxs: jsx},
    antd: new Proxy({message: {warning() {}, error() {}}, DatePicker: {}}, {get: (obj, key) => obj[key] || key}),
    'react-router-dom': {useNavigate() {}, useParams: () => ({})},
    '@/components/RefreshButton': {default: 'RefreshButton'},
    '@/components/AiChatWidget/workspaceReadiness': {useReportWorkspaceReadiness() {}},
    '@/components/ShellPageTitle': {useShellPageTitle() {}},
    '@/stores/authStore': {useAuthStore: () => 'current-account'},
    '../../theme/techWhite': {TECH_WHITE_PALETTE: {}}, '@/services/api': api,
  };
  function load(path) {
    if (!compiled.has(path)) compiled.set(path, ts.transpileModule(readFileSync(join(__dirname, '../src', path), 'utf8'), {
      compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX},
    }).outputText);
    const exports = {};
    class Clock extends Date { static now() { return now; } }
    runInNewContext(compiled.get(path), {exports, require: name => imports[name] || {}, window, document, queueMicrotask, Date: Clock});
    return exports;
  }
  imports['@/utils/refresh'] = load('utils/refresh.ts');
  imports['@/utils/deferEffect'] = load('utils/deferEffect.ts');
  imports['./analyticsExploration'] = load('pages/AppPrograms/analyticsExploration.ts');
  imports['./analyticsWidgetAppearance'] = load('pages/AppPrograms/analyticsWidgetAppearance.ts');
  const Component = load('pages/' + file + '.tsx').default;
  const unmount = () => hooks.forEach(slot => slot.stop?.());
  function render(props, replay = false) {
    index = 0; effects = [];
    let tree = Component(props);
    if (typeof tree.type === 'function') tree = tree.type(tree.props);
    const commit = () => effects.forEach(({slot, start}) => { slot.stop?.(); slot.stop = start(); });
    commit();
    if (replay) commit();
    return tree;
  }
  return {
    render, unmount, window, document,
    tick(ms = 200) {
      now += ms;
      for (const fn of [...timers]) { timers.delete(fn); fn(); }
      intervals.forEach(fn => fn());
    },
  };
}

function control(node, type) {
  if (Array.isArray(node)) return node.map(child => control(child, type)).find(Boolean);
  if (node?.type === type) return node.props;
  return node?.props && control(node.props.children, type);
}

const program = {id: 'production-overview'};
const analyticsDesign = {globalFilters: ['shift'], datasets: [{id: 'line', refreshMode: 'scheduled', refreshInterval: 10}]};
const data = value => ({filterOptions: {shift: [value]}});

test('program entry and hydrated canvas do not repeat the initial read, while preview and explicit refresh still run', async () => {
  let reads = 0;
  const entry = dashboard('AppPrograms/index', {getAppProgramData: async () => {
    reads++;
    return {data: {form: {code: program.id, kind: 'analysis'}, analyticsDesign, analyticsData: data('first')}};
  }});
  const route = {programId: program.id};
  entry.render(route, true);
  await flush();
  const {payload} = entry.render(route).props;
  const page = dashboard('AppPrograms/AnalyticsDashboard');
  const props = {program, payload, requestData: async () => { reads++; return data('next'); }};
  page.render(props, true);
  page.tick();
  assert.equal(reads, 1);
  assert.equal(control(page.render(props), 'Select').options[0].value, 'first');
  props.preview = true;
  props.payload = {analyticsDesign};
  page.render(props); page.tick(); await flush();
  assert.equal(reads, 2);
  props.payload = {analyticsDesign: {...analyticsDesign, style: {gridSize: 32}}};
  props.requestData = async () => { reads++; return data('new'); };
  page.render(props); page.tick();
  assert.equal(reads, 2);
  props.refreshKey = 1;
  page.render(props); page.tick(); await flush();
  assert.equal(reads, 3);
  page.unmount(); entry.unmount();
});

test('a manual refresh absorbs the pending startup timer and stale filters cannot replace the active result', async () => {
  const page = dashboard('AppPrograms/AnalyticsDashboard');
  const reads = [];
  const props = {program, payload: {analyticsDesign}, requestData: (query, current) => new Promise(resolve => reads.push({query, current, resolve}))};
  const refresh = control(page.render(props, true), 'Button').onClick;
  refresh(); refresh(); page.tick();
  assert.equal(reads.length, 1);
  control(page.render(props), 'Select').onChange('night');
  page.render(props); page.tick();
  assert.equal(reads.length, 2);
  assert.equal(reads[1].query.filters.shift, 'night');
  assert.equal(reads[0].current(), false);
  assert.equal(reads[1].current(), true);
  reads[1].resolve(data('new')); await flush();
  reads[0].resolve(data('stale')); await flush();
  assert.equal(control(page.render(props), 'Select').options[0].value, 'new');
  page.unmount();
});

test('an empty initial response loads once, and manual datasets remain manual on return', async () => {
  const page = dashboard('AppPrograms/AnalyticsDashboard');
  const design = {...analyticsDesign, datasets: [{id: 'line', refreshMode: 'manual'}]};
  let reads = 0;
  const props = {program, payload: {analyticsDesign: design}, requestData: async () => { reads++; return data('manual'); }};
  page.render(props, true); page.tick(); await flush();
  assert.equal(reads, 1);
  page.window.dispatchEvent(new Event('blur'));
  page.tick(120000);
  page.window.dispatchEvent(new Event('focus'));
  assert.equal(reads, 1);
  control(page.render(props), 'Button').onClick(); await flush();
  assert.equal(reads, 2);
  page.unmount();
});

test('window return runs only due datasets once, without blanking the canvas or overlapping slow requests', async () => {
  const page = dashboard('AppPrograms/AnalyticsDashboard');
  const reads = [];
  const props = {program, payload: {analyticsDesign, analyticsData: data('first')}, requestData: () => new Promise(resolve => reads.push(resolve))};
  page.render(props, true);
  const hide = hidden => { page.document.hidden = hidden; page.document.dispatchEvent(new Event('visibilitychange')); };
  const focus = () => page.window.dispatchEvent(new Event('focus'));
  focus(); hide(true); page.tick(11000);
  assert.equal(reads.length, 0);
  hide(false); focus(); page.tick(11000);
  assert.equal(reads.length, 1);
  assert.equal(control(page.render(props), 'Spin').spinning, false);
  reads[0](data('fresh')); await flush(); page.tick(1000);
  assert.equal(reads.length, 1);
  page.unmount(); hide(true); page.tick(11000); hide(false); focus();
  assert.equal(reads.length, 1);
});

test('production fallback reads four sources once, keeps charts mounted and drops denied data', async () => {
  let reads = 0;
  const empty = async () => { reads++; return {data: []}; };
  const overview = {factories: {count: 3}, equipment: {}, production_lines: {}, work_orders: {}, quality: {}};
  let status = 0;
  const page = dashboard('Dashboard/index', {getOEE: empty, getAlerts: empty, getProductionStats: empty, getOverview: async () => {
    reads++;
    if (status) throw {response: {status}};
    return {data: overview};
  }});
  page.render({}, true); await flush();
  assert.equal(reads, 4);
  const refresh = control(page.render(), 'RefreshButton').onRefresh;
  status = 503;
  const pending = refresh();
  assert.equal(control(page.render(), 'RefreshButton').busy, true);
  await Promise.all([refresh(), pending]);
  assert.equal(reads, 8);
  assert.equal(control(page.render(), 'Statistic').value, 3);
  status = 403;
  assert.equal(await refresh(), false);
  assert.equal(control(page.render(), 'Statistic').value, 0);
  page.unmount();
});
