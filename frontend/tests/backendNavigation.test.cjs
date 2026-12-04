const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');
const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/config/navigation.ts'), 'utf8'), {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
}).outputText;
const context = { exports: {}, URLSearchParams };
vm.runInNewContext(code, context);
const { NAVIGATION_ENTRIES, visibleNavigationEntries, navigationAreaForPath } = context.exports;

test('AI navigation resolves a visible application name or code and reports ambiguity', () => {
  const targetSource = fs.readFileSync(path.join(__dirname, '../src/components/AiChatWidget/navigationTarget.ts'), 'utf8');
  const targetContext = { exports: {} };
  vm.runInNewContext(ts.transpileModule(targetSource, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText, targetContext);
  const { resolveNavigationTarget } = targetContext.exports;
  const apps = [{ name: '生产态势', code: 'production-dashboard' }, { name: '生产计划', code: 'production-plan' }];
  const find = (query) => resolveNavigationTarget(apps, query, item => item.name, item => item.code);
  assert.equal(find('生产态势应用'), apps[0]);
  assert.equal(find('production-plan'), apps[1]);
  assert.throws(() => find('生产'), /多个目标/);
  assert.equal(find('未授权应用'), undefined);
});

test('AI navigation needs a readiness report from the current route instance', () => {
  const source = fs.readFileSync(path.join(__dirname, '../src/components/AiChatWidget/workspaceReadiness.ts'), 'utf8');
  const readinessContext = { exports: {}, require: specifier => specifier === 'react' ? { createContext: () => ({}) } : {} };
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText, readinessContext);
  const { getWorkspaceReadiness } = readinessContext.exports;
  const location = { key: 'target-history-entry', pathname: '/pages/customer', search: '?view=list', hash: '#content', state: { aiNavigationId: 'step-1' } };
  const report = { locationKey: location.key, navigationId: 'step-1', route: '/pages/customer?view=list#content', component_page: { code: 'customer', title: '客户' } };

  assert.equal(getWorkspaceReadiness(location), undefined);
  assert.equal(getWorkspaceReadiness(location, { ...report, locationKey: 'previous-history-entry' }), undefined);
  assert.equal(getWorkspaceReadiness(location, { ...report, navigationId: 'previous-step' }), undefined);
  assert.equal(getWorkspaceReadiness({ ...location, search: '' }, report), undefined);
  assert.equal(getWorkspaceReadiness(location, report), report);
  assert.equal(getWorkspaceReadiness({ ...location, state: null }, report), undefined);
  assert.equal(getWorkspaceReadiness({ ...location, pathname: '/', search: '', hash: '' }, undefined, true).route, '/');
});

test('backend tools are administrator-only and have no duplicate navigation paths', () => {
  const entries = visibleNavigationEntries('admin', true);
  assert.ok(entries.length > 3);
  assert.equal(visibleNavigationEntries('admin', false).length, 0);
  assert.ok(entries.every(entry => entry.adminOnly && entry.group && navigationAreaForPath(entry.path) === 'admin'));
  assert.equal(new Set(NAVIGATION_ENTRIES.map(entry => entry.path)).size, NAVIGATION_ENTRIES.length);
});

test('backend navigation omits the removed overview and preserves data links', () => {
  assert.equal(NAVIGATION_ENTRIES.some(entry => entry.path === '/admin/overview'), false);
  assert.ok(visibleNavigationEntries('data', false).some(entry => entry.path === '/data-center/assets'));
  assert.equal(navigationAreaForPath('/data-sources'), 'data');
});


test('settings categories separate personal, application, data and privileged configuration', () => {
  const groups = context.exports.settingsNavigationGroups(true);
  const paths = groups.flatMap(group => group.entries.map(entry => entry.path));
  assert.equal(new Set(paths).size, paths.length);
  assert.equal(groups.find(group => group.key === 'settings-personal').entries.some(entry => entry.path.startsWith('/data-center')), false);
  assert.ok(groups.find(group => group.key === 'settings-personal').entries.some(entry => entry.path === '/account-center?tab=preferences'));
  assert.ok(groups.find(group => group.key === 'settings-data').entries.every(entry => entry.path.startsWith('/data-center/')));
  const memberGroups = context.exports.settingsNavigationGroups(false);
  assert.equal(memberGroups.some(group => ['settings-platform', 'settings-advanced'].includes(group.key)), false);
  assert.ok(memberGroups.flatMap(group => group.entries).every(entry => !entry.adminOnly));
});

test('settings selection follows canonical data routes and distinguishes work preferences', () => {
  const key = context.exports.settingsDestinationKey;
  assert.equal(key('/admin/sources'), '/data-center/assets');
  assert.equal(key('/admin/identity'), '/admin/identity');
  assert.equal(key('/account-center', '?tab=preferences'), '/account-center?tab=preferences');
  assert.equal(key('/account-center'), '/account-center');
  assert.equal(key('/form-settings/12'), '/studio/applications');
  assert.equal(key('/form-settings/12', '?source=business-data'), '/studio/business-data');
  const designPath = context.exports.businessDataDesignPath(12);
  assert.equal(designPath, '/studio/business-data/12/design');
  assert.equal(key(designPath), '/studio/business-data');
});

test('plugin management is a platform setting with an administrator-only canonical route', () => {
  const { LEGACY_ROUTES, settingsDestinationKey, settingsNavigationGroups } = context.exports;
  const administratorGroups = settingsNavigationGroups(true);
  const matchingGroups = administratorGroups.filter(group => group.entries.some(entry => entry.label === '插件与扩展'));
  assert.equal(matchingGroups.length, 1);
  assert.equal(matchingGroups[0].key, 'settings-platform');
  const entry = matchingGroups[0].entries.find(item => item.label === '插件与扩展');
  assert.equal(entry.path, '/admin/plugins');
  assert.equal(entry.adminOnly, true);
  assert.ok(!settingsNavigationGroups(false).some(group => group.entries.some(item => item.path === entry.path)));
  assert.equal(LEGACY_ROUTES['/plugins'], entry.path);
  assert.equal(navigationAreaForPath('/plugins'), 'admin');
  assert.equal(settingsDestinationKey('/plugins'), entry.path);
  assert.equal(settingsDestinationKey(entry.path), entry.path);
});

test('historical AI form links open the shared entry designer', () => {
  const { formSettingsRedirect } = context.exports;
  assert.equal(formSettingsRedirect('107', '?tab=form&legacy=1'), '/studio/business-data/107/design?tab=form');
  assert.equal(formSettingsRedirect('107', '?source=business-data'), '/studio/business-data/107/design');
  assert.equal(formSettingsRedirect('new', '?tab=form&legacy=1&draft=abc'), '/studio/business-data/new/design?draft=abc');
  assert.equal(formSettingsRedirect('107', '?tab=approval&legacy=1'), '/studio/business-data/107/design?tab=flow');
  assert.equal(context.exports.formPermissionsPath(107), '/form-settings/107?tab=permission&legacy=1');
  assert.equal(formSettingsRedirect('analysis-code', '?legacy=1&tab=dashboard'), '/studio/business-data/analysis-code/design');
  assert.equal(formSettingsRedirect('analysis-code', '?tab=dashboard'), '/program/analysis-code');
});
