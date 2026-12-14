const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, imports = {}, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const { outputText } = ts.transpileModule(source, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
  } });
  const exports = {};
  vm.runInNewContext(outputText, { exports, require: key => imports[key] ?? require(key), ...globals });
  return exports;
}

const { currentResult, canKeepPreviousResult } = load('utils/refresh.ts');

test('initial focus is ignored and returning through visibility and focus refreshes once', () => {
  const window = new EventTarget();
  const document = Object.assign(new EventTarget(), { hidden: false });
  const { onWindowReturn } = load('utils/refresh.ts', {}, { document, window });
  let requests = 0;
  const stop = onWindowReturn(() => requests++);
  const focus = () => window.dispatchEvent(new Event('focus'));
  const blur = () => window.dispatchEvent(new Event('blur'));
  const hide = hidden => {
    document.hidden = hidden;
    document.dispatchEvent(new Event('visibilitychange'));
  };
  focus(); hide(false);
  assert.equal(requests, 0);
  blur(); hide(true); hide(false); focus();
  assert.equal(requests, 1);
  hide(true); focus(); hide(false);
  assert.equal(requests, 2);
  blur(); focus();
  assert.equal(requests, 3);
  stop(); blur(); focus();
  assert.equal(requests, 3);
});

test('an immediately discarded mount does not issue requests or swallow later refreshes', async () => {
  const { deferEffect } = load('utils/deferEffect.ts', {}, { queueMicrotask });
  const events = [];
  const mount = () => deferEffect(() => {
    events.push('request');
    return () => events.push('cleanup');
  });
  const discard = mount();
  discard();
  const unmount = mount();
  await Promise.resolve();
  assert.deepEqual(events, ['request']);
  unmount();
  const refresh = mount();
  await Promise.resolve();
  refresh();
  assert.deepEqual(events, ['request', 'cleanup', 'request', 'cleanup']);
});

test('a background refresh keeps the same result only for the current query', () => {
  const query = ['tenant/account', 'page', 3, 'published', 'shift=morning'];
  const result = { key: JSON.stringify(query), value: { items: [] } };
  assert.equal(currentResult(undefined, result.key), undefined);
  assert.equal(currentResult(result, result.key), result.value);
  for (const index of query.keys()) {
    const other = query.slice();
    other[index] = 'changed';
    assert.equal(currentResult(result, JSON.stringify(other)), undefined);
  }
});

test('a failed request cannot retain data on permission, identity or validation errors', () => {
  assert.equal(canKeepPreviousResult(new Error('offline')), true);
  for (const status of [408, 429, 500, 503]) assert.equal(canKeepPreviousResult({ response: { status } }), true);
  for (const status of [400, 401, 403, 404, 409, 422]) assert.equal(canKeepPreviousResult({ response: { status } }), false);
});

test('refresh feedback blocks duplicate requests and only confirms an applied response', async () => {
  let complete = false;
  let timer;
  let cleanup;
  let calls = 0;
  let succeed = false;
  const RefreshButton = load('components/RefreshButton.tsx', {
    antd: { Button: 'button' }, './Icon/ant': { CheckOutlined: 'check', ReloadOutlined: 'reload' },
    react: {
      useState: () => [complete, value => { complete = value; }],
      useEffect: effect => { cleanup?.(); cleanup = effect(); },
    },
  }, { window: {
    setTimeout: callback => { timer = callback; return 1; },
    clearTimeout: () => { timer = undefined; },
  } }).default;
  const render = (props = {}) => RefreshButton({
    busy: false, onRefresh: async () => { calls++; return succeed; }, ...props,
  }).props.children;
  const click = async props => render(props)[0].props.onClick();
  await click({ busy: true });
  await click({ disabled: true });
  assert.equal(calls, 0);
  await click();
  assert.equal(render()[0].props.icon.type, 'reload');
  assert.equal(render()[1].props.children, '');
  succeed = true;
  await click();
  const [button, status] = render();
  assert.equal(button.props.icon.type, 'check');
  assert.equal(status.props.children, '已刷新');
  assert.equal(calls, 2);
  timer();
  assert.equal(render()[0].props.icon.type, 'reload');
  await click();
  render();
  cleanup();
  assert.equal(timer, undefined);
});
