const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');

// Run the production drawer, exit guard and form callbacks with no DOM or API client.
function load(file, imports) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const { outputText } = ts.transpileModule(source, { fileName: file, compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
  } });
  const exports = {};
  vm.runInNewContext(outputText, { exports, require: name => imports[name] });
  return exports;
}

function mount(mode = 'managed') {
  let cursor, nodes, routeBlocker;
  const state = [];
  const react = {
    useState(initial) {
      const i = cursor++;
      if (!(i in state)) state[i] = typeof initial === 'function' ? initial() : initial;
      return [state[i], next => { state[i] = typeof next === 'function' ? next(state[i]) : next; }];
    },
    useRef(value) { return state[cursor++] ??= { current: value }; },
    useEffect() {},
  };
  const element = (type, props) => {
    nodes.push({ type, props });
    return { type, props };
  };
  const imports = {
    react,
    'react/jsx-runtime': { jsx: element, jsxs: element },
    'react-router-dom': { useBlocker(predicate) { routeBlocker = predicate; return { state: 'unblocked' }; } },
    antd: { Form: { Item: 'Form.Item' }, Drawer: 'Drawer', Button: 'Button', Tag: 'Tag', Alert: 'Alert' },
    './model': {},
  };
  imports['./useDiscardChanges'] = load('hooks/useDiscardChanges.tsx', imports);
  imports['@/hooks/useEditorExit'] = load('hooks/useEditorExit.ts', imports);
  const PolicyEditor = load('pages/DatabaseOperations/PolicyEditor.tsx', imports).default;
  const policy = { hot_months: 6, review_after_months: 12, batch_months: 3, enabled: true, hold_months: [] };
  const view = {
    closed: 0, writes: [], busy: false, success: true,
    render() {
      cursor = 0;
      nodes = [];
      PolicyEditor({
        data: { control: { policy, mode, revision: 'rev-1' }, inventory: { months: [] } },
        busy: view.busy, onClose: () => view.closed++,
        onSave: async (value, revision) => { view.writes.push({ value, revision }); return view.success; },
      });
      view.drawer = nodes.find(n => n.type === 'Drawer').props;
      view.dialog = nodes.find(n => n.type === imports['./useDiscardChanges'].DiscardChangesDialog).props;
      view.blocked = routeBlocker({ currentLocation: { pathname: '/admin/database-operations' }, nextLocation: { pathname: '/admin/audit' } });
      view.error = nodes.find(n => n.type === 'Alert' && n.props.type === 'error')?.props.message;
    },
    field: id => nodes.find(n => n.props.id === id).props,
    button: name => nodes.find(n => n.type === 'Button' && n.props.children === name)?.props,
    tag: name => nodes.find(n => n.type === 'Tag' && n.props.children === name)?.props,
  };
  view.render();
  return view;
}

test('reverting numeric and switch changes permits exit without a prompt', () => {
  const v = mount();
  assert.equal(v.blocked, false);
  v.field('hot_months').onChange(7);
  v.render();
  assert.equal(v.blocked, true);
  v.field('ops-enabled').onChange(false);
  v.render();
  v.field('hot_months').onChange(6);
  v.render();
  assert.equal(v.blocked, true);
  v.field('ops-enabled').onChange(true);
  v.render();
  assert.equal(v.blocked, false);
  v.drawer.onClose();
  v.render();
  assert.equal(v.dialog.open, false);
  assert.equal(v.drawer.open, false);
  assert.equal(v.closed, 0);
  v.drawer.afterOpenChange(false);
  assert.equal(v.closed, 1);
});

test('continue retains the draft; explicit discard only unmounts after the drawer finishes leaving', () => {
  const v = mount();
  v.field('batch_months').onChange(5);
  v.render();
  v.button('取消').onClick();
  v.render();
  assert.ok(v.dialog.open && v.drawer.open);
  assert.equal(v.drawer.keyboard, false);
  assert.equal(v.drawer.maskClosable, false);
  v.dialog.onContinue();
  v.render();
  assert.equal(v.dialog.open, false);
  assert.equal(v.field('batch_months').value, 5);
  v.drawer.onClose();
  v.render();
  v.dialog.onDiscard();
  v.render();
  assert.equal(v.drawer.open, false);
  assert.equal(v.field('batch_months').value, 5);
  v.drawer.afterOpenChange(true);
  assert.equal(v.closed, 0);
  v.drawer.afterOpenChange(false);
  assert.equal(v.closed, 1);
  assert.equal(v.writes.length, 0);
});

test('pending and added months are protected; removing the addition restores the original preview', () => {
  const v = mount('preview');
  assert.equal(v.button('保存策略'), undefined);
  v.field('ops-month').onChange({ target: { value: '2025-03' } });
  v.render();
  assert.equal(v.blocked, true);
  assert.equal(v.button('下载策略').disabled, true);
  v.button('添加').onClick();
  v.render();
  assert.equal(v.field('ops-month').value, '');
  assert.equal(v.blocked, true);
  v.tag('2025-03').onClose();
  v.render();
  assert.equal(v.blocked, false);
  assert.equal(v.writes.length, 0);
});

test('busy blocks closing; an unconfirmed save preserves the draft, and success exits only after animation', async () => {
  const v = mount();
  v.field('hot_months').onChange(8);
  v.busy = true;
  v.render();
  assert.equal(v.button('取消').disabled, true);
  v.drawer.onClose();
  v.busy = false;
  v.render();
  assert.equal(v.drawer.open, true);
  assert.equal(v.dialog.open, false);
  v.success = false;
  await v.button('保存策略').onClick();
  v.render();
  assert.ok(v.error && v.drawer.open && v.blocked);
  assert.equal(v.field('hot_months').value, 8);
  assert.equal(v.writes[0].revision, 'rev-1');
  assert.equal(v.closed, 0);
  v.success = true;
  await v.button('保存策略').onClick();
  v.render();
  assert.equal(v.writes[1].value.hot_months, 8);
  assert.equal(v.drawer.open, false);
  assert.equal(v.dialog.open, false);
  assert.equal(v.closed, 0);
  v.drawer.afterOpenChange(false);
  assert.equal(v.closed, 1);
});
