const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');
const { publishedFormLayout } = require('./recordFormRuntime.cjs');
const editModule = { exports: {} };
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/utils/recordEdit.ts'), 'utf8'), {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
}).outputText, editModule);

const presentation = {exports:{}, require};
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname,'../src/utils/recordFormPresentation.ts'),'utf8'), {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, esModuleInterop:true },
}).outputText, presentation);

// Run the page's actual handlers without importing its API client or mounting a browser.
const source = fs.readFileSync(path.join(__dirname, '../src/pages/DynamicPage/index.tsx'), 'utf8');
const ast = ts.createSourceFile('index.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const handlers = ['openDetail', 'openEditRecord', 'saveRecordForm', 'cancelRecordForm', 'requestCancel', 'checkFields', 'resumeRequestedSave', 'removeConfirmedRows', 'runBulk', 'handleDelete', 'recordContext', 'headingValue', 'recordIdentity'];
const names = new Set([...handlers, 'beginRecordOpen', 'beginForm', 'recordErrorMessage', 'refreshAfterMutation', 'loadMutationSchema', 'unwrapApiData', 'formFieldsToPayload']);
const declarations = [];
function collect(node) {
  if (ts.isFunctionDeclaration(node) && names.has(node.name?.getText(ast))) declarations.push(node.getText(ast));
  if (ts.isVariableDeclaration(node) && names.has(node.name.getText(ast))) declarations.push(`const ${node.getText(ast)};`);
  ts.forEachChild(node, collect);
}
collect(ast);
const script = ts.transpileModule(declarations.join('\n') + `\nthis.actions = { ${handlers.join(', ')} };`, {
  fileName: 'handlers.tsx', compilerOptions: { target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
}).outputText;

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

const response = data => ({ data: { data } });
const record = id => response({ id, data: { name: `工单 ${id}` } });

function editor() {
  const fields = [{ field_name: 'name' }, { field_name: 'cost' }];
  const masked = { cost: { masked: true } };
  const ctx = {
    ...presentation.exports,
    beginRecordEdit: editModule.exports.beginRecordEdit,
    formBaseline:{current:''}, typedFields:{current:new Set()}, restoreDetailFocus:{current:false},
    discardPrompt:false, saveError:'',
    setEditorSession: value => { ctx.editorSession=value; ctx.values={...value.values}; },
    slug: '12', schemaSlug: { current: '12' }, platformForm: { id: 12 }, readOnly: false,
    editRequest: { current: 0 }, ruleRequest: { current: 0 }, openingRecord: { current: undefined },
    recordOnly: false, detailRecord: undefined, queryKey: 'page-1',
    savePending: { current: false }, confirmLoading: false, rulesLoading: false, ruleError: '',
    ruleStates: masked, formFields: fields, usesDraftLifecycle: false, editorOpen: true, formChanged: true,
    saveAfterCheck: undefined,
    requestIdRef:{current:1}, data:[{id:1},{id:2},{id:3}], page:1, total:3, viewConfig:{table:{pageSize:3}},
    editingRecord: { id: 1, name: '工单 1', _fieldStates: masked },
    values: { name: '修改后的工单', cost: '••••' }, writes: [], errors: [], successes: [], refreshes: 0,
    dayjs: require('dayjs'),
    form: {
      resetFields: () => { ctx.values = {}; },
      setFieldsValue: values => { Object.assign(ctx.values, values); },
      getFieldsValue: () => ({ ...ctx.values }),
      validateFields: async () => ({ ...ctx.values }),
    },
    message: {
      error: text => ctx.errors.push(text), warning: text => ctx.errors.push(text),
      success: text => ctx.successes.push(text),
    },
    getPlatformForm: async () => response({ fields }),
    mapPlatformField: field => field, publishedFormLayout,
    getPlatformDynamicRecord: async (_, id) => record(id),
    updatePlatformDynamicRecord: async (formId, id, data, expected, revision) => {
      ctx.writes.push({ formId, id, data: { ...data }, expected: { ...expected }, ...(revision && {revision}) });
      if (ctx.networkError) throw ctx.networkError;
      return ctx.saveResult ?? response({ id, data });
    },
    setListRevision: update => { ctx.refreshes = update(ctx.refreshes); }, onMutated: undefined,
  };
  for (const name of ['ShiftedRows', 'Data', 'Total', 'Page', 'SelectedRowKeys', 'BulkBusy',
    'EditorOpen', 'SaveError', 'SavedFields', 'ShowRuleCheck', 'DiscardPrompt', 'ConfirmLoading', 'OpeningEditId', 'EditingRecord', 'DetailRecord',
    'SchemaLoading', 'MutationLayout', 'MutationAppearance', 'MutationGap', 'MutationFields', 'DetailOrigin', 'RecordLinkError',
    'RuleStates', 'RuleError', 'RuleData', 'RulesLoading', 'RuleRevision', 'FormChanged', 'SaveAfterCheck']) {
    ctx[`set${name}`] = value => { ctx[name[0].toLowerCase() + name.slice(1)] = value; };
  }
  ctx.recordForm = {current:ctx.form};
  vm.runInNewContext(script, ctx);
  return ctx;
}

test('browser back cannot replace an open local discard prompt or bypass it', async () => {
  const { createMemoryRouter } = require('react-router-dom');
  const router = createMemoryRouter([{ path: '*' }], { initialEntries: ['/scheduler', '/dynamic/orders'] });
  const pending = {};
  let effect, action;
  const modules = {
    react: { useRef: () => pending, useEffect: callback => { effect = callback; } },
    'react-router-dom': { useBlocker: fn => router.getBlocker('editor', fn) },
    './useDiscardChanges': { useDiscardChanges: () => ({ requestDiscard: fn => { action = fn; } }) },
  };
  const context = { exports: {}, require: name => modules[name] };
  const hook = fs.readFileSync(path.join(__dirname, '../src/hooks/useEditorExit.ts'), 'utf8');
  const routeExit = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'RecordRouteExit');
  vm.runInNewContext(ts.transpileModule(hook + '\nexport ' + routeExit.getText(ast), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, context);
  const ctx = editor();
  const render = () => {
    context.exports.RecordRouteExit({ busy: false, confirmingLocally: ctx.discardPrompt, onLeave: ctx.actions.cancelRecordForm });
    effect();
  };
  ctx.actions.requestCancel();
  render();
  await router.navigate(-1);
  render();
  assert.equal(router.state.location.pathname, '/dynamic/orders');
  assert.equal(action, undefined);
  assert.equal(ctx.discardPrompt, true);
  ctx.setDiscardPrompt(false);
  render();
  assert.equal(ctx.editorOpen, true);
  await router.navigate(-1);
  render();
  action();
  await new Promise(setImmediate);
  assert.equal(router.state.location.pathname, '/scheduler');
  assert.equal(ctx.editorOpen, false);
  router.dispose();
});

test('drawer headings include the date, shift and status without repeating restricted values', () => {
  const ctx = editor();
  const names = ['date','line','shift','status'];
  Object.assign(ctx, {
    fields:names.map(field_name => ({field_name, field_type:field_name === 'date' ? 'date' : 'text', label:field_name === 'shift' ? '班次' : field_name})),
    identityName:'line', tableConfigColumns:names.map(fieldName => ({fieldName})), referenceLabels:{},
    isRecordMetadataField:()=>false, APPROVAL_STATUS_FIELD:'_approval', pageConfig:{title:'生产总览'},
  });
  const record = {id:10, line:'A线', date:'2026-06-07', shift:'夜班',status:'预警'};
  assert.equal(ctx.actions.recordIdentity(record), 'A线');
  assert.equal(ctx.actions.recordContext(record), '生产总览 · 2026-06-07 · 夜班 · 预警');
  record._fieldStates = {line:{masked:true}, date:{copyMode:'disabled'}, shift:{visible:false}};
  assert.equal(ctx.actions.recordIdentity(record), '记录 #10');
  assert.equal(ctx.actions.recordContext(record), '生产总览');
});

test('only successful deletions shift following rows, not failures or approval submissions', async () => {
  const ctx = editor();
  ctx.deletePlatformDynamicRecord = async () => { throw new Error(); };
  await ctx.actions.handleDelete(2);
  assert.equal(ctx.total, 3);
  assert.equal(ctx.refreshes, 0);
  assert.equal(ctx.shiftedRows, undefined);
  await ctx.actions.runBulk(ctx.data, async row => { if (row.id !== 2) throw new Error(); }, '删除');
  assert.equal(ctx.refreshes, 1);
  assert.equal(ctx.total, 2);
  assert.deepEqual([...ctx.shiftedRows], [3]);
  assert.deepEqual(ctx.data.map(row => row.id), [1,3]);
  await ctx.actions.runBulk(ctx.data, async () => {}, '提交');
  assert.equal(ctx.refreshes, 2);
  assert.equal(ctx.total, 2);
});

test('delete batches the last page fallback and never removes a matching id from a newer query', async () => {
  const ctx = editor();
  ctx.deletePlatformDynamicRecord = async () => {};
  Object.assign(ctx, {page:2, total:4, data:[{id:4}]});
  await ctx.actions.handleDelete(4);
  assert.equal(ctx.page, 1);
  assert.equal(ctx.total, 3);
  assert.equal(ctx.refreshes, 1);
  ctx.data = [{id:4}];
  ctx.deletePlatformDynamicRecord = async () => {ctx.requestIdRef.current++;};
  await ctx.actions.handleDelete(4);
  assert.equal(ctx.data.length, 1);
  assert.equal(ctx.total, 3);
});

test('versioned edit only sends visible changes, preserves original values and adopts the saved version', async () => {
  const ctx = editor();
  const original = [{qty: 2}, {qty: 2}];
  ctx.getPlatformForm = async () => response({fields: ['name', 'items', 'secret', 'hidden', 'lines'].map(field_name => ({field_name}))});
  ctx.getPlatformDynamicRecord = async () => response({
    id: 1, row_version: 7, detail_row_ids: {items: [41, 42], secret: [51], hidden: [61], lines: [71]},
    data: {name: '采购单', items: original, secret: '***', hidden: [{qty: 100}], lines: [{qty: 1}]},
    field_states: {secret: {masked: true}, hidden: {visible: false}},
  });
  await ctx.actions.openEditRecord({id: 1});
  assert.deepEqual(Object.keys(ctx.values), ['name', 'items', 'lines']);
  ctx.editingRecord._editor.details.get('items').onOrderChange([1, null]);
  ctx.values.items = [{qty: 2}, {qty: 3}];
  ctx.values.secret = [];
  ctx.values.hidden = [];
  ctx.rulesLoading = false;
  ctx.saveResult = response({id: 1, data: {}, row_version: 8});
  await ctx.actions.saveRecordForm();
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.writes)), [{
    formId: 12, id: 1, data: {name: '采购单', items: ctx.values.items}, expected: {name: '采购单', items: original},
    revision: {expected_row_version: 7, detail_row_ids: {items: [42, null]}, deleted_detail_row_ids: {items: [41]}},
  }]);
  assert.equal(ctx.detailRecord._rowVersion, 8);
});

for (const method of ['openDetail', 'openEditRecord']) {
  test(`repeated ${method} requests share one pending open and release it on failure`, async () => {
    const ctx = editor();
    ctx.editorOpen = false;
    const pending = deferred();
    let reads = 0;
    ctx.getPlatformDynamicRecord = async () => { reads++; return pending.promise; };
    const first = ctx.actions[method]({ id: 1 });
    const second = ctx.actions[method]({ id: 1 });
    assert.equal(reads, 1);
    pending.resolve(response(null));
    await Promise.all([first, second]);
    assert.equal(ctx.errors.length, 1);
    assert.equal(ctx.editorOpen, false);
    assert.equal(ctx.detailRecord, undefined);
    ctx.getPlatformDynamicRecord = async () => record(1);
    await ctx.actions[method]({ id: 1 });
    assert.equal((method === 'openDetail' ? ctx.detailRecord : ctx.editingRecord).id, 1);
    assert.equal(ctx.editorOpen, method === 'openEditRecord');
  });
}

test('read-only pages and denied editing never start an edit request', async () => {
  for (const readOnly of [true, false]) {
    const ctx = editor();
    ctx.editorOpen = false;
    ctx.readOnly = readOnly;
    ctx.platformForm.runtime_permissions = {edit: readOnly};
    let reads = 0;
    ctx.getPlatformDynamicRecord = async () => { reads++; return record(1); };
    await ctx.actions.openEditRecord({id: 1});
    assert.equal(reads, 0);
    assert.equal(ctx.editorOpen, false);
  }
});

test('a late detail cannot open over an editor and a failed record link exits loading', async () => {
  const ctx = editor();
  const pending = deferred();
  ctx.getPlatformDynamicRecord = async (_, id) => id === 1 ? pending.promise : record(id);
  const earlier = ctx.actions.openDetail({ id: 1 }, {});
  await ctx.actions.openEditRecord({ id: 2 });
  pending.resolve(record(1));
  await earlier;
  assert.equal(ctx.detailRecord, undefined);
  assert.equal(ctx.detailOrigin, undefined);
  assert.equal(ctx.editingRecord.id, 2);
  ctx.recordOnly = true;
  ctx.getPlatformDynamicRecord = async () => response(null);
  await ctx.actions.openDetail({ id: 3 });
  assert.equal(ctx.recordLinkError, '详情加载失败');
  assert.deepEqual(ctx.errors, []);
});

test('failed linked record changes offer a retry and leaving the link cancels that retry', async () => {
  const ctx = editor();
  ctx.recordOnly = true;
  ctx.detailRecord = {id:1};
  for (const detail of ['', '  ']) {
    ctx.recordLinkError = '';
    ctx.getPlatformDynamicRecord = async () => { throw {response:{data:{detail}}}; };
    await ctx.actions.openDetail({id:2});
    assert.equal(ctx.recordLinkError, '详情加载失败');
  }
  const effect = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'DynamicPage')
    .body.statements.find(node => node.getText().startsWith('useEffect(') && node.getText().includes('记录链接无效'));
  const link = ts.transpileModule(effect.getText(), {compilerOptions:{target:ts.ScriptTarget.ES2022}}).outputText;
  Object.assign(ctx, {
    linkedFormId:12, linkedRecordId:2, openDetail:ctx.actions.openDetail,
    useEffect:start=>{ctx.cleanup=start();}, deferEffect:start=>{start();return ()=>{};},
  });
  vm.runInNewContext(link,ctx);
  await new Promise(setImmediate);
  const pending = deferred();
  ctx.getPlatformDynamicRecord = () => pending.promise;
  const retry = ctx.actions.openDetail({id:2});
  ctx.cleanup();
  ctx.linkedRecordId = 0;
  vm.runInNewContext(link,ctx);
  pending.resolve(record(2));
  await retry;
  assert.equal(ctx.detailRecord,null);
  assert.equal(ctx.recordLinkError,'记录链接无效');
});

for (const method of ['getPlatformDynamicRecord', 'getPlatformForm']) {
  test(`a late ${method} response cannot replace the next editor or its layout`, async () => {
    const ctx = editor();
    ctx.editorOpen = false;
    ctx.ruleError = '上条记录的校验错误';
    ctx.ruleData = { previous: true };
    const first = deferred();
    const read = ctx[method];
    ctx[method] = () => { ctx[method] = read; return first.promise; };
    const earlier = ctx.actions.openEditRecord({ id: 1 });
    await new Promise(setImmediate);
    assert.equal(ctx.openingEditId, 1);
    await ctx.actions.openEditRecord({ id: 2 });
    assert.equal(ctx.editorOpen, true);
    assert.equal(ctx.values.name, '工单 2');
    assert.equal(ctx.ruleError, '');
    assert.equal(ctx.ruleData.previous, undefined);
    assert.equal(ctx.rulesLoading, true);
    ctx.values.name = '正在编辑工单 2';
    const gap = ctx.mutationGap;
    first.resolve(method === 'getPlatformForm' ? response({ config: { canvasSettings: { gap: 28 } } }) : record(1));
    await earlier;
    assert.equal(ctx.editingRecord.id, 2);
    assert.equal(ctx.values.name, '正在编辑工单 2');
    assert.equal(ctx.mutationGap, gap);
    assert.equal(ctx.openingEditId, undefined);
    assert.deepEqual(ctx.errors, []);
  });
}

test('changing a field during validation invalidates the pending save', async () => {
  const ctx = editor();
  const validation = deferred();
  ctx.form.validateFields = () => validation.promise;
  const saving = ctx.actions.saveRecordForm();
  ctx.values.name = '新输入的工单名称';
  ctx.actions.checkFields();
  validation.resolve({ name: '过期的工单名称' });
  await saving;
  assert.equal(ctx.values.name, '新输入的工单名称');
  assert.equal(ctx.writes.length, 0);
  assert.equal(ctx.editorOpen, true);
  assert.equal(ctx.savePending.current, false);
});

test('repeated save and cancel during a pending write do not duplicate or dismiss the edit', async () => {
  const ctx = editor();
  const pending = deferred();
  ctx.saveResult = pending.promise;
  const first = ctx.actions.saveRecordForm();
  const second = ctx.actions.saveRecordForm();
  await new Promise(setImmediate);
  assert.deepEqual(ctx.writes, [{ formId: 12, id: 1, data: { name: '修改后的工单' }, expected: { name: '工单 1' } }]);
  assert.equal(ctx.confirmLoading, true);
  ctx.actions.cancelRecordForm();
  assert.equal(ctx.editorOpen, true);
  assert.equal(ctx.refreshes, 0);
  assert.deepEqual(ctx.successes, []);
  pending.resolve(response({ id: 1, data: { name: '修改后的工单' } }));
  await Promise.all([first, second]);
  assert.equal(ctx.editorOpen, false);
  assert.equal(ctx.confirmLoading, false);
  assert.equal(ctx.detailRecord.name, '修改后的工单');
  assert.equal(ctx.successes.length, 1);
  assert.equal(ctx.refreshes, 1);
});

test('switching pages during save never opens the old record over the next page', async () => {
  const ctx = editor();
  const pending = deferred();
  ctx.saveResult = pending.promise;
  const saving = ctx.actions.saveRecordForm();
  await new Promise(setImmediate);
  ctx.editRequest.current += 1;
  pending.resolve(record(1));
  await saving;
  assert.equal(ctx.detailRecord, undefined);
  assert.equal(ctx.refreshes, 0);
  assert.equal(ctx.confirmLoading, false);
});

test('a failed save retains changes and leaves the editor ready to retry', async () => {
  const ctx = editor();
  ctx.networkError = { response: { status: 409, data: { detail: '记录已被其他人修改' } } };
  await ctx.actions.saveRecordForm();
  assert.equal(ctx.editorOpen, true);
  assert.equal(ctx.confirmLoading, false);
  assert.equal(ctx.values.name, '修改后的工单');
  assert.equal(ctx.saveError,'记录已被其他人修改');
  assert.equal(ctx.successes.length, 0);
  assert.equal(ctx.refreshes, 0);
  ctx.networkError = undefined;
  await ctx.actions.saveRecordForm();
  assert.equal(ctx.writes.length, 2);
  assert.equal(ctx.editorOpen, false);
});

test('a save requested just after typing waits for checked values and runs once', async () => {
  const ctx = editor();
  ctx.actions.checkFields();
  await ctx.actions.saveRecordForm();
  await ctx.actions.saveRecordForm();
  await ctx.actions.resumeRequestedSave();
  assert.equal(ctx.writes.length, 0);
  ctx.values.name = '校验后的工单';
  ctx.rulesLoading = false;
  await ctx.actions.resumeRequestedSave();
  await ctx.actions.resumeRequestedSave();
  assert.equal(ctx.writes.length, 1);
  assert.equal(ctx.writes[0].data.name, '校验后的工单');
});

test('more input, a failed check or cancellation withdraws an early save request', async () => {
  for (const interrupt of ['input', 'error', 'cancel']) {
    const ctx = editor();
    ctx.actions.checkFields();
    await ctx.actions.saveRecordForm();
    if (interrupt === 'input') ctx.actions.checkFields();
    if (interrupt === 'cancel') ctx.actions.cancelRecordForm();
    if (interrupt === 'error') ctx.ruleError = '校验失败';
    ctx.rulesLoading = false;
    await ctx.actions.resumeRequestedSave();
    ctx.ruleError = '';
    await ctx.actions.resumeRequestedSave();
    assert.equal(ctx.writes.length, 0, interrupt);
    assert.equal(ctx.saveAfterCheck, undefined);
  }
});

test('pending or failed rule checks block writes but allow cancellation', async () => {
  const ctx = editor();
  ctx.rulesLoading = true;
  await ctx.actions.saveRecordForm();
  ctx.rulesLoading = false;
  ctx.ruleError = '字段规则预览失败';
  await ctx.actions.saveRecordForm();
  ctx.actions.cancelRecordForm();
  assert.equal(ctx.editorOpen, false);
  assert.equal(ctx.writes.length, 0);
  assert.equal(ctx.refreshes, 0);
});

test('normal cancellation closes the form without saving or reloading', () => {
  const ctx = editor();
  ctx.actions.cancelRecordForm();
  assert.equal(ctx.editorOpen, false);
  assert.equal(ctx.writes.length, 0);
  assert.equal(ctx.refreshes, 0);
  assert.deepEqual(ctx.successes, []);
});

test('dirty close withdraws a pending save and asks once before discarding', async () => {
  const ctx = editor();
  ctx.actions.checkFields();
  await ctx.actions.saveRecordForm();
  assert.notEqual(ctx.saveAfterCheck, undefined);
  ctx.actions.requestCancel();
  assert.equal(ctx.discardPrompt, true);
  assert.equal(ctx.editorOpen, true);
  assert.equal(ctx.saveAfterCheck, undefined);
  ctx.rulesLoading = false;
  await ctx.actions.resumeRequestedSave();
  await ctx.actions.saveRecordForm();
  assert.equal(ctx.writes.length, 0);
  ctx.discardPrompt = false;
  assert.equal(ctx.values.name, '修改后的工单');
  ctx.actions.requestCancel();
  ctx.actions.cancelRecordForm();
  assert.equal(ctx.editorOpen, false);
  assert.equal(ctx.writes.length, 0);
});

test('a clean form leaves immediately without prompting', () => {
  const ctx = editor();
  ctx.formChanged = false;
  ctx.actions.requestCancel();
  assert.equal(ctx.editorOpen, false);
  assert.equal(ctx.discardPrompt, false);
});

test('edit selects the surface from the resolved schema and keeps it stable across field checks', async () => {
  const ctx = editor();
  await ctx.actions.openEditRecord({id:3});
  assert.equal(ctx.editorSession.surface, 'drawer');
  ctx.getPlatformForm = async () => response({fields:[{field_name:'items',controlType:'editable-table'}]});
  await ctx.actions.openEditRecord({id:4});
  assert.equal(ctx.editorSession.surface, 'modal');
  ctx.actions.checkFields();
  assert.equal(ctx.editorSession.surface, 'modal');
});
