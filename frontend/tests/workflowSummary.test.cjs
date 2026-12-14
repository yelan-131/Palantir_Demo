const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const ts = require('typescript');

// Exercise the real workspace entry and its widget handlers with an isolated router and API.
function workspace(dataset) {
  const hooks = [], props = [], routes = [];
  let cursor, effects, reads = 0;
  const useRef = current => hooks[cursor++] ??= { current };
  const useMemo = (create, deps) => {
    const slot = useRef();
    if (!slot.deps || deps.some((value, i) => !Object.is(slot.deps[i], value))) {
      slot.deps = deps;
      slot.current = create();
    }
    return slot.current;
  };
  const react = {
    useRef, useMemo, useCallback: (fn, deps) => useMemo(() => fn, deps),
    useState(initial) {
      const slot = useRef(typeof initial === 'function' ? initial() : initial);
      return [slot.current, value => { slot.current = typeof value === 'function' ? value(slot.current) : value; }];
    },
    useEffect(start, deps) {
      const slot = useRef();
      useMemo(() => effects.push(() => { slot.stop?.(); slot.stop = start(); }), deps);
    },
  };
  const element = (type, attributes) => {
    if (typeof type === 'function') return type(attributes);
    props.push(attributes);
    return attributes;
  };
  const imports = {
    react, 'react/jsx-runtime': { jsx: element, jsxs: element }, antd: { Empty: {} },
    'react-router-dom': { useNavigate: () => url => routes.push(url) },
    '@/stores/authStore': { useAuthStore: () => ({ id: 1, tenant_id: 2 }) },
    '@/services/api': {
      default: { get: async () => ({ data: {} }) },
      wfListBusinessItems: async () => { reads++; return { data: { data: dataset } }; },
    },
    '@/components/NotificationCenter': { APPROVAL_NOTIFICATIONS_CHANGED: 'approval-change' },
    '@/utils/dateTime': { formatServerShortDateTime: value => value },
  };
  function load(file) {
    const exports = {};
    const source = readFileSync(join(__dirname, '../src', file), 'utf8');
    const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
    runInNewContext(ts.transpileModule(source, { compilerOptions }).outputText, {
      exports, require: key => imports[key] || {}, window: new EventTarget(), queueMicrotask,
    });
    return exports;
  }
  imports['@/utils/deferEffect'] = load('utils/deferEffect.ts');
  imports['./workspaceData'] = load('pages/Workspace/workspaceData.ts');
  const Page = load('pages/Workspace/index.tsx').default;
  async function render() {
    cursor = props.length = 0;
    effects = [];
    Page({});
    effects.forEach(commit => commit());
    await new Promise(setImmediate);
  }
  return { render, routes, find: match => props.find(match), get reads() { return reads; } };
}

test('recent work keeps its category on the way to workflow and a sole active application stays visible', async () => {
  const page = workspace({
    forms: [{ id: 1, name: '普通填报', code: 'normal', approval_configured: false }],
    items: [
      { id: 'record:1:8', title: '普通记录', status: 'draft', form: { id: 1 }, views: ['initiated'] },
      { id: 'workflow:8', title: '审核事项', status: 'running', views: ['initiated'], workflow: { id: 8 } },
      { id: 'workflow:7', title: '已办事项', status: 'done', views: ['processed'], workflow: { id: 7 } },
    ],
  });
  await page.render(); // home binding
  await page.render(); // workflow dataset
  await page.render();
  assert.equal(page.find(p => p.id === 'wh-current-title').children, '审核事项');
  assert.equal(page.find(p => p.className === 'wh-side-item').children[1].children[0].children, '审核事项');
  assert.equal(page.find(p => p.className === 'wh-side-empty'), undefined);
  assert.equal(page.find(p => p.className === 'wh-waiting-count').children.join(''), '审核中 1 项');
  assert.equal(page.find(p => p.className === 'wh-waiting').children[0].children[0].children[1].children, 2);
  assert.equal(page.find(p => p['data-status'] === 'saved').children, '已保存');
  for (const view of ['all', 'initiated', 'processed']) {
    page.find(p => p['aria-label'] === '筛选最近工作').onChange(view);
    await page.render();
    page.find(p => p.children?.[0] === '查看全部记录 ').onClick();
  }
  assert.deepEqual(page.routes, ['/workflow?tab=all', '/workflow?tab=initiated', '/workflow?tab=processed']);
  assert.equal(page.reads, 1);
});
