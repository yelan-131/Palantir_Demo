const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const ts = require('typescript');

function load(name) {
  const text = fs.readFileSync(path.join(__dirname, '../src/', name + '.ts'), 'utf8');
  const { outputText } = ts.transpileModule(text, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const context = { exports: {}, URLSearchParams };
  vm.runInNewContext(outputText, context);
  return context.exports;
}

const { tierFor, metrics, notices, bytes } = load('pages/DatabaseOperations/model');
const { visibleNavigationEntries } = load('config/navigation');

test('only admin navigation exposes the operations centre under platform management', () => {
  const route = '/admin/database-operations';
  assert.equal(visibleNavigationEntries('admin', false).some(item => item.path === route), false);
  const entries = visibleNavigationEntries('admin', true).filter(item => item.path === route);
  assert.equal(entries.length, 1);
  assert.equal(entries[0].group, '平台管理');
});

test('calendar preview includes all complete hot months and prioritises holds', () => {
  const rules = { hot_months: 3, review_after_months: 36, hold_months: ['2020-01', '2026-09'] };
  const asOf = '2026-12-13';
  assert.deepEqual(['2026-09', '2020-01', '2026-10', '2026-08', '2023-12', '2023-11', '2027-01']
    .map(m => tierFor(m, asOf, rules)), ['held', 'held', 'hot', 'cold', 'cold', 'review', 'future']);
  assert.equal(tierFor('2026-09', asOf, { ...rules, hold_months: [] }), 'hot');
});

test('capacity separates payload, stored generations and monthly coverage', () => {
  const data = { inventory: { months: [
    { tier: 'hot', month: '2026-11', roots: 20, details: 10, body_bytes: 300 },
    { tier: 'held', month: '2025-01', roots: 10, details: 1, body_bytes: 100 },
    { tier: 'cold', month: '2026-01', roots: 2, details: 0, body_bytes: 500 },
    { tier: 'review', month: '2022-11', roots: 3, details: 0, body_bytes: 800 },
  ], history: { totals: { workflow: { versions: 12, review_versions: 1, body_bytes: 200 } }, workflow_instances: {} } },
    control: { mode: 'managed', online: true, worker: { status: 'ok', months: {
      '2026-01': { copies: 2, bytes: 234, invalid: 1 }, '2025-01': { copies: 1, bytes: 128, invalid: 0 },
    } } } };
  const counts = metrics(data);
  assert.deepEqual([counts.assigned, counts.eligible, counts.covered, counts.coldBytes, counts.copies, counts.versionBytes],
    [46, 2, 1, 362, 3, 200]);
  assert.equal(notices(data).length, 2);
  data.control.online = false;
  assert.ok(notices(data).some(item => item.includes('心跳')));
  assert.equal(bytes(0), '0 B');
  assert.equal(bytes(1024 * 1024), '1 MiB');
});
