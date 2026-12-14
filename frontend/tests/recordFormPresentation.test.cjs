const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const dayjs = require('dayjs');
const ts = require('typescript');

function load(name) {
  const source = readFileSync(join(__dirname, '../src/utils', name + '.ts'), 'utf8');
  const context = { exports: {}, require };
  runInNewContext(ts.transpileModule(source, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, esModuleInterop: true,
  } }).outputText, context);
  return context.exports;
}

const { recordFormPresentation, recordFormSnapshot, changedRecordFieldNames, hasRecordFormChanges } = load('recordFormPresentation');
const { beginRecordEdit } = load('recordEdit');
const field = (field_name, extras = {}) => ({ field_name, field_type: 'string', ...extras });
const fields = Array.from({length: 8}, (_, i) => field('input' + i));
const node = fieldName => ({ kind: 'field', id: fieldName, fieldName });

test('the eight-input limit counts editable business inputs once', () => {
  const schema = [...fields, fields[0], field('_created_at'), field('auto', {generated_code: true}),
    field('shown', {controlType: 'readonly-text'}), field('hidden', {visible_in_form: false}),
    field('private'), field('calculated'), field('inactive')];
  const states = {private: {masked: true}, calculated: {readonly: true}, inactive: {visible: false}};
  assert.equal(recordFormPresentation(schema, null, states), 'drawer');
  assert.equal(recordFormPresentation([...schema, field('extra')], null, states), 'modal');
  assert.equal(recordFormPresentation(fields.map(item => ({...item, label: '任意业务名称'}))), 'drawer');
});

test('flat layouts honor field placement and initial permissions, complex groups stay centered', () => {
  const schema = [...fields, field('computed'), field('unbound', {controlType: 'upload'})];
  const layout = [{id: 'separator', kind: 'divider'}, ...fields.map(item => node(item.field_name)), {...node('computed'), readonly: true}];
  assert.equal(recordFormPresentation(schema, layout), 'drawer');
  for (const kind of ['tabs', 'container', 'two-columns']) {
    assert.equal(recordFormPresentation(fields, [{kind, id: 'group', children: [node('input0')]}]), 'modal');
  }
});

test('tables, attachments and rich content reserve room even before rule evaluation', () => {
  for (const controlType of ['editable-table', 'readonly-table', 'upload', 'rich-text', 'richText']) {
    const schema = [field('notes', {controlType})];
    assert.equal(recordFormPresentation(schema, null, {notes: {visible: false}}), 'modal', controlType);
  }
  for (const field_type of ['table', 'subtable', 'attachment', 'json']) {
    assert.equal(recordFormPresentation([field('detail', {field_type})]), 'modal');
  }
  assert.equal(recordFormPresentation([field('detail', {controlType: 'editable-table'})], null, {}, new Set(['detail'])), 'drawer');
  assert.equal(recordFormPresentation([field('tags', {field_type: 'json', controlType: 'select'})]), 'drawer');
});

test('empty controls are clean, while an explicit zero, false, cleared text and whitespace are edits', () => {
  const schema = ['text', 'flag', 'count', 'tags', 'note'].map(name => field(name));
  const start = recordFormSnapshot({text: '原值', flag: null}, schema);
  assert.equal(hasRecordFormChanges(start, {text: '原值', tags: [], flag: '', count: undefined}, schema), false);
  const current = {flag: false, count: 0, tags: [], note: ' ', extra: 'unknown'};
  assert.deepEqual([...changedRecordFieldNames(start, current, schema)], ['text', 'flag', 'count', 'note']);
  assert.equal(hasRecordFormChanges(start, current, schema), true);
  assert.equal(hasRecordFormChanges(start, {text: '原值'}, schema), false);
});

test('calendar dates, timestamps and date ranges compare in displayed local units', () => {
  const schema = [field('day', {field_type: 'date'}), field('time', {field_type: 'datetime'}),
    field('period', {controlType: 'datetime', typeSettings: {dateMode: 'range'}})];
  const start = recordFormSnapshot({day: '2026-04-12', time: '2026-04-12 09:20:30', period: ['2026-04-12', '2026-04-13']}, schema);
  const time = dayjs('2026-04-12T09:20:30');
  const current = {day: time, time, period: [time, time.add(1, 'day')]};
  assert.equal(hasRecordFormChanges(start, current, schema), false);
  assert.deepEqual([...changedRecordFieldNames(start, {...current, time: time.add(1, 'second'), period: current.period.slice().reverse()}, schema)], ['time', 'period']);
});

test('a snapshot is detached from nested values and independent of object insertion order', () => {
  const schema = [field('rows', {controlType: 'editable-table'}), field('tags')];
  const current = {rows: [{qty: 1, code: 'A'}], tags: ['B', 'C']};
  const start = recordFormSnapshot(current, schema);
  current.rows[0].qty = 2;
  assert.deepEqual([...changedRecordFieldNames(start, current, schema)], ['rows']);
  current.rows[0] = {code: 'A', qty: 1, note: undefined};
  assert.equal(hasRecordFormChanges(start, current, schema), false);
  current.tags.reverse();
  assert.deepEqual([...changedRecordFieldNames(start, current, schema)], ['tags']);
});

test('policy changes, generated values and unavailable detail rows are excluded', () => {
  const schema = [field('code', {generated_code: true}), field('total'), field('hidden'), field('secret'),
    field('withheld', {controlType: 'editable-table'}), field('price')];
  const editor = beginRecordEdit({data: {}, row_version: 2, field_states: {secret: {masked: true}}}, schema);
  const start = recordFormSnapshot({}, schema);
  const current = {code: 'A', total: 12, hidden: 3, secret: '***', withheld: [{}], price: 5};
  const states = {total: {readonly: true}, hidden: {visible: false}};
  assert.deepEqual([...changedRecordFieldNames(start, current, schema, states, editor)], ['price']);
  assert.equal(hasRecordFormChanges(start, current, schema, {...states, price: {masked: true}}, editor), false);
});

test('a preview locking user input still prompts on close without counting computed values', () => {
  const schema = [field('name'), field('total')];
  const start = recordFormSnapshot({}, schema);
  const states = {name:{readonly:true}, total:{readonly:true}};
  const typed = new Set(['name']);
  const dirty = values => hasRecordFormChanges(start, values, schema, states, undefined, typed);
  assert.equal(dirty({name:'工单', total:12}), true);
  assert.equal(dirty({name:'', total:12}), false);
  assert.deepEqual([...changedRecordFieldNames(start, {name:'工单', total:12}, schema, states)], []);
});

test('turning a switch back off protects retained input without exposing hidden fields to a write', () => {
  const schema = [field('enabled'), field('note')];
  const data = {enabled:false};
  const states = {note:{visible:false}};
  const start = recordFormSnapshot(data, schema);
  const typed = new Set(['enabled','note']);
  const current = {...data, note:'保留内容'};
  const editing = beginRecordEdit({data, row_version:1, field_states:states}, schema);
  for (const editor of [undefined, editing]) {
    assert.equal(hasRecordFormChanges(start, current, schema, states, editor, typed), true);
    assert.equal(hasRecordFormChanges(start, data, schema, states, editor, typed), false);
    assert.equal(hasRecordFormChanges(start, {...data, note:''}, schema, states, editor, typed), false);
    assert.deepEqual([...changedRecordFieldNames(start, current, schema, states, editor)], []);
  }
  assert.equal('note' in editing.update(current, states).data, false);
});

test('clearing a nonempty value is an edit until the original value is restored, even across a temporary hide', () => {
  const schema = [field('enabled'), field('note')];
  const original = {enabled:false, note:'原值'};
  const start = recordFormSnapshot(original, schema);
  const typed = new Set(['enabled', 'note']);
  for (const visible of [true, false]) {
    const states = {note:{visible}};
    const dirty = note => hasRecordFormChanges(start, {...original, note}, schema, states, undefined, typed);
    assert.equal(dirty(''), true);
    assert.equal(dirty('原值'), false);
  }
});

test('restoring edited cells is clean but replacing a detail with the same text is a real change', () => {
  const schema = [field('lines', {controlType: 'editable-table'})];
  const data = {lines: [{name: 'A'}]};
  const editor = beginRecordEdit({data, row_version: 1, detail_row_ids: {lines: [90]}}, schema);
  const start = recordFormSnapshot(data, schema);
  const track = editor.details.get('lines');
  track.onOrderChange([0]);
  assert.equal(hasRecordFormChanges(start, {lines: [{name: 'B'}]}, schema, {}, editor), true);
  assert.equal(hasRecordFormChanges(start, data, schema, {}, editor), false);
  track.onOrderChange([]);
  track.onOrderChange([null]);
  assert.deepEqual([...changedRecordFieldNames(start, data, schema, {}, editor)], ['lines']);
});
