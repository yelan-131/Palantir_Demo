const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const ts = require('typescript');

const source = readFileSync(join(__dirname, '../src/components/AiChatWidget/pageControls.tsx'), 'utf8');
const script = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const designerPath = '/studio/business-data/new/design';
const draftId = '39d184c26f1847c3ab62955cf6ef7e77';

function harness(action) {
  const acknowledgements = [];
  const navigation = [];
  const controllers = new Map();
  const hooks = [];
  const effects = [];
  let hookIndex = 0;
  let location = { pathname: '/pages/source', search: '', hash: '' };
  const workbench = {
    pageActions: [action],
    finishPageAction: () => { workbench.pageActions = []; },
    getPageController: (formId, id) => (formId === 0 ? controllers.get(id) : undefined),
  };
  const imports = {
    react: {
      useEffect: effect => { effects.push(effect); },
      useRef: initial => (hooks[hookIndex++] ??= { current: initial }),
      useState: initial => {
        const index = hookIndex++;
        return [hooks[index] ?? initial, value => { hooks[index] = value; }];
      },
    },
    'react-router-dom': {
      useLocation: () => location,
      useNavigate: () => (path, { state }) => { navigation.push({ path, state }); },
    },
    '@/config/navigation': { newBusinessFormDesignPath: designerPath },
    '@/services/api': { acknowledgePageAction: async (id, result) => { acknowledgements.push({ id, ...result }); } },
    '@/utils/aiFormLayout': { AiLayoutTargetError: class extends Error {} },
    './context': { useAiWorkbench: () => workbench },
  };
  const exports = {};
  runInNewContext(script, { exports, require: name => imports[name], URLSearchParams, window: { setTimeout: () => {} } });
  return {
    acknowledgements, navigation, controllers,
    setLocation: (pathname, search = '', hash = '') => { location = { pathname, search, hash }; },
    render: () => {
      hookIndex = 0;
      exports.AiPageActionRouter({});
      effects.splice(0).forEach(effect => effect());
    },
  };
}

test('an empty draft opens its native route and waits for the matching designer receipt', async () => {
  const action = { id: 'open-1', type: 'form_designer', action: 'open_draft', form_id: 0, draft_id: draftId,
    conversationId: 'originating-chat',
    draft: { name: '工单', code: 'work_order', description: '', fields: [] } };
  const router = harness(action);
  router.render();
  router.render();
  assert.equal(router.navigation.length, 1);
  assert.equal(router.navigation[0].path, `${designerPath}?draft=${draftId}`);
  assert.equal(router.navigation[0].state.aiFormDraft.fields.length, 0);
  assert.equal(router.navigation[0].state.aiFormDraft.conversationId, 'originating-chat');
  assert.equal(router.acknowledgements.length, 0);

  router.setLocation(designerPath, `?draft=${draftId}`);
  router.controllers.set('other-draft', () => assert.fail('a different draft must not receive the request'));
  router.render();
  assert.equal(router.acknowledgements.length, 0);

  let finish;
  router.controllers.set(draftId, received => {
    assert.equal(received, action);
    return new Promise(resolve => { finish = resolve; });
  });
  router.render();
  assert.equal(router.acknowledgements.length, 0);
  const state = { ready: true, draft_id: draftId, fields: [], review_ready: false };
  finish(state);
  await new Promise(setImmediate);
  assert.equal(router.acknowledgements.length, 1);
  const [{ state: returnedState, ...receipt }] = router.acknowledgements;
  assert.deepEqual(receipt, { id: 'open-1', ok: true });
  assert.deepEqual({ ...returnedState }, { ...state, route: `${designerPath}?draft=${draftId}` });
});

test('a field request cannot change a different draft or succeed after leaving the target', async () => {
  const action = { id: 'field-1', type: 'form_designer', action: 'add_field', form_id: 0, draft_id: draftId,
    field: { field_name: 'work_number' } };
  const otherRoute = harness(action);
  otherRoute.setLocation(designerPath, '?draft=different');
  otherRoute.controllers.set(draftId, () => assert.fail('the target is not currently open'));
  otherRoute.render();
  await new Promise(setImmediate);
  assert.equal(otherRoute.acknowledgements[0].ok, false);

  const router = harness(action);
  router.setLocation(designerPath, `?draft=${draftId}`);
  let finish;
  router.controllers.set(draftId, () => new Promise(resolve => { finish = resolve; }));
  router.render();
  router.setLocation('/pages/another');
  router.render();
  finish({ ready: true, draft_id: draftId, selected_field: 'work_number' });
  await new Promise(setImmediate);
  assert.equal(router.acknowledgements[0].ok, false);
});
