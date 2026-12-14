const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync, readdirSync } = require('node:fs');
const { join } = require('node:path');
const { runInThisContext } = require('node:vm');
const ts = require('typescript');

const source = join(__dirname, '../src');
const workspace = 'pages/DataCenterWorkspace/';
function load(path, modules = {}) {
  const text = readFileSync(join(source, path + '.ts'), 'utf8');
  const { outputText } = ts.transpileModule(text, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  runInThisContext('(function(exports, require) {' + outputText + '\n})')(exports, key => modules[key]);
  return exports;
}
const model = load(workspace + 'analysisModel', {
  '../../services/objectRuntime': { objectTypeId: entry => entry.db_id ?? Number(entry.id) },
});

test('only an object detail and a selected graph record mount the shared analysis drawer', () => {
  const pages = join(source, 'pages');
  const entries = readdirSync(pages, { recursive: true })
    .filter(file => file.endsWith('.tsx') && /<ObjectAnalysis\b/.test(readFileSync(join(pages, file), 'utf8')))
    .map(file => file.replaceAll('\\', '/')).sort();
  assert.deepEqual(entries, ['DataCenterWorkspace/ObjectBrowser.tsx', 'DataCenterWorkspace/RelationshipExplorer.tsx']);
  assert.equal(model.analysisKind({ code: 'custom', business_role: 'material_lot' }), 'trace');
  assert.equal(model.analysisKind({ code: 'custom', business_role: 'process_fit' }), 'match');
  assert.equal(model.analysisKind({ code: 'demo_relation_process_fit', business_role: null }), 'set');
});

test('object navigation uses an opaque identity and never reuses a stale business key', () => {
  const instance_id = 'opaque:+/#&?';
  const type = { db_id: 27, id: 'type:27' };
  assert.deepEqual(model.address(type, instance_id), { object_id: 27, instance_id });
  const choices = model.recordChoices([
    { instance_id, key: 'renamed', values: {} },
    { instance_id: 'other', key: 'original', values: { name: 'private' }, masked_fields: ['name'] },
    { key: 'missing-identity', values: {} },
  ], instance_id);
  assert.deepEqual(choices, [{ value: 'other', label: 'original' }]);
  const result = new URL(model.recordLink({ object_id: 27, instance_id, key: 'previous' }), 'https://example.invalid');
  assert.equal(result.pathname, '/data-center/objects');
  assert.deepEqual(Object.fromEntries(result.searchParams), { view: 'browse', objectType: '27', objectInstance: instance_id });
  const path = new URLSearchParams(model.graphRecordPath({ typeId: 27, key: 'old', instanceId: instance_id }));
  assert.deepEqual(Object.fromEntries(path), { view: 'graph', objectView: 'records', objectType: '27', objectInstance: instance_id });
  model.setGraphRoot(path, 28, 'legacy');
  assert(!path.has('objectInstance'));
  assert.equal(path.get('objectKey'), 'legacy');
  model.setGraphRoot(path, 29);
  assert(!path.has('objectKey') && !path.has('objectInstance'));
});

test('saved object sets validate each direction, endpoint and current publication status', () => {
  const types = ['lot', 'issue', 'batch', 'archived', 'unbound'].map(code => ({
    code, name: code, record_bound: code !== 'unbound', status: code === 'archived' ? 'archived' : 'published',
  }));
  const relations = ['lot', 'batch', 'archived', 'unbound', 'batch'].map((target, i) => ({
    target, id: String(i + 1), source: 'issue', name: 'links', status: i === 4 ? 'draft' : 'published',
  }));
  const steps = [{ relation_id: 1, direction: 'incoming' }, { relation_id: 2, direction: 'outgoing' }];
  assert.equal(model.relationOptions('issue', types, relations).length, 2);
  const selected = model.resolveSteps('lot', steps, types, relations);
  assert.equal(selected.code, 'batch');
  assert.equal(selected.valid, true);
  assert.deepEqual(selected.path.map(option => option.step), steps);
  assert.equal(model.resolveSteps('issue', steps, types, relations).valid, false);
  const changed = model.resolveSteps('lot', steps, types, relations.slice(0, 1));
  assert.equal(changed.valid, false);
  assert.equal(changed.path.length, 1);
});

test('drafts survive refresh but are tied to the analysis, target and reviewed evidence', () => {
  const request = { kind: 'match', roots: [{ object_id: 1, instance_id: 'fit' }] };
  const offer = { kind: 'material_substitution', target: { instance_id: 'fit' }, token: 'v1', history: [] };
  const key = model.draftKey(request, offer);
  assert.equal(model.draftKey({ ...request }, { ...offer, token: 'v2' }), key);
  assert.notEqual(model.draftKey({ ...request, material: { object_id: 2, instance_id: 'other' } }, offer), key);
  assert.notEqual(model.draftKey(request, { ...offer, target: { instance_id: 'other' } }), key);
  const draft = { mode: 'submit', note: 'reason', token: 'v1' };
  assert.equal(model.draftIsCurrent(draft, offer), true);
  assert.equal(model.draftIsCurrent(draft, { ...offer, token: 'v2' }), false);
  assert.equal(model.draftIsCurrent(draft, { ...offer, token: undefined }), false);
  const feedback = { ...offer, history: [{ id: 3, can_complete: false }, { id: 4, can_complete: true }] };
  assert.equal(model.draftIsCurrent({ mode: 3 }, feedback), false);
  assert.equal(model.draftIsCurrent({ mode: 4 }, feedback), true);
});

test('read queries support cancellation, writes submit only the requested action parameters', () => {
  const api = load('services/ontologyOperations', { './api': { default: { post: (...args) => args } } });
  const signal = new AbortController().signal;
  const roots = [{ object_id: 5, instance_id: 'opaque' }];
  const request = { kind: 'trace', roots };
  const base = '/semantic-assets/ontology-';
  assert.deepEqual(api.analyzeObjects(request, signal), [base + 'analysis', request, { signal }]);
  assert.deepEqual(api.graphMatches(roots, signal), [base + 'analysis/match-evidence', { fits: roots }, { signal }]);
  assert.deepEqual(api.submitObjectAction(request, 'product', 'preview', 'check'), [base + 'actions', {
    analysis: request, target_instance_id: 'product', token: 'preview', reason: 'check',
  }]);
  assert.deepEqual(api.completeObjectAction(12, 'done'), [base + 'actions/12/complete', { outcome: 'done' }]);
});
