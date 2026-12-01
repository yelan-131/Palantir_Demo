const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/stores/authStore.ts'), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});

const user = {
  id: 1,
  username: 'member',
  display_name: 'Member',
  email: 'member@example.test',
  is_admin: false,
  roles: [],
};

function createSession(initialEntries = [], authMe = async () => ({ data: user })) {
  const storage = new Map(initialEntries);
  const exports = {};
  vm.runInNewContext(outputText, {
    exports,
    require: (name) => name === '../services/api' ? { authMe } : require(name),
    localStorage: {
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key),
    },
  });
  return { store: exports.useAuthStore, storage };
}

test('login preserves the server password change requirement with the session', () => {
  const { store, storage } = createSession();
  store.getState().login('token', user, true);

  assert.equal(store.getState().isAuthenticated, true);
  assert.equal(store.getState().user.force_password_change, true);
  assert.equal(JSON.parse(storage.get('mf_user')).force_password_change, true);
});

test('restore uses the current server flag and completing the change keeps the session', async () => {
  const { store, storage } = createSession(
    [['mf_token', 'token'], ['mf_user', JSON.stringify(user)]],
    async () => ({ data: { ...user, force_password_change: true } }),
  );
  await store.getState().restore();
  assert.equal(store.getState().user.force_password_change, true);

  store.getState().completePasswordChange('token');

  assert.equal(store.getState().token, 'token');
  assert.equal(store.getState().isAuthenticated, true);
  assert.equal(store.getState().user.force_password_change, false);
  assert.equal(JSON.parse(storage.get('mf_user')).force_password_change, false);
});

test('completion from an older session cannot clear the current password change requirement', () => {
  const { store } = createSession();
  store.getState().login('old-token', user, true);
  store.getState().login('new-token', { ...user, id: 2, force_password_change: true });

  store.getState().completePasswordChange('old-token');

  assert.equal(store.getState().user.id, 2);
  assert.equal(store.getState().user.force_password_change, true);
});
