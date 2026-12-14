const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/hooks/useShellRailMotion.ts'), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
} });

function renderRail() {
  const style = new Map();
  const attributes = new Map();
  const rail = {
    scrollTop: 70,
    style: { setProperty: style.set.bind(style), removeProperty: style.delete.bind(style) },
    setAttribute: attributes.set.bind(attributes), removeAttribute: attributes.delete.bind(attributes),
    querySelector: () => rail.current,
  };
  const ref = { current: { querySelector: () => rail } };
  let reduced = false;
  const imports = {
    react: { useRef: () => ref, useLayoutEffect: effect => effect() },
    './useReducedMotion': { useReducedMotion: () => reduced },
  };
  const hooks = {};
  vm.runInNewContext(outputText, { exports: hooks, require: name => imports[name] });
  return { rail, style, attributes, select(button, reduce = false) {
    rail.current = button;
    reduced = reduce;
    hooks.useShellRailMotion('current', [], false);
  } };
}

test('the rail uses scroll-local positions and follows fast selection changes', () => {
  const { rail, style, attributes, select } = renderRail();
  for (const offsetTop of [50, 303, 98]) {
    select({ offsetParent: rail, offsetTop });
    assert.equal(attributes.has('data-rail-marker'), true);
    assert.equal(style.get('--shell-rail-y'), `${offsetTop}px`);
    assert.equal(rail.scrollTop, 70);
  }
});

test('reduced motion, account navigation and unavailable geometry fall back to static selection', () => {
  const { rail, style, attributes, select } = renderRail();
  const active = { offsetParent: rail, offsetTop: 0 };
  for (const [target, reduced] of [[active, true], [null, false], [{ offsetParent: null }, false]]) {
    select(active);
    assert.equal(style.get('--shell-rail-y'), '0px');
    select(target, reduced);
    assert.equal(attributes.has('data-rail-marker'), false);
    assert.equal(style.has('--shell-rail-y'), false);
  }
});
