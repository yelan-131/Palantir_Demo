const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const postcss = require('postcss');

const source = file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
function load(file, modules) {
  const exports = {};
  const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX };
  vm.runInNewContext(ts.transpileModule(source(file), { compilerOptions }).outputText, {
    exports, require: key => modules?.[key] ?? require(key),
  });
  return exports;
}

function drawer({ nested = false, reduced = false } = {}) {
  let closing = false;
  const RecordDrawer = load('components/RecordDrawer.tsx', {
    react: {
      createContext: () => ({ Provider: 'provider' }), useContext: () => nested,
      useState: () => [closing, value => { closing = value; }],
    },
    antd: { Drawer: 'drawer' },
    '@/hooks/useReducedMotion': { useReducedMotion: () => reduced },
  }).default;
  return props => RecordDrawer({ open: true, ...props }).props.children.props;
}

test('record close can be declined before motion and commits only after the approved exit', () => {
  const render = drawer();
  const events = [];
  let allow = false;
  const props = {
    onRequestClose: () => { events.push('request'); return allow; },
    onClose: () => events.push('closed'),
  };
  render(props).onClose();
  assert.equal(render(props).open, true);
  render(props).afterOpenChange(false);
  assert.deepEqual(events, ['request']);
  allow = true;
  render(props).onClose();
  assert.equal(render(props).open, false);
  render(props).onClose();
  render(props).afterOpenChange(true);
  assert.deepEqual(events, ['request', 'request']);
  render(props).afterOpenChange(false);
  assert.deepEqual(events, ['request', 'request', 'closed']);
});

test('drawer keeps its close placement, optional disabled button, and static nested state', () => {
  const render = drawer();
  assert.equal(render({}).closable.placement, 'end');
  assert.equal(render({ closable: false }).closable, false);
  assert.equal(render({ closable: { disabled: true } }).closable.disabled, true);
  const nested = drawer({ nested: true, reduced: true });
  const pane = nested({ rootClassName: 'detail', push: { distance: 48 } });
  assert.equal(pane.push, false);
  assert.match(pane.rootClassName, /mf-record-drawer-nested/);
  assert.match(pane.rootClassName, /\bdetail\b/);
  pane.onClose();
  assert.equal(nested({}).open, false);
});

test('both Ant theme variants use the shared timings and preserve reduced-motion completion events', () => {
  const cards = load('theme/cards.ts');
  const { buildAntTheme } = load('theme/antTheme.ts', { './cards': cards, antd: { theme: {} } });
  const motion = postcss.parse(source('theme/motion.css'));
  const normal = {}, reduced = {};
  motion.walkRules(':root', rule => {
    const values = rule.parent.params === '(prefers-reduced-motion: reduce)' ? reduced : normal;
    rule.walkDecls(decl => { values[decl.prop] = decl.value; });
  });
  for (const [key, duration] of Object.entries({ fast: 120, standard: 180, modal: 200, drawer: 240 })) {
    assert.equal(normal[`--ui-motion-${key}`], duration + 'ms');
  }
  for (const card of cards.THEME_CARDS) for (const variant of ['root', 'canon']) {
    const { token, components } = buildAntTheme(card, variant);
    assert.match(token.motionDurationMid, /--ui-motion-standard/);
    assert.match(components.Button.motionDurationMid, /--ui-motion-fast/);
    assert.match(components.Modal.motionDurationMid, /--ui-motion-modal/);
    assert.match(components.Drawer.motionDurationSlow, /--ui-motion-drawer/);
  }
  assert.equal(reduced['--ui-motion-drawer'], '1ms');
  assert.equal(reduced['--ui-motion-modal'], '1ms');
  const css = postcss.parse(source('theme/overlays.css'));
  const media = css.nodes.find(node => node.params === '(prefers-reduced-motion: reduce)');
  assert.match(media.toString(), /--overlay-travel:\s*0px/);
  assert.match(media.toString(), /backdrop-filter:\s*none/);
});
