const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');

const read = name => fs.readFileSync(path.join(__dirname, '../src/pages/SystemAdmin', name), 'utf8');
function compile(text) {
  return new vm.Script(ts.transpileModule(text, { fileName: 'workspace.tsx', compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
  } }).outputText);
}

// Run the actual page handlers and JSX without mounting the unrelated editors or calling APIs.
function statements(file, component, first, last = first) {
  const source = ts.createSourceFile(file, read(file), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const page = source.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === component);
  const body = page.body.statements.map(node => node.getText(source));
  const index = name => body.findIndex(line => line.startsWith('const ' + name + ' ='));
  assert.ok(index(first) >= 0 && index(last) >= index(first));
  return body.slice(index(first), index(last) + 1).join('\n');
}

test('the compact breakpoint matches both stylesheets and unsubscribes when leaving', () => {
  const media = new EventTarget();
  let stop, snapshot, changes = 0;
  const exports = {};
  compile(read('useCompactWorkspace.ts')).runInNewContext({
    exports, window: { matchMedia(query) {
      assert.equal(query, '(max-width: 1100px)');
      for (const name of ['assembly.css', 'knowledgeWorkspace.css']) assert.ok(read(name).includes('@media ' + query));
      return media;
    } },
    require: () => ({ useSyncExternalStore(subscribe, get) {
      snapshot = get;
      stop = subscribe(() => changes++);
    } }),
  });
  exports.useCompactWorkspace();
  for (const matches of [false, true, false]) {
    media.matches = matches;
    media.dispatchEvent(new Event('change'));
    assert.equal(snapshot(), matches);
  }
  stop();
  media.dispatchEvent(new Event('change'));
  assert.equal(changes, 3);
});

test('crossing the breakpoint transfers only focus lost from the outgoing resource panel', () => {
  const file = 'AppMenuManagement.tsx';
  assert.match(read(file), /<section key=\{compact \? 'picker' : 'list'\} ref=\{bindResourcePanel\}/);
  const document = { body: {}, activeElement: null };
  const bind = compile(statements(file, 'AssemblyWorkspace', 'resourcePanel', 'bindResourcePanel') + '\nbindResourcePanel')
    .runInNewContext({ document, useRef: current => ({ current }), useCallback: fn => fn });
  function panel() {
    const input = { focus(options) { assert.ok(options.preventScroll); document.activeElement = input; } };
    return { input, contains: node => node === input, querySelector: selector => selector === 'input:enabled' ? input : null };
  }
  const search = panel(), select = panel(), editor = {};
  document.activeElement = document.body;
  bind(search);
  assert.equal(document.activeElement, document.body);
  document.activeElement = search.input;
  for (const next of [select, search]) {
    bind(null);
    document.activeElement = document.body;
    bind(next);
    assert.equal(document.activeElement, next.input);
  }
  document.activeElement = editor;
  bind(null);
  bind(select);
  assert.equal(document.activeElement, editor);
  bind(null);
  document.activeElement = document.body;
  bind(search);
  assert.equal(document.activeElement, document.body);
  document.activeElement = search.input;
  bind(null);
  document.activeElement = editor;
  bind(select);
  assert.equal(document.activeElement, editor);
});

const picker = compile([
  statements('AppMenuManagement.tsx', 'AppMenuManagement', 'confirmSwitch'),
  'const onSwitch = confirmSwitch;',
  statements('AppMenuManagement.tsx', 'AssemblyWorkspace', 'selectForm', 'picker'),
  'picker.props.children',
].join('\n'));

for (const businessData of [true, false]) test(`${businessData ? 'form' : 'app'} picker searches names and respects discard, save and creation guards`, () => {
  const events = [];
  let confirm;
  const forms = [{ id: '2', name: 'A 表单' }, { id: '7', name: 'B 表单' }];
  const apps = [{ id: 2, name: 'A 应用' }, { id: 7, name: 'B 应用' }];
  const render = (busy = false) => picker.runInNewContext({
    require, exports: {}, Button: 'button', Select: 'select', Dropdown: 'dropdown', PlusOutlined: 'i', MoreOutlined: 'i',
    compact: true, businessData, apps, forms, selectedForm: forms[0], selectedAppId: apps[0].id, propertyTarget: 'menu',
    busy, dirty: true, propertySaving: busy, menuBusy: busy, menuSyncing: false, menuClipboard: null,
    appOrder: [2, 7], canReorderApps: !busy, Modal: { confirm: options => { confirm = options; } },
    discardSettings: () => events.push('discard'), setPropertyTarget: target => events.push(target),
    onCreateForm: () => events.push('new form'), onCreateApp: () => events.push('new app'),
    onOpenFormConfig: id => events.push(id), onSelectApp: id => events.push(id),
  });
  const [select, add, actions] = render();
  const { options, value, showSearch, filterOption, onSelect } = select.props;
  assert.equal(showSearch, true);
  assert.equal(value, options[0].value);
  assert.equal(filterOption(' b ', options[1]), true);
  assert.equal(filterOption(' b ', options[0]), false);
  onSelect(options[1].value);
  assert.deepEqual(events, []); // No switch when the confirmation is dismissed.
  assert.equal(confirm.cancelText, '继续编辑');
  confirm.onOk();
  assert.deepEqual(events, businessData ? ['discard', '7'] : ['discard', 7, 'app']);
  events.length = 0;
  add.props.onClick();
  assert.deepEqual(events, []);
  confirm.onOk();
  assert.deepEqual(events, businessData ? ['discard', 'new form'] : ['discard', 'new app', 'app']);
  if (!businessData) assert.equal(actions.props.menu.items.find(item => item.key === 'up').disabled, true);
  const [saving, creating] = render(true);
  assert.ok(saving.props.disabled && creating.props.disabled);
});

const panels = compile([
  statements('KnowledgeCenter.tsx', 'KnowledgeCenter', 'compact', 'goToHeading'),
  '({ libraryVisible, inspectorVisible, setDesktopLibrary, setPanel, panelClose, openDocument, goToHeading, libraryTrigger, inspectorTrigger, closeButton, readerRef })',
].join('\n'));

test('knowledge page binds both reader actions, isolates covered controls and honors reduced motion', () => {
  const page = read('KnowledgeCenter.tsx');
  assert.match(page, /<KnowledgeExplorer[^>]+onOpen=\{openDocument\}/);
  assert.match(page, /onClick=\{\(\) => goToHeading\(item\.id\)\}/);
  assert.match(page, /className="knowledge-main-panel".*overlay.*inert/);
  assert.match(read('knowledgeWorkspace.css'), /prefers-reduced-motion: reduce\)\s*\{\s*\.knowledge-vault \.knowledge-note-content\s*\{\s*scroll-behavior: auto/);
});

function reader(width) {
  const state = [], refs = [], focus = [], events = [];
  let escape;
  const window = {
    innerWidth: width,
    addEventListener(name, fn) { if (name === 'keydown') escape = fn; },
    removeEventListener(name, fn) { if (escape === fn) escape = undefined; },
  };
  const body = new class Element { closest() { return null; } }();
  const render = (size = window.innerWidth, commandOpen = false) => {
    window.innerWidth = size;
    let index = 0, ref = 0;
    const effects = [];
    const result = panels.runInNewContext({
      require, exports: {}, window, document: { body }, Element: body.constructor, commandOpen,
      Button: 'button', CloseOutlined: 'i', useCompactWorkspace: () => size <= 1100,
      useState(initial) {
        const slot = index++;
        if (!(slot in state)) state[slot] = initial;
        return [state[slot], next => { state[slot] = typeof next === 'function' ? next(state[slot]) : next; }];
      },
      useRef: current => refs[ref++] ??= { current },
      useEffect: fn => effects.push(fn), useLayoutEffect: fn => effects.push(fn),
      setSelectedDocumentId: id => events.push(id), setMode: value => events.push(value),
      requestAnimationFrame: fn => fn(),
    });
    for (const key of ['libraryTrigger', 'inspectorTrigger', 'closeButton']) {
      result[key].current = { focus: () => focus.push(key) };
    }
    result.readerRef.current = { querySelector: selector => ({ scrollIntoView: () => events.push(selector) }) };
    escape = undefined;
    effects.forEach(fn => fn());
    return result;
  };
  return { render, focus, events, escape: () => escape?.({ key: 'Escape', target: body, preventDefault() {} }) };
}

test('compact knowledge panels close on Escape, document selection and outline navigation and return focus', () => {
  const page = reader(390);
  const cold = page.render();
  assert.ok(!cold.libraryVisible && !cold.inspectorVisible);
  cold.setPanel('library');
  const library = page.render();
  assert.ok(library.libraryVisible && !library.inspectorVisible);
  assert.equal(page.focus.at(-1), 'closeButton');
  library.openDocument('current');
  assert.equal(page.render().libraryVisible, false);
  assert.equal(page.focus.at(-1), 'libraryTrigger');
  cold.setPanel('inspector');
  page.render(768, true); // Escape belongs to the search modal.
  page.escape();
  assert.equal(page.render().inspectorVisible, true);
  page.escape();
  assert.equal(page.render().inspectorVisible, false);
  assert.equal(page.focus.at(-1), 'inspectorTrigger');
  cold.setPanel('inspector');
  page.render().goToHeading('step-3');
  assert.equal(page.render().inspectorVisible, false);
  assert.deepEqual(page.events, ['current', 'original', 'original', '#step-3']);
});

test('desktop visibility survives resizing without reopening a compact overlay', () => {
  const page = reader(1280);
  const desktop = page.render();
  assert.ok(desktop.libraryVisible && desktop.inspectorVisible);
  desktop.setDesktopLibrary(false);
  const narrow = page.render(1100);
  assert.ok(!narrow.libraryVisible && !narrow.inspectorVisible);
  narrow.setPanel('library');
  page.render().panelClose.props.onClick();
  assert.equal(page.render().libraryVisible, false);
  narrow.setPanel('inspector');
  assert.equal(page.render().inspectorVisible, true);
  const wide = page.render(1101);
  assert.ok(!wide.libraryVisible && wide.inspectorVisible);
  assert.equal(page.render(390).inspectorVisible, false);
});
