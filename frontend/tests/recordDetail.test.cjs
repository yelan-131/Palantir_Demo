const test = require('node:test');
const assert = require('node:assert/strict');
const { renderToStaticMarkup } = require('react-dom/server');
const { load, formFields, history, readOnlyForm, workflowDisplay } = require('./recordFormRuntime.cjs');

const detail = load('pages/DynamicPage/RecordDetail.tsx', {
  'react-router-dom': { Link: ({ to, children }) => require('react').createElement('a', { href: to }, children) },
  '@/components/RecordDetail/ReadOnlyRecordForm': readOnlyForm,
  '@/components/RecordDetail/ApprovalHistory': history,
  '@/utils/dateTime': load('utils/dateTime.ts'),
});

function tabs(fields, record, config = {}, labels = {}) {
  return detail.default({
    formId: 7, formName: '物料档案', record: { id: 3, ...record },
    fields: formFields.visibleDetailFields(fields, record._fieldStates),
    view: formFields.publishedFormLayout(config), labels,
  }).props.items;
}

const field = (field_name, label, options) => ({ field_name, label, field_type: 'string', ...options });
const node = (fieldName, slotId) => ({ kind: 'field', id: fieldName, fieldName, slotId });

test('detail uses the published field order, groups, tabs, title and read-only controls', () => {
  const items = tabs([
    field('name', '物料名称', { required: true }), field('code', '物料编码', { generated_code: true }),
    field('unit', '计量单位', { field_type: 'enum', enum_values: { pc: '件' } }),
    field('note', '存储要求', { controlType: 'textarea' }), field('unused', '未放置的字段'),
  ], { code: 'FG-AI-TEST-001', name: '样件', unit: 'pc', note: '干燥存放' }, {
    formAppearance: { title: '产品信息', description: '档案预览', titleAlign: 'center' },
    canvasSettings: { gap: 18 },
    formLayout: { version: 2, nodes: [
      { id: 'basic', kind: 'group', label: '基础信息', layout: { collapsible: true }, children: [
        { id: 'columns', kind: 'two-columns', label: '物料信息', children: [node('code', '0'), node('name', '1')] },
      ] },
      { id: 'extra', kind: 'tabs', layout: { tabs: [{ id: 'a', label: '规格与计量' }, { id: 'b', label: '存储信息' }] },
        children: [node('unit', 'a'), node('note', 'b')] },
    ] },
  });
  assert.deepEqual(Array.from(items, tab => tab.label), ['表单数据']);
  const html = renderToStaticMarkup(items[0].children);
  assert.match(html, /产品信息.*档案预览.*gap:18px.*基础信息.*物料信息.*物料编码.*物料名称.*规格与计量.*存储信息/s);
  assert.match(html, /runtime-layout-columns/);
  assert.match(html, /<input[^>]*disabled[^>]*value="FG-AI-TEST-001"/);
  assert.match(html, /<input[^>]*readonly[^>]*value="样件"/i);
  assert.match(html, /ant-select-disabled.*件/s);
  assert.match(html, /<textarea[^>]*readonly[^>]*>干燥存放/i);
  assert.doesNotMatch(html, /未放置的字段|发起人|当前节点|<form\b/);
});

test('hidden, private and unauthorized fields do not render even when placed in a group', () => {
  const fields = [field('public', '名称'), field('secret', '隐藏'), field('absent', '无权限'),
    field('off', '不在表单', { visible_in_form: false }), field('_private', '内部')];
  const [form] = tabs(fields, {
    public: '公开', secret: '保密', absent: '不可见', _private: '原始信息',
    _fieldStates: { public: { copyMode: 'disabled' }, secret: { visible: false }, _private: {}, off: {} },
  }, { formLayout: { version: 2, nodes: [node('public'), {
    kind: 'group', id: 'private', label: '隐藏组', children: fields.slice(1).map(f => node(f.field_name)),
  }] } });
  const html = renderToStaticMarkup(form.children);
  assert.match(html, /data-copy-mode="disabled".*公开/s);
  assert.doesNotMatch(html, /隐藏|无权限|保密|不可见|不在表单|内部|原始信息/);
});

test('legacy layout respects masking, relation labels and download-only attachments', () => {
  const [form] = tabs([
    field('owner', '负责人', { field_type: 'relation' }), field('supplier', '供应商', { field_type: 'relation' }),
    field('files', '附件', { controlType: 'upload' }),
  ], {
    owner: 19, supplier: '***', files: [{ id: 12, name: '检验单.pdf' }],
    _fieldStates: { owner: {}, supplier: { masked: true, copyMode: 'maskedCopy', copyText: '***' }, files: {} },
  }, {}, { owner: { 19: '采购员' }, supplier: { '***': '不应解析' } });
  const html = renderToStaticMarkup(form.children);
  assert.match(html, /mf-canon-form-grid.*采购员.*data-copy-mode="maskedCopy".*value="\*\*\*".*检验单.pdf/s);
  assert.doesNotMatch(html, /不应解析|type="file"|移除|删除/);
});

test('progress shows only ordered actions and comments without the redundant summary or workflow lookup', () => {
  const items = tabs([field('name', '名称')], { name: '轴承', _approval: {
    status: 'approved', workflow_id: 9, history: [
      { action: 'draft', actor_name: '提交人甲' }, { action: 'submit', workflow_id: 8 },
      { action: 'reject', actor_name: '审批人乙', created_at: new Date(2026, 11, 14, 11, 30, 47).toISOString(), comment: '请填写规格' },
      { action: 'edit', comment: '已补齐规格' },
      { action: 'submit', workflow_id: 9 }, { action: 'approve', actor_name: '审批人乙' },
    ],
  } });
  assert.deepEqual(Array.from(items, tab => tab.label), ['表单数据', '流程进度']);
  assert.doesNotMatch(renderToStaticMarkup(items[0].children), /审批与修改记录|提交人甲|已补齐规格/);
  const html = renderToStaticMarkup(items[1].children);
  assert.match(html, /审批与修改记录.*mf-history-steps.*保存草稿.*提交人甲.*提交审批.*驳回.*请填写规格.*修改草稿.*已补齐规格.*重新提交.*审批通过.*审批人乙/s);
  assert.equal(html.match(/data-round-start="true"/g)?.length, 1);
  assert.match(html, /<li[^>]*data-round-start="true"><div class="mf-history-row"><strong class="mf-history-action">修改草稿<\/strong>/);
  assert.match(html, /<div class="mf-history-row"><strong class="mf-history-action">驳回<\/strong><span class="mf-history-actor">审批人乙<\/span><time>2026-12-14 11:30<\/time><\/div><p>请填写规格<\/p>/);
  assert.doesNotMatch(html, /所属应用|业务表单|发起人|记录编号|当前节点|当前处理人|workflow-business-sheet-grid/);
});

test('a single draft fills one history entry without repeating its timestamp', () => {
  const items = tabs([field('name', '名称')], { _approval: {
    status: 'draft', history: [{ action: 'draft', actor_name: '填报人', created_at: '2026-11-17T11:13:00' }],
  } });
  const html = renderToStaticMarkup(items[1].children);
  assert.match(html, /保存草稿.*填报人.*<time>2026-11-17/s);
  assert.equal(html.match(/2026-11-17/g).length, 1);
  assert.doesNotMatch(html, /未提交|所属应用|记录编号|data-round-start/);
});

test('only an active approval with an instance links to the workflow from the progress tab', () => {
  const approvalTabs = (status, workflow_id) => tabs([field('name', '名称')], {
    _approval: { status, workflow_id },
  });
  const pending = approvalTabs('pending', 9);
  assert.doesNotMatch(renderToStaticMarkup(pending[0].children), /流程与待办/);
  assert.match(renderToStaticMarkup(pending[1].children),
    /href="\/workflow\?tab=initiated&amp;source_form_id=7&amp;source_record_id=3&amp;instance_id=9">在流程与待办中打开<\/a>/);

  for (const [status, instanceId] of [['draft', undefined], ['pending', undefined], ['approved', 9], ['rejected', 8]]) {
    assert.doesNotMatch(renderToStaticMarkup(approvalTabs(status, instanceId)[1].children), /流程与待办/);
  }
});

test('workflow uses the exact same published form and renders only submitted, permitted fields', () => {
  const fields = [field('quantity', '数量', { field_type: 'integer' }), field('unit', '计量单位', {
    field_type: 'enum', enum_values: { pc: '件' },
  }), field('hidden', '工作流隐藏字段'), field('missing', '未获授权')];
  const submitted = [
    { field_name: 'unit', value: 'pc' }, { field_name: 'quantity', old_value: 0, value: 45, new_value: 10 },
    { field_name: 'hidden', value: '隐藏值', visible: false }, { field_name: 'outside', value: '表单以外' },
  ];
  const snapshot = workflowDisplay.workflowFormData(fields, submitted, 3);
  const view = formFields.publishedFormLayout({
    formLayout: { version: 2, nodes: [
      { kind: 'group', id: 'main', label: '物料信息', children: [node('unit'), node('quantity'), node('hidden'), node('missing')] },
    ] },
  });
  const html = renderToStaticMarkup(require('react').createElement(readOnlyForm.default, {
    ...snapshot, view, formId: 7, formName: '物料档案',
  }));
  assert.match(html, /物料信息.*计量单位.*ant-select-disabled.*件.*数量.*ant-input-number-disabled.*value="10".*查看数量变更前的值.*<span>0<\/span>/s);
  assert.doesNotMatch(html, /工作流隐藏字段|未获授权|隐藏值|表单以外|value="45"/);
});

test('two submissions of one record keep distinct values, masked relations and table snapshots', () => {
  const fields = [field('description', '描述'), field('lookup', '关系', {field_type: 'relation'}),
    field('lines', '明细', { controlType: 'readonly-table', typeSettings: { sourceFormId: 17 } })];
  const snapshot = description => workflowDisplay.workflowFormData(fields, [
    { field_name: 'description', value: description },
    { field_name: 'lookup', value: '••••••', value_labels: { '••••••': '真实姓名' }, old_value: '不应泄露' },
    { field_name: 'lines', value: [{ part: description }] },
  ], 3);
  const rejected = snapshot('首次提交');
  const approved = snapshot('补充后提交');
  assert.equal(approved.record.description, '补充后提交');
  assert.equal(rejected.record.description, '首次提交');
  assert.equal(rejected.record._fieldStates.lookup.masked, true);
  assert.equal(rejected.labels.lookup, undefined);
  assert.equal(rejected.previousValues.lookup, undefined);
  assert.equal(rejected.fields[2].typeSettings.sourceFormId, undefined);
  assert.equal(rejected.record.lines[0].part, '首次提交');
  assert.equal(fields[2].typeSettings.sourceFormId, 17);
});
