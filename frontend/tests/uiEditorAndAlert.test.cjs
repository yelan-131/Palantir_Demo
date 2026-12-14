const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const { renderToStaticMarkup } = require('react-dom/server');

function load(file, fragment, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
  const output = ts.transpileModule(fragment(source), { compilerOptions, fileName: file }).outputText;
  const exports = {};
  vm.runInNewContext(output, { exports, require, ...globals });
  return exports;
}

function editor() {
  const slots = [];
  const browser = new EventTarget();
  const effects = [];
  let index;
  const react = {
    useCallback: fn => fn,
    useRef: current => slots[index++] ??= { current },
    useState(value) {
      const i = index++;
      if (!(i in slots)) slots[i] = value;
      return [slots[i], next => { slots[i] = next; }];
    },
    useEffect(start) { effects.push(start()); },
  };
  const hooks = load('hooks/useDiscardChanges.tsx', s => s, {
    require: id => id === 'react' ? react : id === 'antd' ? {} : require(id),
    window: browser, document: new EventTarget(),
  });
  const actions = [];
  return {
    actions,
    browser,
    render(busy = false) {
      for (const stop of effects.splice(0)) stop?.();
      index = 0;
      const fields = hooks.useFormChanges();
      const guard = hooks.useDiscardChanges({ open: true, dirty: fields.dirty, busy, onDiscard: () => actions.push('close') });
      return { ...fields, ...guard, dialog: guard.discardDialog.props };
    },
  };
}

test('an unchanged form still guards browser unload while a write is pending', () => {
  const page = editor();
  // Node's Event has a read-only returnValue, browsers expose a writable BeforeUnloadEvent.
  class BeforeUnload extends Event { returnValue = ''; }
  const unloadAllowed = () => page.browser.dispatchEvent(new BeforeUnload('beforeunload', { cancelable: true }));
  page.render(true);
  assert.equal(unloadAllowed(), false);
  page.render(false);
  assert.equal(unloadAllowed(), true);
});

test('editing then reverting defaults, empty values and nested arrays is a clean exit', () => {
  const page = editor();
  const initial = { enabled: false, optional: null, rules: [{ name: 'one', count: 0 }] };
  page.render().capture(initial);
  initial.rules[0].count = 1;
  page.render().track(initial);
  assert.equal(page.render().dirty, true);
  page.render().track({ rules: [{ count: 0, name: 'one' }], optional: '', unused: [], enabled: false });
  assert.equal(page.render().dirty, false);
  page.render().requestClose();
  assert.deepEqual(page.actions, ['close']);
});

test('switching tenant is deferred, cancellation forgets the target and saving blocks discard', () => {
  const page = editor();
  page.render().capture({ name: 'initial' });
  page.render().track({ name: 'edited' });
  page.render().requestDiscard(() => page.actions.push('switch'));
  assert.equal(page.render().confirming, true);
  page.render().requestClose();
  page.render(true).dialog.onDiscard();
  assert.deepEqual(page.actions, []);
  page.render().dialog.onContinue();
  assert.equal(page.render().dirty, true);
  page.render().requestClose();
  page.render().dialog.onDiscard();
  assert.deepEqual(page.actions, ['close']);
});

function alertLead(columns, disableRowAction = false) {
  const globals = {
    fields: columns.map(field_name => ({ field_name, field_type: 'string' })),
    platformForm: { code: 'alert-center' }, listFields: columns,
    tableConfigColumns: columns.map(fieldName => ({ fieldName })),
    referenceLabels: {}, sortState: {}, viewConfig: undefined, toolbarTargetId: undefined,
    APPROVAL_STATUS_FIELD: '_approval', isRecordMetadataField: () => false,
    FieldProtection: ({ children }) => children, disableRowAction,
  };
  const { first } = load('pages/DynamicPage/index.tsx', source =>
    source.slice(source.indexOf('  const statusTones:'), source.indexOf('  const openDetail = async')) +
    '\nexport const first = tableColumns[0]', globals);
  return row => renderToStaticMarkup(first.render(row[columns[0]], row));
}

test('read-only and empty first columns still show authorized alert context without reordering', () => {
  const columns = Object.freeze(['owner', 'level', 'status']);
  const row = { owner: null, level: '严重', status: '待处理', due_at: 'never-render' };
  for (const readOnly of [true, false]) {
    const render = alertLead(columns, readOnly);
    const html = render(row);
    assert.match(html, /严重/);
    assert.match(html, /待处理/);
    assert.doesNotMatch(html, /never-render|<button/);
    for (const level of [undefined, { masked: true }, { visible: false }, { copyMode: 'disabled' }, { copyMode: 'maskedCopy' }]) {
      const restricted = render({ ...row, _fieldStates: { status: {}, level } });
      assert.doesNotMatch(restricted, /严重/);
      assert.match(restricted, /待处理/);
    }
  }
});
