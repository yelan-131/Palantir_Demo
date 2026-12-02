const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const ts = require('typescript');

function load(name) {
  if (!name.startsWith('.')) return require(name);
  const source = readFileSync(join(__dirname, '../src/pages/DataCenterWorkspace', `${name}.ts`), 'utf-8');
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  }).outputText;
  const exports = {};
  new Function('exports', 'require', compiled)(exports, load);
  return exports;
}

const { groupRelationshipGraph } = load('./relationshipTypeGroups');
const { typeGroupPositions } = load('./relationshipTypeSpatialLayout');
const { projectRelationshipPoint } = load('./relationshipLayout');

function record(id, typeId, typeName, level) {
  return { id, typeId, typeName, level, key: id, values: {} };
}

function connection(id, source, target, extras = {}) {
  return { id, source, target, relationId: 'relation', code: 'relation', label: '关联', ...extras };
}

test('groups records by type while keeping concrete endpoints and matching evidence', () => {
  const batchA = record('batch-a', 10, '生产批次', 2);
  const batchB = record('batch-b', 10, '生产批次', 0);
  const machineA = record('machine-a', 20, '设备', 1);
  const machineB = record('machine-b', 20, '设备', 1);
  const linkA = connection('link-a', batchA.id, machineA.id, {
    evidence: { sourceField: '设备编号', sourceValue: 'A', targetField: '编号', targetValue: 'A' },
  });
  const linkB = connection('link-b', batchB.id, machineB.id);
  const missingLink = connection('unavailable', batchB.id, 'unavailable');
  const view = groupRelationshipGraph([batchA, batchB, machineA, machineB, batchA], [linkA, linkB, linkA, missingLink]);

  assert.deepEqual(view.types.map(({ id, level, records }) => [id, level, records.map(item => item.id)]), [
    [10, 0, ['batch-a', 'batch-b']],
    [20, 1, ['machine-a', 'machine-b']],
  ]);
  assert.equal(view.relations.length, 1);
  assert.deepEqual(view.relations[0].records, [linkA, linkB]);
  assert.equal(view.nodes.get('machine-b'), machineB);
});

test('keeps directed and candidate groups distinct and groups symmetric candidates across both orientations', () => {
  const batch = record('batch', 10, '生产批次', 0);
  const machine = record('machine', 20, '设备', 1);
  const linked = connection('linked', batch.id, machine.id);
  const reverse = connection('reverse', machine.id, batch.id);
  const suggestion = connection('suggested', batch.id, machine.id, { kind: 'candidate' });
  const symmetric = connection('candidate-reverse', machine.id, batch.id, { kind: 'candidate', symmetric: true });
  const symmetricOtherWay = connection('candidate-forward', batch.id, machine.id, { kind: 'candidate', symmetric: true });
  const { relations } = groupRelationshipGraph([batch, machine], [linked, reverse, suggestion, symmetric, symmetricOtherWay]);

  assert.deepEqual(relations.map(group => [group.source.id, group.target.id, group.kind, !!group.symmetric, group.records.length]), [
    [10, 20, undefined, false, 1],
    [20, 10, undefined, false, 1],
    [10, 20, 'candidate', false, 1],
    [10, 20, 'candidate', true, 2],
  ]);
  assert.deepEqual(relations[3].records, [symmetric, symmetricOtherWay]);
});

test('spatial overview places related and isolated types apart with depth in the starting view', () => {
  const objects = [
    record('batch', 3, '生产批次', 0),
    record('equipment', 9, '设备', 0),
    record('area', 12, '区域', 0),
    record('operator', 18, '操作人', 0),
    record('isolated', 23, '公司', 0),
  ];
  const links = [
    connection('batch-equipment', 'batch', 'equipment'),
    connection('equipment-area', 'equipment', 'area'),
    connection('equipment-operator', 'equipment', 'operator'),
  ];
  const { types, relations } = groupRelationshipGraph(objects, links);
  const points = typeGroupPositions(types, relations, true);
  assert.deepEqual([...points.keys()], ['3', '9', '12', '18', '23']);
  assert.equal(new Set([...points.values()].map(point => point.z)).size, 5);
  assert(points.get('3').y < points.get('9').y && points.get('9').y < points.get('12').y);
  const camera = { yaw: -0.45, pitch: 0.22, zoom: 1, offsetX: 0, offsetY: 0 };
  const viewport = { width: 720, height: 540 };
  const visible = [...points.values()].map(point => projectRelationshipPoint(point, camera, viewport));
  for (const [index, left] of visible.entries()) {
    for (const right of visible.slice(index + 1)) {
      assert(Math.hypot(left.x - right.x, left.y - right.y) > 24);
    }
  }
});

test('discovering candidate peers leaves confirmed spatial positions fixed', () => {
  const objects = [record('batch', 3, '生产批次', 0), record('equipment', 9, '设备', 1), record('area', 12, '区域', 2)];
  const links = [connection('batch-equipment', 'batch', 'equipment'), connection('equipment-area', 'equipment', 'area')];
  const baseline = groupRelationshipGraph(objects, links);
  const extended = groupRelationshipGraph([...objects].reverse().concat(
    record('candidate', 33, '候选区域', 1),
    record('candidate-existing-type', 12, '区域', 1),
  ), [...links].reverse().concat(
    connection('inferred', 'equipment', 'candidate', { kind: 'candidate' }),
    connection('inferred-in-existing-type', 'batch', 'candidate-existing-type', { kind: 'candidate' }),
  ));
  const initialPoints = typeGroupPositions(baseline.types, baseline.relations, false);
  const extendedPoints = typeGroupPositions(extended.types, extended.relations, false);
  for (const [id, point] of initialPoints) assert.deepEqual(extendedPoints.get(id), point);
  assert(extendedPoints.has('33'));
});
