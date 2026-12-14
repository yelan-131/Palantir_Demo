const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');

const source = file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));
function load(code, dependencies = {}, globals = {}) {
  const context = {exports: {}, ...globals, require: name => dependencies[name] ?? require(name)};
  vm.runInNewContext(ts.transpileModule(code, {compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
  }}).outputText, context);
  return context.exports;
}

const {beginRecordEdit} = load(source('utils/recordEdit.ts'));
const detail = () => ({row_version: 4, data: {lines: [{qty: 2}, {qty: 2}]}, detail_row_ids: {lines: [90, 91]}});

test('editing, adding and removing via the table widget never injects identifiers into row values', () => {
  let columns, add;
  const source = detail();
  const editor = beginRecordEdit(source);
  const field = editor.details.get('lines');
  const stub = () => null;
  const Widget = load(fs.readFileSync(path.join(__dirname, '../src/components/FormWidgets/FieldControl.tsx'), 'utf8'), {
    '@/hooks/useRequestEffect': {useRequestEffect: React.useEffect},
    '@/components/Icon/ant': {DeleteOutlined: stub, PlusOutlined: stub},
    '@/components/FieldProtection': {default: ({children}) => children},
    '@/utils/uuid': {}, '@/utils/formControls': {}, '@/services/api': {},
    antd: {
      Space: ({children}) => children,
      Table: props => { columns = props.columns; return null; },
      Button: props => { add = props.onClick; return null; },
      InputNumber: stub,
    },
  }).default;
  let value = source.data.lines;
  function render() {
    renderToStaticMarkup(React.createElement(Widget, {
      type: 'editable-table', value, onChange: next => { value = next; },
      onRowOrderChange: field.onOrderChange,
      settings: {columns: [{key: 'qty', type: 'number', label: '数量'}]},
    }));
  }
  render();
  columns[1].render(null, value[0], 0).props.onClick();
  render();
  columns[0].render(null, value[0], 0).props.onChange(6);
  render();
  add();
  render();
  columns[0].render(null, value[1], 1).props.onChange(8);
  assert.deepEqual(value.map(row => Reflect.ownKeys(row)).flat().join(), 'qty,qty');
  assert.deepEqual(plain(editor.visible({lines: value})), {lines: [{qty: 6}, {qty: 8}]});
  assert.deepEqual(plain(editor.previewResult({lines: [], sum: 14})), {sum: 14});
  assert.deepEqual(plain(editor.update({lines: value})), {
    data: {lines: [{qty: 6}, {qty: 8}]},
    revision: {expected_row_version: 4, detail_row_ids: {lines: [91, null]}, deleted_detail_row_ids: {lines: [90]}},
  });
  assert.deepEqual(source, detail());
});

test('equal-value reordering and clearing keep explicit identities across retries', () => {
  const source = detail();
  const editor = beginRecordEdit(source);
  const field = editor.details.get('lines');
  field.onOrderChange([1, 0]);
  for (let i = 0; i < 2; i++) {
    assert.deepEqual(plain(editor.update(source.data).revision), {
      expected_row_version: 4, detail_row_ids: {lines: [91, 90]}, deleted_detail_row_ids: {lines: []},
    });
  }
  field.onOrderChange([]);
  assert.deepEqual(plain(editor.update({lines: []})), {
    data: {lines: []}, revision: {expected_row_version: 4, detail_row_ids: {lines: []}, deleted_detail_row_ids: {lines: [90, 91]}},
  });
});

test('untouched, unmounted, hidden, masked and read-only fields send neither values nor ID maps', () => {
  const editor = beginRecordEdit(detail());
  const unchanged = {data: {title: '单据'}, revision: {expected_row_version: 4}};
  assert.deepEqual(plain(editor.update({title: '单据', ...detail().data})), unchanged);
  editor.details.get('lines').onOrderChange([]);
  assert.deepEqual(plain(editor.update({title: '单据'})), unchanged);
  for (const state of [{visible: false}, {masked: true}, {readonly: true}]) {
    assert.deepEqual(plain(editor.update({title: '单据', lines: []}, {lines: state})), unchanged);
  }
  assert.equal(beginRecordEdit({data: {lines: []}}), undefined);
  const withheld = beginRecordEdit({row_version: 1, data: {}, detail_row_ids: {}},
    [{field_name: 'lines', controlType: 'editable-table'}]);
  assert.deepEqual(plain(withheld.update({lines: []})), {data: {}, revision: {expected_row_version: 1}});
  assert.deepEqual(plain(withheld.previewResult({lines: []})), {});
});

test('invalid versions, missing or duplicate identities and invalid moves do not silently replace rows', () => {
  for (const row_version of [null, 0, 1.5, '1']) assert.throws(() => beginRecordEdit({...detail(), row_version}));
  for (const lines of [[90], [0, 1], [90, 90], [90, null]]) {
    assert.throws(() => beginRecordEdit({...detail(), detail_row_ids: {lines}}));
  }
  const editor = beginRecordEdit(detail());
  const field = editor.details.get('lines');
  for (const order of [[1, 1], [2], [-1]]) assert.throws(() => field.onOrderChange(order));
  field.onOrderChange([1]);
  assert.throws(() => editor.update(detail().data));
});

test('the API sends the optimistic version in the update and approval body and in delete query params', async () => {
  const api = {put: async (...args) => args, post: async (...args) => args, delete: async (...args) => args};
  const service = source('services/api.ts');
  const client = load(service.slice(service.indexOf('export const updatePlatformDynamicRecord ='),
    service.indexOf('export const listPlatformMenuNodes =')), {}, {api, window: {dispatchEvent() {}}, CustomEvent: class {}});
  const url = '/forms/3/records/9';
  const meta = {expected_row_version: 4, detail_row_ids: {lines: [91]}, deleted_detail_row_ids: {lines: [90]}};
  const data = {lines: [{qty: 3}]}, expected = detail().data;
  assert.deepEqual(plain(await client.updatePlatformDynamicRecord(3, 9, data, expected, meta)),
    [url, {data, expected_values: expected, ...meta}]);
  assert.deepEqual(plain(await client.submitPlatformDynamicRecord(3, 9, 'draft', 4)),
    [url + '/submit', {expected_status: 'draft', expected_row_version: 4}]);
  assert.deepEqual(plain(await client.deletePlatformDynamicRecord(3, 9, 4)), [url, {params: {expected_row_version: 4}}]);
  assert.deepEqual(plain(await client.updatePlatformDynamicRecord(3, 9, data, expected)), [url, {data, expected_values: expected}]);
  assert.deepEqual(plain(await client.submitPlatformDynamicRecord(3, 9, 'draft')), [url + '/submit', {expected_status: 'draft'}]);
  assert.equal((await client.deletePlatformDynamicRecord(3, 9))[1], undefined);
});

test('regular input forwards edits and the masked branch stays disabled without touching line identity', () => {
  let input, changed;
  const Widget = load(source('components/FormWidgets/FieldControl.tsx'), {
    '@/hooks/useRequestEffect': {useRequestEffect: React.useEffect},
    '@/components/Icon/ant': {},
    '@/components/FieldProtection': {default: ({children}) => children},
    '@/utils/uuid': {}, '@/utils/formControls': {}, '@/services/api': {},
    antd: {Input: props => { input = props; return null; }},
  }).default;
  const props = {
    type: 'text', value: 'abc', onChange: value => { changed = value; },
    onRowOrderChange: () => assert.fail('unexpected detail edit'),
  };
  renderToStaticMarkup(React.createElement(Widget, props));
  input.onChange({target: {value: 'edited'}});
  assert.equal(changed, 'edited');
  renderToStaticMarkup(React.createElement(Widget, {...props, masked: true, value: '•••'}));
  assert.equal(input.disabled, true);
  assert.equal(input.value, '•••');
  assert.equal(input.onChange, undefined);
});
