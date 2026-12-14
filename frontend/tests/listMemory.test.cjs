const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
function compile(code, context) {
  const exports = {};
  const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
  vm.runInNewContext(ts.transpileModule(code, { compilerOptions }).outputText, { exports, ...context });
  return exports;
}

function mount(selector = '.audit-event-table .ant-table-body') {
  const slots = [], events = new Map();
  let cursor, memory, cleanup, mutate, resize, location;
  let subscribedClasses = false;
  const rowArea = new class {
    top = 0;
    get scrollTop() { return this.clientHeight ? this.top : 0; }
    set scrollTop(value) { if (this.clientHeight) this.top = value; }
    scrollLeft = 0;
    clientHeight = 200;
    active = true;
    matches(name) { return this.active && name === selector; }
  }();
  const main = {
    querySelector: name => rowArea.matches(name) ? rowArea : null,
    addEventListener: (name, fn) => events.set(name, fn),
    removeEventListener: (name, fn) => { if (events.get(name) === fn) events.delete(name); },
  };
  const react = {
    createContext: () => ({ Provider: 'provider' }), useContext: () => memory,
    useState: init => [slots[cursor++] ??= init()],
    useLayoutEffect: start => { cleanup = start() ?? cleanup; },
  };
  const hooks = compile(source('hooks/useListMemory.tsx'), {
    require: key => key === 'react' ? react : { useLocation: () => location, jsx: (_, props) => props },
    URLSearchParams, HTMLElement: rowArea.constructor, document: { getElementById: () => main },
    MutationObserver: class {
      constructor(fn) { this.fn = fn; }
      observe(_, config) { mutate = this.fn; subscribedClasses = config.attributeFilter?.includes('class'); }
      disconnect() { if (mutate === this.fn) mutate = undefined; }
    },
    ResizeObserver: class {
      constructor(fn) { this.fn = fn; }
      observe() { resize = this.fn; }
      disconnect() { resize = undefined; }
    },
  });
  const visit = (search = '') => {
    cleanup?.();
    cursor = 0; // Deliberately keep the same scroll container across locations.
    location = { pathname: '/admin/audit', search };
    memory = hooks.ListMemoryProvider({}).value;
  };
  visit();
  return {
    hooks, visit, events, rowArea, get observing() { return Boolean(mutate); },
    activate() { rowArea.active = true; if (subscribedClasses) mutate?.(); },
    get resize() { return resize; },
    scroll(y) { rowArea.scrollTop = y; events.get('scroll')({ target: rowArea }); },
    update: () => mutate?.(), dispose: () => cleanup(),
  };
}

test('return restores the active tab only after its table is ready, then releases listeners', () => {
  const ui = mount();
  ui.scroll(1051.5);
  ui.visit('?tab=other');
  assert.equal(ui.rowArea.scrollTop, 0);
  ui.scroll(52);
  ui.rowArea.clientHeight = 0;
  ui.visit();
  ui.scroll(0); // layout event during the loading state
  ui.rowArea.clientHeight = 200;
  ui.update();
  assert.equal(ui.rowArea.scrollTop, 1051.5);
  assert.equal(ui.observing, false);
  ui.visit('?tab=other');
  assert.equal(ui.rowArea.scrollTop, 52);
  ui.dispose();
  assert.equal(ui.events.size, 0);
});

test('manual scrolling and rapid navigation cancel an outstanding restoration', () => {
  const ui = mount();
  ui.scroll(123);
  ui.visit('?tab=other');
  ui.rowArea.clientHeight = 0;
  ui.visit();
  assert.equal(ui.observing, true);
  ui.rowArea.clientHeight = 200;
  ui.visit('?tab=other');
  assert.equal(ui.observing, false);
  ui.rowArea.clientHeight = 0;
  ui.visit();
  ui.events.get('wheel')();
  ui.rowArea.clientHeight = 200;
  ui.scroll(42);
  ui.update();
  assert.equal(ui.rowArea.scrollTop, 42);
  ui.visit('?tab=other');
  ui.visit();
  assert.equal(ui.rowArea.scrollTop, 42);
  ui.dispose();
});

test('a reused list resets for a new source, then restores on a CSS-only height change', () => {
  const ui = mount('.workflow-approval-list');
  ui.visit('?source_form_id=2&source_record_id=10');
  ui.scroll(125);
  ui.rowArea.clientHeight = 0;
  ui.visit('?source_form_id=2&source_record_id=11');
  ui.rowArea.clientHeight = 280;
  ui.resize();
  assert.equal(ui.rowArea.scrollTop, 0);
  ui.rowArea.clientHeight = 0;
  ui.visit('?source_form_id=2&source_record_id=10');
  ui.rowArea.clientHeight = 280;
  ui.resize();
  assert.equal(ui.rowArea.scrollTop, 125);
  assert.equal(ui.resize, undefined);
  assert.equal(ui.observing, false);
  ui.dispose();
});

test('a retained identity directory restores when only the tab class changes', () => {
  const ui = mount('.identity-access-workspace .ant-tabs-tabpane-active .identity-record-scroll');
  ui.visit('?tab=users');
  ui.scroll(240);
  ui.visit('?tab=roles');
  ui.rowArea.active = false;
  ui.visit('?tab=users');
  assert.equal(ui.rowArea.scrollTop, 0);
  ui.activate();
  assert.equal(ui.rowArea.scrollTop, 240);
  assert.equal(ui.resize, undefined);
  assert.equal(ui.observing, false);
  ui.dispose();
});

test('applied controls stay inside the provider and a revoked or embedded view has no snapshot', () => {
  const { hooks, visit } = mount();
  const item = hooks.useListSnapshot('business-list:orders');
  item.save({ page: 3, search: 'applied' });
  hooks.useListSnapshot(undefined).save({ page: 9 });
  visit('?tab=another');
  assert.equal(hooks.useListMemory('business-list:orders', () => ({ page: 1 }))[0].page, 3);
  assert.equal(hooks.useListSnapshot(undefined).read(), undefined);
  assert.equal(mount().hooks.useListSnapshot('business-list:orders').read(), undefined);
  item.clear();
  assert.equal(item.read(), undefined);
});

test('workspace transitions start at the interrupted position and honor reduced motion', () => {
  const app = source('App.tsx');
  const code = app.slice(app.indexOf('function WorkspaceRoutes('), app.indexOf('function FormSettingsEntry('));
  const previous = {}, moves = [];
  let left = 0, reduced = false, location, cleanup, loading = false, resume;
  const layout = {
    get offsetLeft() { return left; },
    classList: { contains: () => !left }, closest: () => null,
    animate(frames) {
      moves.push(frames[0].transform);
      return { playState: 'running', cancel() {} };
    },
  };
  const surface = {
    animate() { moves.push('content'); },
    closest: () => layout,
    querySelector: selector => selector === '.shell-page-loading' ? loading : { animate() { moves.push('tab'); } },
  };
  const { WorkspaceRoutes } = compile('export ' + code, {
    require: () => ({ jsx() {} }), URLSearchParams, useLocation: () => location,
    useReducedMotion: () => reduced, useRef: () => previous,
    React: { useLayoutEffect: fn => { cleanup = fn(); } },
    window: { innerWidth: 1280 }, document: { querySelector: () => surface, documentElement: { dataset: {} } },
    MutationObserver: class {
      constructor(fn) { this.fn = fn; }
      observe() { resume = this.fn; }
      disconnect() { resume = undefined; }
    },
    getComputedStyle: () => ({ transform: 'matrix(1,0,0,1,-80,0)' }),
    DOMMatrixReadOnly: class { m41 = -80; },
  });
  function go(pathname, offset, search = '') {
    cleanup?.();
    location = { pathname, search };
    left = offset;
    WorkspaceRoutes({});
  }
  go('/scheduler', 0);
  go('/admin/audit', 208);
  go('/scheduler', 0);
  reduced = true;
  go('/admin/audit', 208);
  assert.deepEqual(moves, ['translateX(-208px)', 'translateX(128px)']);
  go('/data-center/assets', 208, '?view=connections');
  reduced = false;
  loading = true;
  go('/data-center/assets', 208, '?view=pipelines');
  resume();
  assert.equal(moves.length, 2);
  loading = false;
  resume();
  assert.equal(resume, undefined);
  assert.deepEqual(moves, ['translateX(-208px)', 'translateX(128px)', 'tab']);
  loading = true;
  go('/data-center/assets', 208, '?view=data');
  reduced = true;
  go('/data-center/assets', 208, '?view=connections');
  assert.equal(resume, undefined);
  assert.equal(moves.length, 3);
  reduced = false;
  go('/scheduler', 0);
  assert.equal(moves.length, 3);
  loading = false;
  resume();
  assert.equal(resume, undefined);
  assert.deepEqual(moves.slice(3), ['content']);
});
