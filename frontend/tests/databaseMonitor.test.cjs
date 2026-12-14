const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const { createElement } = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

const source = fs.readFileSync(path.join(__dirname, '../src/pages/DatabaseOperations/useMonitor.ts'), 'utf8');
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function monitor() {
  const requests = [], values = [], effects = [];
  const react = {
    useState(value) {
      const index = values.push(value) - 1;
      return [value, next => { values[index] = next; }];
    },
    useEffect: setup => effects.push(setup),
    useRef: current => ({ current }),
  };
  const api = { request: config => new Promise((resolve, reject) => requests.push({ config, resolve, reject })) };
  const context = { exports: {}, require: key => key === 'react' ? react : { default: api } };
  vm.runInNewContext(js, context);
  const { request } = context.exports.default('backups');
  return { request, requests, values, mount: effects[0] };
}

test('a slow poll cannot swallow a confirmation or replace a newer backup receipt', async () => {
  const { request, requests, values } = monitor();
  const poll = request(undefined, true);
  const command = { action: 'verify', backup_id: '1'.repeat(32), revision: 'a'.repeat(32) };
  const submit = request(command);
  assert.equal(await request(command), false);
  assert.equal(await request(undefined, true), false);
  assert.deepEqual(requests.map(r => r.config.method), ['GET', 'POST']);
  assert.equal(requests[1].config.data, command);
  requests[1].resolve({ data: 'pending' });
  assert.equal(await submit, true);
  requests[0].resolve({ data: 'idle' });
  assert.equal(await poll, false);
  assert.deepEqual(values, ['pending', false, '']);
  const stale = request(undefined, true);
  const newer = request(command);
  requests[3].resolve({ data: 'accepted' });
  assert.equal(await newer, true);
  requests[2].reject({ response: { status: 403 } });
  assert.equal(await stale, false);
  assert.deepEqual(values, ['accepted', false, '']);
});

test('leaving the view discards late responses and denied refresh clears privileged data', async () => {
  const { request, requests, values, mount } = monitor();
  const leave = mount();
  leave();
  requests[0].resolve({ data: 'stale' });
  await new Promise(setImmediate);
  assert.equal(values[0], undefined);
  const current = request();
  requests[1].resolve({ data: 'fresh' });
  await current;
  assert.equal(values[0], 'fresh');
  const denied = request(undefined, true);
  requests[2].reject({ response: { status: 403 } });
  assert.equal(await denied, false);
  assert.equal(values[0], undefined);
  assert.ok(values[2]);
});

test('saving a schedule uses the guarded plan endpoint and one write while a poll is outstanding', async () => {
  const { request, requests, values } = monitor();
  const pending = request(undefined, true);
  const plan = { enabled: true, time: '02:00', revision: 'c'.repeat(32), keep_latest: 7 };
  const saving = request(plan, false, true);
  assert.equal(await request(plan, false, true), false);
  assert.equal(requests[1].config.method, 'PUT');
  assert.equal(requests[1].config.url, '/admin/database-operations/backups/plan');
  assert.equal(requests[1].config.data, plan);
  requests[1].resolve({ data: 'saved' });
  await saving;
  requests[0].resolve({ data: 'old' });
  await pending;
  assert.equal(values[0], 'saved');
});

function load(fileName, deps = {}) {
  const text = fs.readFileSync(path.join(__dirname, '../src/pages/DatabaseOperations/', fileName), 'utf8');
  const ctx = { exports: {}, require: key => deps[key] ?? require(key) };
  vm.runInNewContext(ts.transpileModule(text, {
    fileName,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, ctx);
  return ctx.exports;
}

const model = load('model.ts');
const trend = load('trendModel.ts', { './model': model });
const forecastPanel = load('Forecast.tsx', { './model': model, './trendModel': trend });

test('trends preserve zero, leave gaps and never confuse the last bucket with the last good reading', () => {
  const { series, metricValue } = trend;
  const data = { points: [0, 7, null, 1, null].map(lock_count => ({ lock_count })) };
  const s = series(data, 'lock_count');
  assert.deepEqual([s.latest, s.low, s.high, s.valid], [null, 0, 7, 3]);
  assert.deepEqual(Array.from(s.values), [0, 7, null, 1, null]);
  assert.equal(metricValue('database_bytes', 2048), '2 KiB');
  assert.equal(metricValue('pool_percent', 0), '0%');
  assert.equal(metricValue('slow_mean_ms', null), '—');
  assert.equal(metricValue('slow_mean_ms', 6.25), '6.25 ms');
});

function renderTab(key, extra = {}) {
  const empty = () => null;
  const { default: Trends } = load('Trends.tsx', {
    './model': model, './trendModel': trend, './Forecast': forecastPanel,
    antd: { Tabs: ({ items }) => items.find(tab => tab.key === key).children, Segmented: empty, Select: empty },
    '@/components/PageLoader': { default: empty }, '@/components/RefreshButton': { default: empty },
    '@/components/StateBlock': { StateBlock: empty }, '@/theme/charts': {},
    '@/theme/techWhite': { TECH_WHITE_PALETTE: {} }, 'echarts-for-react': { default: empty },
  });
  const data = { mode: 'managed', online: true, hours: 24, sample_count: 0, points: [], active: [], history: [], ...extra };
  return renderToStaticMarkup(createElement(Trends, { data, hours: 24 }));
}

test('forecasts keep signed units, threshold times, zero bytes and stale readings distinct', () => {
  const disk = { status: 'ready', hours: 30, coverage_percent: 85, current_bytes: 1152, daily_change_bytes: -1024,
    daily_low_bytes: -2048, daily_high_bytes: -512, projected_7d_bytes: 0, projected_30d_bytes: 0,
    threshold_bytes: 640, days_to_10_percent: 0.5, days_to_full: 1.13, risk: true };
  const html = renderTab('forecast', { forecast: { disk, database: { ...disk, status: 'stale', current_bytes: 512 } } });
  for (const label of ['空间预警', '12 小时后降至 10%', '1.13 天后耗尽', '−1 KiB', '0 B', '采样已过期', '512 B', '85%']) {
    assert.ok(html.includes(label), label);
  }
  assert.equal((html.match(/30 天后/g) || []).length, 1);
  assert.equal(trend.signedBytes(2048), '+2 KiB');
  assert.equal(trend.signedBytes(0), '0 B');
  assert.equal(trend.signedBytes(null), '—');
  assert.match(trend.diskOutlook({ ...disk, days_to_10_percent: 0.01 }), /1 小时内/);
  assert.match(trend.diskOutlook({ ...disk, days_to_10_percent: 0 }), /已降至/);
  assert.match(trend.diskOutlook({ ...disk, days_to_full: 0 }), /已耗尽/);
  assert.match(trend.diskOutlook({ ...disk, days_to_10_percent: null, risk: null }), /趋势不稳定/);
});

test('legacy responses, insufficient history and disabled channels remain distinct from success', () => {
  assert.match(renderTab('forecast'), /暂未获取容量预测/);
  assert.match(renderTab('channels'), /暂未获取消息渠道状态/);
  const forecast = { database: { status: 'insufficient', hours: 0, coverage_percent: 0 } };
  assert.match(renderTab('forecast', { forecast }), /样本不足.*24 个有效小时/);
  const wecom = { enabled: false, misconfigured: false, pending: 0, failed: 0, last_sent_at: null, last_error_at: null };
  const delivery = { wecom, dingtalk: { ...wecom, misconfigured: true, pending: 2, failed: 3 } };
  const html = renderTab('channels', { delivery });
  assert.match(html, /未配置.*企业微信.*配置异常.*钉钉.*待发送 2 条.*发送失败 3 条/);
  assert.doesNotMatch(html, /已配置|Invalid Date|undefined/);
  delivery.wecom = { ...wecom, enabled: true, last_sent_at: '2026-12-10T10:00:00+00:00' };
  assert.match(renderTab('channels', { delivery }), /已配置.*企业微信.*最近发送成功 2026/);
});

function renderDiagnosis(key, payload) {
  const empty = () => null;
  const data = { mode: 'managed', replay_limit_mib: 64, expected_standbys: 1, ...payload };
  const { default: Diagnostics } = load('Diagnostics.tsx', {
    './model': model, './useMonitor': { default: view => {
      assert.equal(view, 'diagnostics');
      return { data };
    } },
    antd: { Tabs: ({ items }) => items.find(tab => tab.key === key).children },
    '@/components/Icon': { Icon: empty }, 'lucide-react': {},
    '@/components/PageLoader': { default: empty }, '@/components/RefreshButton': { default: empty },
    '@/components/StateBlock': { StateBlock: ({ title }) => title },
  });
  return renderToStaticMarkup(createElement(Diagnostics));
}

test('diagnostics distinguish absent statistics and preserve 64-bit fingerprints', () => {
  assert.match(renderDiagnosis('sql', { mode: 'disabled' }), /连接 PostgreSQL|不提供性能诊断/);
  assert.match(renderDiagnosis('sql', {}), /暂未取得指纹统计/);
  const statement = { query_id: '-9223372036854775807', calls: 9, total_ms: 72, mean_ms: 8, max_ms: 29,
    share_percent: 0, hit_percent: null, temp_bytes: 0, advice: '检查锁等待', query: 'sensitive' };
  const html = renderDiagnosis('sql', { statements: { count: 1, total_ms: 72, top: [statement] } });
  assert.match(html, /-9223372036854775807.*检查锁等待.*共享缓冲命中率 —.*临时块读写 0 B/);
  assert.doesNotMatch(html, /sensitive|NaN|undefined/);
  assert.match(renderDiagnosis('indexes', { indexes: { items: [] } }), /没有达到复核条件/);
});

test('replica view never converts missing visibility or replay positions to zero', () => {
  const standby = { full_visibility: true, read_only: true, role: 'standby', receiver: 'streaming', paused: true };
  assert.match(renderDiagnosis('replication', { replication: standby }), /日志回放已暂停.*已接收待回放 未知/);
  const primary = { role: 'primary', full_visibility: false, read_only: false };
  assert.match(renderDiagnosis('replication', { replication: primary }), /复制详情不可见/);
  const replicas = [{ state: 'streaming', sync_state: 'async', lag_bytes: 0 }];
  const html = renderDiagnosis('replication', { replication: {
    ...primary, replicas, full_visibility: true, connected: 1, streaming: 1 } });
  assert.match(html, /1 个连接正在流复制.*回放差距 0 B/);
});
