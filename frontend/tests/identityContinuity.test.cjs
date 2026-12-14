const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

// Exercise the directory's real event handlers and baseline checks without a live admin session.
const declarations = [];
function extract(file, names) {
  const source = ts.createSourceFile(file, fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'),
    ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  function visit(node) {
    if (ts.isFunctionDeclaration(node) && names.includes(node.name?.text)) {
      declarations.push(node.getText(source).replace(/^export /, ''));
    } else if (ts.isVariableDeclaration(node) && names.includes(node.name.getText(source))) {
      declarations.push('const ' + node.getText(source) + ';');
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
}
extract('hooks/useDiscardChanges.tsx', ['formSnapshot', 'useDiscardChanges']);
extract('pages/SystemAdmin/useIdentityEditor.ts', ['useIdentityEditor', 'changedFields', 'useInspectorFocus']);
extract('pages/SystemAdmin/UserManagement.tsx', ['getUserEditValues', 'selectUser']);
extract('pages/SystemAdmin/OrganizationManagement.tsx', ['orgFormValues', 'selectOrganization']);
extract('pages/SystemAdmin/RoleManagement.tsx', ['comparablePolicy', 'getAIRolePolicyValues', 'readRolePolicies', 'savePolicy']);
const script = ts.transpileModule(declarations.join('\n') + '\nthis.actions = { selectUser, selectOrganization, savePolicy };', {
  fileName: 'identity.tsx', compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
}).outputText;

function directory(tab) {
  const state = [];
  let cursor = 0;
  const ctx = {
    URLSearchParams, React: { createElement: (_, props) => props }, DiscardChangesDialog: {},
    useState(value) {
      const i = cursor++;
      if (!(i in state)) state[i] = value;
      return [state[i], update => { state[i] = typeof update === 'function' ? update(state[i]) : update; }];
    },
    useRef(value) { return state[cursor++] ??= { current: value }; },
    useEffect() {},
    useLayoutEffect(handler) { ctx.layout = handler; },
    useEditorExit(options) {
      ctx.exit = options;
      return ctx.useDiscardChanges(options);
    },
    detailMode: 'edit', selectedUser: { id: 1 }, editingOrg: { id: 1 }, saveInFlight: { current: false },
    setEditTarget: target => { ctx.target = target; },
    setDetailMode: mode => { ctx.detailMode = mode; },
    setSelectedUserId: id => { ctx.selectedUser = { id }; },
    setSelectedOrgId: id => { ctx.org = id; },
    setEditingOrg: org => { ctx.editingOrg = org; },
  };
  vm.runInNewContext(script, ctx);
  ctx.render = (busy = false) => {
    cursor = 0;
    return ctx.editor = ctx.useIdentityEditor({ tab, busy, open: true, onDiscard: () => { ctx.closed = true; } });
  };
  ctx.render();
  return ctx;
}

test('unchanged, modified and reverted values govern row changes, cancellation and tab exits', () => {
  const c = directory('users');
  const initial = c.getUserEditValues({ display_name: 'Baseline', phone: null, is_admin: false, is_active: true });
  c.editor.capture(initial);
  c.actions.selectUser(2);
  assert.equal(c.selectedUser.id, 2);
  assert.equal(c.render().confirming, false);
  c.editor.track({ ...initial, display_name: 'Temporary' });
  assert.equal(c.render().fieldClass('display_name'), 'identity-field-changed');
  assert.equal(c.exit.dirty, true);
  assert.equal(c.exit.changesRecord('?tab=users'), false);
  assert.equal(c.exit.changesRecord('?tab=roles'), true);
  c.editor.requestClose();
  assert.equal(c.render().confirming, true);
  c.editor.discardDialog.onContinue();
  assert.equal(c.render().confirming, false);
  assert.equal(c.closed, undefined);
  c.actions.selectUser(3);
  assert.equal(c.selectedUser.id, 2);
  c.render().discardDialog.onDiscard();
  assert.equal(c.selectedUser.id, 3);
  c.render().track({ ...initial, phone: '' });
  assert.equal(c.render().dirty, false);
  c.editor.requestClose();
  assert.equal(c.closed, true);
});

test('tree metadata cannot cause a false discard; a busy organization cannot switch rows', () => {
  const c = directory('orgs');
  const org = { name: 'Workshop', code: 'w', parent_id: null, sort_order: 0, path: ['parent'], member_count: 10 };
  c.editor.capture(c.orgFormValues(org));
  c.editor.track({ name: 'Workshop', code: 'w', sort_order: 0 });
  assert.equal(c.render().dirty, false);
  c.editor.track({ name: 'Workshop', code: 'w', sort_order: 1 });
  c.render(true);
  c.actions.selectOrganization(2);
  assert.equal(c.render().confirming, false);
  assert.equal(c.org, undefined);
  c.actions.selectOrganization(2);
  assert.equal(c.render().confirming, true);
  c.editor.discardDialog.onDiscard();
  assert.equal(c.org, 2);
  assert.equal(c.editingOrg, null);
});

test('entering an inspector reveals the active field; exit returns to its edit trigger', () => {
  const c = directory('users');
  const group = { open: false };
  const focused = [];
  const panel = c.useInspectorFocus(2, true);
  panel.current = {
    querySelector(selector) {
      return { closest: () => group, focus: () => focused.push([selector, group.open]) };
    },
  };
  c.layout();
  c.render();
  c.useInspectorFocus(2, false);
  c.layout();
  assert.equal(focused.length, 2);
  assert.match(focused[0][0], /tabpane-active .*data-edit-entry/);
  assert.equal(focused[0][1], true);
  assert.match(focused[1][0], /data-edit-trigger/);
});

function roleEditor() {
  const c = directory('roles');
  const initial = { role: 'current', enabled: true, domains: ['supply', 'quality'], capabilities: ['qa'] };
  Object.assign(c, {
    policies: [initial], configuredPolicy: initial, role: { id: 2, name: 'current' },
    loading: false, saving: false, editable: true, writes: [],
    getAISettings: async () => ({ data: { data: { rolePolicies: c.latest } } }),
    updateAISettings: async data => c.writes.push(data),
    onSaving: flag => { c.saving = flag; }, onSaved: () => { c.editable = false; },
    setPolicies: rows => { c.policies = rows; },
    message: { success() {}, warning() { c.warned = true; }, error() { c.failed = true; } },
  });
  c.values = c.getAIRolePolicyValues(initial);
  c.editor.capture(c.comparablePolicy(c.values));
  c.latest = [initial, { role: 'another', enabled: false }];
  return c;
}

test('reordering domains makes no change; a save preserves other roles from the latest response', async () => {
  const c = roleEditor();
  c.editor.track(c.comparablePolicy({ ...c.values, domains: ['quality', 'supply'] }));
  assert.equal(c.render().dirty, false);
  c.values.enabled = false;
  c.editor.track(c.comparablePolicy(c.values));
  assert.equal(c.render().dirty, true);
  await c.actions.savePolicy(c.values);
  assert.equal(c.editable, false);
  assert.equal(c.saving, false);
  assert.equal(c.writes.length, 1);
  assert.equal(c.writes[0].rolePolicies[0].enabled, false);
  assert.equal(c.writes[0].rolePolicies[1], c.latest[1]);
});

test('an absent list or a concurrent policy edit never overwrites settings or closes the editor', async () => {
  const c = roleEditor();
  c.values.agentMode = 'off';
  c.editor.track(c.comparablePolicy(c.values));
  c.render();
  c.latest = [];
  await c.actions.savePolicy(c.values);
  assert.equal(c.warned, true);
  assert.equal(c.saving, false);
  c.latest = undefined;
  await c.actions.savePolicy(c.values);
  assert.equal(c.failed, true);
  assert.equal(c.editable, true);
  assert.equal(c.saving, false);
  assert.equal(c.writes.length, 0);
});
