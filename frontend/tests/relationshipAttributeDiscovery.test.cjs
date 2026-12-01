const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const ts = require('typescript');

function loadDiscoveryModule(name) {
  const source = readFileSync(join(__dirname, '../src/pages/DataCenterWorkspace', `${name}.ts`), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  });
  const loaded = {};
  new Function('exports', outputText)(loaded);
  return loaded;
}

const { prepareAttributeDiscoveryProfile, compareAttributeDiscoveryProfiles } = loadDiscoveryModule('relationshipAttributeDiscovery');
const { prepareRelationshipReferenceProfile, compareRelationshipReferenceProfiles } = loadDiscoveryModule('relationshipReferenceDiscovery');

// Synthetic records with separate models for the valve, its material, and its burst tests.
const discoveryModel = (typeId, fields) => ({
  typeId,
  fields,
  record_binding: {
    key_field: 'record_no',
    property_fields: Object.fromEntries(fields.map(({ code }) => [code, code])),
  },
});
const valveModel = discoveryModel(1, [
  { code: 'record_no', label: '水阀编号', type: 'text' },
  { code: 'body_grade_no', label: '阀体材料牌号', type: 'text' },
  { code: 'cover_grade_no', label: '阀盖材料牌号', type: 'text' },
]);
const materialModel = discoveryModel(2, [
  { code: 'record_no', label: '材料牌号', type: 'text' },
]);
const burstModel = discoveryModel(3, [
  { code: 'record_no', label: '爆破试验编号', type: 'text' },
  { code: 'valve_no', label: '水阀编号', type: 'text' },
  { code: 'test_location', label: '试验场所', type: 'text' },
  { code: 'test_temperature', label: '试验温度', type: 'text' },
  { code: 'test_medium', label: '试验介质', type: 'text' },
  { code: 'result_type', label: '结果类型', type: 'text' },
  { code: 'burst_min_mpa', label: '爆破压力最小值 (MPa)', type: 'number' },
  { code: 'burst_max_mpa', label: '爆破压力最大值 (MPa)', type: 'number' },
]);

const materialRecord = { record_no: 'TEST-GRADE-A' };
const valveRecord = {
  record_no: 'TEST-VALVE-03',
  body_grade_no: materialRecord.record_no,
  cover_grade_no: materialRecord.record_no,
};
const gasConditions = {
  test_location: '车间',
  test_temperature: '室温',
  test_medium: '气体',
  result_type: '区间',
};
const threeWayGas = {
  ...gasConditions,
  record_no: 'TEST-BURST-03-GAS',
  valve_no: valveRecord.record_no,
  burst_min_mpa: 1.4,
  burst_max_mpa: 1.6,
};
const fiveWayGas = {
  ...gasConditions,
  record_no: 'TEST-BURST-05-GAS',
  valve_no: 'TEST-VALVE-05',
  burst_min_mpa: 1.3,
  burst_max_mpa: 1.6,
};
const threeWayLiquid = {
  ...threeWayGas,
  record_no: 'TEST-BURST-03-LIQUID',
  test_medium: '液体',
};

function profile(values, maskedFields = []) {
  return prepareAttributeDiscoveryProfile({ key: values.record_no, values, maskedFields }, burstModel);
}

function referenceProfile(model, values, maskedFields = []) {
  return prepareRelationshipReferenceProfile({ typeId: model.typeId, key: values.record_no, values, maskedFields }, model);
}

test('a valve discovers its material and both of its own burst tests across separate models', () => {
  const valve = referenceProfile(valveModel, valveRecord);
  const material = referenceProfile(materialModel, materialRecord);
  const materialMatch = compareRelationshipReferenceProfiles(valve, material);

  assert.equal(materialMatch.strength, 1);
  assert.deepEqual(materialMatch.evidence.map(({ sourceCode, targetCode }) => [sourceCode, targetCode]).sort(), [
    ['body_grade_no', 'record_no'], ['cover_grade_no', 'record_no'],
  ]);
  for (const record of [threeWayGas, threeWayLiquid]) {
    const burst = referenceProfile(burstModel, record);
    const match = compareRelationshipReferenceProfiles(valve, burst);
    assert.equal(match.strength, 1);
    assert.equal(match.evidence[0].targetCode, 'valve_no');
  }
  const unrelated = referenceProfile(burstModel, fiveWayGas);
  assert.equal(compareRelationshipReferenceProfiles(valve, unrelated), undefined);
});

test('masked material identifiers do not produce a material reference', () => {
  const valve = referenceProfile(valveModel, valveRecord, ['cover_grade_no', 'body_grade_no']);
  const material = referenceProfile(materialModel, materialRecord);
  assert.equal(compareRelationshipReferenceProfiles(valve, material), undefined);
});

test('same-condition burst records match by complete ranges with both original fields as evidence', () => {
  const match = compareAttributeDiscoveryProfiles(profile(threeWayGas), profile(fiveWayGas));

  assert.ok(Math.abs(match.strength - 2 / 3) < 1e-12);
  assert.equal(match.matchingCount, 1);
  assert.equal(match.comparedCount, 1);
  assert.deepEqual(match.matchedContext.map(item => item.sourceValue).sort(), ['区间', '室温', '气体', '车间']);
  const [evidence] = match.evidence;
  assert.equal(evidence.rule, 'interval-overlap');
  assert.equal(evidence.unit, 'MPa');
  assert.deepEqual(evidence.overlap, [1.4, 1.6]);
  assert.deepEqual(evidence.union, [1.3, 1.6]);
  assert.deepEqual(evidence.sourceFields.map(({ code, value }) => [code, value]), [
    ['burst_min_mpa', 1.4], ['burst_max_mpa', 1.6],
  ]);
  assert.deepEqual(evidence.targetFields.map(({ code, value }) => [code, value]), [
    ['burst_min_mpa', 1.3], ['burst_max_mpa', 1.6],
  ]);
});

test('overlap cannot form a candidate across different protocols, result types or inaccessible context', () => {
  const sourceProfile = profile(threeWayGas);

  assert.equal(compareAttributeDiscoveryProfiles(sourceProfile, profile(threeWayLiquid)), undefined);
  for (const patch of [{ test_location: '试验室' }, { test_temperature: '85 ℃' }, { result_type: '逐次读数' }]) {
    assert.equal(compareAttributeDiscoveryProfiles(sourceProfile, profile({ ...fiveWayGas, ...patch })), undefined);
  }
  assert.equal(compareAttributeDiscoveryProfiles(sourceProfile, profile(fiveWayGas, ['test_medium'])), undefined);
});

test('a lone endpoint or a boundary-only overlap does not create a candidate', () => {
  const sourceProfile = profile(threeWayGas);

  assert.equal(compareAttributeDiscoveryProfiles(sourceProfile, profile(fiveWayGas, ['burst_min_mpa'])), undefined);
  assert.equal(compareAttributeDiscoveryProfiles(sourceProfile, profile({ ...fiveWayGas, burst_min_mpa: 1.7 })), undefined);
  assert.equal(compareAttributeDiscoveryProfiles(sourceProfile, profile({ ...fiveWayGas, burst_min_mpa: 1.6, burst_max_mpa: 2 })), undefined);
});
