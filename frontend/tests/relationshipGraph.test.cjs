const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInThisContext } = require('node:vm');
const ts = require('typescript');

const source = readFileSync(join(__dirname, '../src/pages/DataCenterWorkspace/relationshipGraph.ts'), 'utf8');
const code = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function runtime(readObjectRecord, listObjectRecords, readObjectRecords, searchObjectRecords, readObjectInstance) {
  const exports = { detailBatches: [] };
  const readEach = async (items, signal) => {
    const results = [];
    for (const { object_id: objectId, key } of items) {
      try {
        const { data: { data } } = await readObjectRecord(objectId, key, signal);
        results.push({ object_id: objectId, key, status: 200, data });
      } catch (error) {
        results.push({ object_id: objectId, key, status: error.response?.status ?? 500 });
      }
    }
    return wrap(results);
  };
  const modules = {
    axios: require('axios'),
    '../../services/objectRuntime': {
      MAX_RECORD_BATCH: 150,
      readObjectInstance,
      readObjectRecord,
      readObjectRecords: (items, signal) => {
        exports.detailBatches.push(items.length);
        return (readObjectRecords ?? readEach)(items, signal);
      },
      listObjectRecords,
      searchObjectRecords,
      objectTypeId: model => model.db_id ?? Number(model.id),
    },
  };
  runInThisContext('(function(exports, require) {' + code + '\n})')(exports, key => modules[key]);
  return exports;
}

function record(type, key, relations = []) {
  return { instance_id: type + ':' + key, key, values: { code: key }, relations };
}

function relation(id, direction, relatedType, typeName, records, extra = {}) {
  return {
    id, code: 'rel-' + id, name: '关系 ' + id, direction, related_object_id: relatedType, related_object_name: typeName,
    state: 'matched', total: records.length, records, ...extra,
  };
}

const wrap = data => ({ data: { data } });
const model = typeId => ({ id: String(typeId), name: `对象类型 ${typeId}` });

test('stable graph roots resolve the latest key and never retry a missing instance by key', async () => {
  let byKey = 0;
  const { loadRelationshipGraph, relationshipNodeId } = runtime(
    async () => { byKey++; return wrap(record(1, 'old')); }, undefined, undefined, undefined,
    async (type, id) => {
      assert.equal(type, 1);
      if (id === 'missing') throw new Error('missing');
      return wrap({ ...record(type, 'renamed'), instance_id: 'stable' });
    },
  );
  const root = { typeId: 1, typeName: '产品', instanceId: 'stable' };
  const graph = await loadRelationshipGraph(root, 1);
  assert.equal(graph.rootId, relationshipNodeId(1, 'renamed'));
  assert.equal(graph.nodes[0].instanceId, root.instanceId);
  await assert.rejects(loadRelationshipGraph({ ...root, instanceId: 'missing' }, 1), /missing/);
  await assert.rejects(loadRelationshipGraph({ ...root, instanceId: 'replaced' }, 1), /起点对象已变化/);
  assert.equal(byKey, 0);
});

test('an expanded key cannot silently switch to another instance between requests', async () => {
  const { loadRelationshipGraph } = runtime(async (type, key) => {
    if (type === 1) return wrap(record(1, key, [relation(1, 'outgoing', 2, '产品', [record(2, 'A')])]));
    return wrap({ ...record(type, key), instance_id: 'replacement', values: { code: 'different-record' } });
  });
  const graph = await loadRelationshipGraph({ typeId: 1, typeName: '交付', key: 'source' }, 2);
  assert.equal(graph.failedExpansions, 1);
  assert.equal(graph.nodes[1].instanceId, '2:A');
  assert.equal(graph.nodes[1].values.code, 'A');
});

test('a lifecycle path follows confirmed forward links through branches and cycles', () => {
  const { traceRelationshipPath } = runtime();
  const edges = [
    { source: 'opportunity', target: 'closed', kind: 'candidate' },
    { source: 'closed', target: 'opportunity' },
    { source: 'opportunity', target: 'design' },
    { source: 'design', target: 'opportunity' },
    { source: 'design', target: 'material' },
    { source: 'design', target: 'delivered' },
    { source: 'delivered', target: 'closed' },
  ];
  assert.deepEqual(traceRelationshipPath(edges, 'opportunity', 'closed'), ['opportunity', 'design', 'delivered', 'closed']);
  assert.deepEqual(traceRelationshipPath(edges, 'material', 'closed'), []);
});

function denyAccess() {
  throw Object.assign(new Error('Forbidden'), { isAxiosError: true, response: { status: 403 } });
}

test('a saved record key change follows the selected node and its incoming and outgoing edges', async () => {
  const { loadRelationshipGraph, relationshipNodeId, renameRelationshipNode } = runtime(async () => wrap(record(1, 'old', [
    relation(7, 'incoming', 2, '方案', [record(2, 'old')]),
    relation(8, 'outgoing', 3, '工艺', [record(3, 'process')]),
  ])));
  const graph = await loadRelationshipGraph({ typeId: 1, typeName: '材料', key: 'old' }, 1);
  const renamed = renameRelationshipNode(graph, graph.nodes[0], 'new', { code: 'new' });
  const id = relationshipNodeId(1, 'new');
  assert.equal(graph.rootId, relationshipNodeId(1, 'old'));
  assert.equal(renamed.rootId, id);
  assert.deepEqual(renamed.nodes.map(node => [node.key, node.values.code]), [['new', 'new'], ['old', 'old'], ['process', 'process']]);
  assert.deepEqual(renamed.edges.map(edge => JSON.parse(edge.id)), [
    ['7', relationshipNodeId(2, 'old'), id],
    ['8', id, relationshipNodeId(3, 'process')],
  ]);
});

test('two layers preserve typed direction while deduplicating the same relationship returned from both ends', async () => {
  const sharedKey = 'DEMO::01';
  const material = record(1, sharedKey);
  const plan = record(2, sharedKey);
  const process = record(3, 'process-A');
  const inaccessible = record(4, 'hidden');
  const calls = [];
  const { loadRelationshipGraph, relationshipNodeId } = runtime(async (type, key) => {
    calls.push([type, key]);
    return wrap(type === 1 ? {
      ...material,
      relations: [
        relation(7, 'incoming', 2, '适配方案', [plan], { evidence: {
          source_field: 'material_ref', source_value: sharedKey, target_field: 'material_key', target_value: sharedKey,
        } }),
        relation(8, 'incoming', 4, '受限类型', [inaccessible], { state: 'restricted' }),
      ],
    } : {
      ...plan,
      relations: [
        relation('7', 'outgoing', 1, '材料牌号', [material]),
        relation(9, 'outgoing', 3, '工艺规程', [process]),
        relation(10, 'outgoing', 3, '工艺规程', [process]),
      ],
    });
  });

  const root = { typeId: 1, typeName: '材料牌号', key: sharedKey };
  const first = await loadRelationshipGraph(root, 1);
  assert.equal(first.edges.length, 1);
  assert.deepEqual(calls, [[1, sharedKey]]);
  calls.length = 0;

  const graph = await loadRelationshipGraph(root, 2);
  const rootId = relationshipNodeId(1, sharedKey);
  const planId = relationshipNodeId(2, sharedKey);
  const processId = relationshipNodeId(3, 'process-A');
  assert.deepEqual(calls, [[1, sharedKey], [2, sharedKey]]);
  assert.deepEqual(graph.nodes.map(({ id, level }) => [id, level]), [[rootId, 0], [planId, 1], [processId, 2]]);
  assert.deepEqual(graph.edges.map(({ relationId, source, target }) => [relationId, source, target]), [
    [7, planId, rootId], [9, planId, processId], [10, planId, processId],
  ]);
  assert.deepEqual(graph.edges[0].evidence, {
    sourceField: 'material_ref', sourceValue: sharedKey, targetField: 'material_key', targetValue: sharedKey,
  });
  assert.equal(graph.edges[1].evidence, undefined);
  assert.equal(graph.unresolvedRelations, 1);
});

test('the expansion budget and stage errors report partial results without hiding the permitted previews', async () => {
  const firstLayer = Array.from({ length: 20 }, (_, index) => record(2, String(index)));
  const calls = [];
  const { loadRelationshipGraph, detailBatches } = runtime(async (type, key) => {
    calls.push([type, key]);
    if (type === 1) return wrap(record(1, key, [relation(7, 'incoming', 2, '适配方案', firstLayer, { total: 25 })]));
    if (key === '0') throw new Error('temporarily unavailable');
    return wrap(record(2, key));
  });

  const graph = await loadRelationshipGraph({ typeId: 1, typeName: '材料牌号', key: 'A' }, 2);
  assert.equal(calls.length, 13);
  assert.deepEqual(detailBatches, [12]);
  assert.equal(graph.nodes.length, 21);
  assert.equal(graph.edges.length, 20);
  assert.equal(graph.truncated, true);
  assert.equal(graph.failedExpansions, 1);

  const controller = new AbortController();
  controller.abort();
  await assert.rejects(loadRelationshipGraph({ typeId: 1, typeName: '材料牌号', key: 'A' }, 2, controller.signal), {
    name: 'AbortError',
  });
  assert.equal(calls.length, 13);
});

test('a type scope keeps lifecycle neighbors without reading or counting unrelated types', async () => {
  const opportunity = record(1, 'opportunity');
  const order = record(2, 'order');
  const closure = record(3, 'closure');
  const unrelated = record(4, 'unrelated');
  const records = new Map([[1, opportunity], [2, order], [3, closure], [4, unrelated]]);
  const links = new Map([
    [1, [relation(8, 'outgoing', 4, '其他对象', [unrelated], { total: 12 }),
      relation(9, 'outgoing', 2, '订单', [order])]],
    [2, [relation(10, 'outgoing', 3, '关闭', [closure]),
      relation(11, 'outgoing', 4, '其他对象', [], { state: 'unmatched' })]],
  ]);
  const detailCalls = [];
  const listCalls = [];
  const { loadRelationshipGraph, loadRelationshipOverview } = runtime(async type => {
    detailCalls.push(type);
    return wrap({ ...records.get(type), relations: links.get(type) ?? [] });
  }, async type => {
    listCalls.push(type);
    return wrap({ items: [records.get(type)], total: 1 });
  });
  const scope = new Set([1, 2, 3]);

  const twoLayers = await loadRelationshipGraph({ typeId: 1, typeName: '商机', key: 'opportunity' }, 2, undefined, scope);
  assert.deepEqual(twoLayers.nodes.map(node => node.key), ['opportunity', 'order', 'closure']);
  assert.deepEqual(detailCalls, [1, 2]);
  assert.deepEqual(twoLayers.edges.map(edge => edge.relationId), [9, 10]);
  assert.equal(twoLayers.truncated, false);
  assert.equal(twoLayers.unresolvedRelations, 0);

  detailCalls.length = 0;
  const overview = await loadRelationshipOverview([1, 2, 3, 4].map(model), undefined, scope);
  assert.deepEqual(overview.nodes.map(node => node.key), ['opportunity', 'order', 'closure']);
  assert.deepEqual(listCalls, [1, 2, 3]);
  assert.deepEqual(detailCalls, [1, 2, 3]);
  assert.deepEqual(overview.edges.map(edge => edge.relationId), [9, 10]);
  assert.equal(overview.truncated, false);
  assert.equal(overview.unresolvedRelations, 0);
});

test('overview includes disconnected and isolated records and deduplicates typed links from both ends', async () => {
  const material = record(1, 'shared');
  const firstPlan = record(2, 'shared');
  const secondPlan = record(2, 'other-plan');
  const order = record(3, 'order');
  const isolated = record(3, 'isolated');
  const delivery = record(4, 'delivery');
  const records = new Map([[1, [material]], [2, [firstPlan, secondPlan]], [3, [order, isolated]], [4, [delivery]]]);
  const relations = new Map([
    [material, [relation(7, 'incoming', 2, '方案', [firstPlan], { total: 2 }),
      relation(8, 'incoming', 5, '受限类型', [record(5, 'hidden')], { state: 'restricted' })]],
    [firstPlan, [relation('7', 'outgoing', 1, '材料', [material])]],
    [secondPlan, [relation('7', 'outgoing', 1, '材料', [material])]],
    [delivery, [relation(9, 'outgoing', 3, '订单', [order])]],
  ]);
  const bindingForm = { id: 4, name: '送货记录', code: 'delivery' };
  const { loadRelationshipOverview, relationshipNodeId } = runtime(async (type, key) => {
    const item = records.get(type).find(entry => entry.key === key);
    return wrap({ ...item, relations: relations.get(item) ?? [], binding_form: type === 4 ? bindingForm : undefined });
  }, async type => {
    if (type === 5) denyAccess();
    const items = records.get(type);
    return wrap({ items, total: items.length });
  });

  const graph = await loadRelationshipOverview([4, 2, 5, 3, 1].map(model));
  assert.equal(graph.rootId, undefined);
  assert.deepEqual(graph.nodes.map(({ id }) => id), [
    relationshipNodeId(1, material.key), relationshipNodeId(2, firstPlan.key), relationshipNodeId(3, order.key),
    relationshipNodeId(4, delivery.key), relationshipNodeId(2, secondPlan.key), relationshipNodeId(3, isolated.key),
  ]);
  assert.deepEqual(graph.edges.map(({ source, target }) => [source, target]), [
    [relationshipNodeId(2, firstPlan.key), relationshipNodeId(1, material.key)],
    [relationshipNodeId(4, delivery.key), relationshipNodeId(3, order.key)],
    [relationshipNodeId(2, secondPlan.key), relationshipNodeId(1, material.key)],
  ]);
  assert.deepEqual(graph.nodes.find(node => node.typeId === 4).bindingForm, bindingForm);
  assert.equal(graph.truncated, false);
  assert.equal(graph.failedExpansions, 0);
  assert.equal(graph.unresolvedRelations, 0);
});

test('overview shares the node limit, bounds request concurrency, and reports incomplete results', async () => {
  const records = new Map([
    [1, Array.from({ length: 151 }, (_, index) => record(1, String(index)))],
    [2, Array.from({ length: 150 }, (_, index) => record(2, String(index)))],
    [3, [record(3, 'isolated')]],
  ]);
  const listCalls = [];
  let pending = 0;
  let peak = 0;
  const tracked = (handler) => async (...args) => {
    peak = Math.max(peak, ++pending);
    try {
      await new Promise(resolve => setImmediate(resolve));
      return handler(...args);
    } finally {
      pending--;
    }
  };
  const bindingForm = { id: 2, name: '方案记录', code: 'plan' };
  const { loadRelationshipOverview, detailBatches } = runtime(tracked((type, key) => {
    if (type === 2 && key === '0') throw new Error('detail unavailable');
    const item = records.get(type).find(entry => entry.key === key);
    const links = type === 1 && key === '0'
      ? Array.from({ length: 321 }, (_, index) => relation(index, 'outgoing', 2, '方案', [records.get(2)[1]]))
      : [];
    return wrap({ ...item, relations: links });
  }), tracked((type, { page, page_size: pageSize }) => {
    listCalls.push([type, page, pageSize]);
    if (type === 4) denyAccess();
    if (type === 5) throw new Error('listing unavailable');
    const items = records.get(type);
    return wrap({ items: items.slice(0, pageSize), total: items.length, binding_form: bindingForm });
  }));

  const graph = await loadRelationshipOverview([1, 2, 3, 4, 5].map(model));
  assert.equal(peak, 4);
  assert.deepEqual(detailBatches, [150]);
  assert.deepEqual(listCalls, [1, 2, 3, 4, 5].map(type => [type, 1, 100]));
  assert.deepEqual([1, 2, 3].map(type => graph.nodes.filter(node => node.typeId === type).length), [75, 74, 1]);
  assert.equal(graph.nodes.length, 150);
  assert.equal(graph.edges.length, 320);
  assert.deepEqual(graph.nodes.find(node => node.typeId === 2 && node.key === '0').bindingForm, bindingForm);
  assert.equal(graph.truncated, true);
  assert.equal(graph.failedExpansions, 2);
});

test('overview loads all 126 records and their links across the server page-size limit', async () => {
  const items = Array.from({ length: 126 }, (_, index) => record(1, String(index)));
  const listCalls = [];
  const { loadRelationshipOverview } = runtime(async (type, key) => {
    const index = Number(key);
    const follow = items[(index + 1) % items.length];
    const next = items[(index + 2) % items.length];
    return wrap({ ...items[index], relations: [
      relation(1, 'outgoing', type, '方案', [follow]),
      relation(2, 'outgoing', type, '方案', [next]),
    ] });
  }, async (type, { page, page_size: pageSize }) => {
    listCalls.push([type, page, pageSize]);
    return wrap({ items: items.slice((page - 1) * pageSize, page * pageSize), total: items.length });
  });

  const graph = await loadRelationshipOverview([model(1)]);
  assert.deepEqual(listCalls, [[1, 1, 100], [1, 2, 100]]);
  assert.deepEqual(graph.nodes.map(node => node.key), items.map(item => item.key));
  assert.equal(graph.edges.length, 252);
  assert.equal(graph.truncated, false);
  assert.equal(graph.failedExpansions, 0);
});

test('a failed second overview page still shows the permitted records on the first page', async () => {
  const items = Array.from({ length: 100 }, (_, index) => record(1, String(index)));
  const { loadRelationshipOverview } = runtime(async (_type, key) => wrap({ ...items[Number(key)], relations: [] }),
    async (_type, { page }) => {
      if (page === 2) throw new Error('page unavailable');
      return wrap({ items, total: 126 });
    });

  const graph = await loadRelationshipOverview([model(1)]);
  assert.equal(graph.nodes.length, 100);
  assert.equal(graph.truncated, true);
  assert.equal(graph.failedExpansions, 1);
});

test('overview drops records denied in the batch read and counts a failed batch as incomplete', async () => {
  const items = [record(1, 'visible'), record(1, 'denied')];
  const list = async () => wrap({ items, total: items.length });
  const { loadRelationshipOverview, relationshipNodeId } = runtime(async (_type, key) => {
    if (key === 'denied') denyAccess();
    return wrap({ ...items[0], relations: [] });
  }, list);

  const graph = await loadRelationshipOverview([model(1)]);
  assert.deepEqual(graph.nodes.map(({ id }) => id), [relationshipNodeId(1, 'visible')]);
  assert.equal(graph.failedExpansions, 0);
  assert.equal(graph.truncated, false);

  const failing = runtime(async () => assert.fail('single reads are not used'), list, async () => {
    throw Object.assign(new Error('Forbidden'), { isAxiosError: true, response: { status: 403 } });
  });
  const failed = await failing.loadRelationshipOverview([model(1)]);
  assert.equal(failed.nodes.length, 2);
  assert.equal(failed.failedExpansions, 2);
  assert.equal(failed.truncated, true);
});

test('aborting an overview stops later requests', async () => {
  const controller = new AbortController();
  const calls = [];
  const { loadRelationshipOverview } = runtime(async () => assert.fail('should not read details'), async (type, _params, signal) => {
    assert.equal(signal, controller.signal);
    calls.push(type);
    controller.abort();
    signal.throwIfAborted();
  });
  await assert.rejects(loadRelationshipOverview([1, 2, 3, 4, 5].map(model), controller.signal), { name: 'AbortError' });
  assert.deepEqual(calls, [1, 2, 3, 4]);
});

test('type query expands multiple roots across selected relations and preserves actual edge evidence', async () => {
  const roots = [record(1, '批次一'), record(1, '批次二')];
  const equipment = record(2, '设备一');
  const material = record(3, '材料一');
  const explicitMaterial = { ...record(3, '材料二'), origin: 'manual', link_id: 91 };
  const evidence = { source_field: 'material_ref', source_value: '材料一', target_field: 'key', target_value: '材料一' };
  const details = new Map([
    [roots[0].key, { ...roots[0], relations: [
      relation(6, 'outgoing', 1, '批次', [roots[1]]),
      relation(7, 'outgoing', 2, '设备', [equipment]),
      relation(8, 'outgoing', 3, '材料', [material, explicitMaterial], { evidence }),
      relation(9, 'outgoing', 4, '产线', [record(4, '产线一')]),
    ] }],
    [roots[1].key, { ...roots[1], relations: [
      relation('6', 'incoming', 1, '批次', [roots[0]]),
      relation('7', 'outgoing', 2, '设备', [equipment]),
    ] }],
    [equipment.key, { ...equipment, relations: [
      relation('7', 'incoming', 1, '批次', roots),
      relation(10, 'outgoing', 3, '材料', [record(3, '材料三')]),
    ] }],
    [material.key, material], [explicitMaterial.key, explicitMaterial],
  ]);
  const filters = [{ field: 'status', operator: 'eq', value: '已完成' }, { field: 'quantity', operator: 'gte', value: '100' }];
  const controller = new AbortController();
  const { loadTypeRelationshipQuery, detailBatches } = runtime(async (_type, key) => wrap(details.get(key)), undefined,
    undefined, async (type, params, signal) => {
      assert.equal(type, 1);
      assert.deepEqual(params, { filters, page: 1, page_size: 30 });
      assert.equal(signal, controller.signal);
      return wrap({ items: roots, total: 2 });
    });
  const graph = await loadTypeRelationshipQuery({ typeId: 1, typeName: '批次', filters, relationIds: [6, 7, 8, 10], depth: 2 }, controller.signal);
  assert.deepEqual(detailBatches, [2, 3]);
  assert.equal(graph.rootTotal, 2);
  assert.deepEqual(graph.nodes.map(({ key, level }) => [key, level]), [
    ['批次一', 0], ['批次二', 0], ['设备一', 1], ['材料一', 1], ['材料二', 1], ['材料三', 2],
  ]);
  assert.deepEqual(graph.edges.map(edge => Number(edge.relationId)), [6, 7, 8, 8, 7, 10]);
  assert.equal(graph.edges[2].evidence.sourceValue, '材料一');
  assert.equal(graph.edges[3].origin, 'manual');
  assert.equal(graph.edges[3].linkId, 91);
  assert.equal(graph.edges[3].evidence, undefined);
  assert.equal(graph.truncated, false);
});

test('type query removes records denied in the detail read together with their preview edges', async () => {
  const root = record(1, '根一');
  const deniedRoot = record(1, '根二');
  const restricted = record(2, '隐藏设备');
  const allowed = record(2, '可见设备');
  const { loadTypeRelationshipQuery, detailBatches, relationshipNodeId } = runtime(async (_type, key) => {
    if (key === deniedRoot.key || key === restricted.key) denyAccess();
    if (key === root.key) return wrap(record(1, key, [
      relation(5, 'outgoing', 1, '批次', [deniedRoot]),
      relation(6, 'outgoing', 2, '设备', [restricted, allowed]),
    ]));
    return wrap(record(2, key, [relation(7, 'outgoing', 2, '设备', [restricted])]));
  }, undefined, undefined, async () => wrap({ items: [root, deniedRoot], total: 40 }));

  const graph = await loadTypeRelationshipQuery({ typeId: 1, typeName: '批次', filters: [], relationIds: [], depth: 2 });
  assert.equal(graph.rootTotal, 40);
  assert.deepEqual(detailBatches, [2, 2]);
  assert.deepEqual(graph.nodes.map(node => node.key), [root.key, allowed.key]);
  assert.deepEqual(graph.edges.map(({ relationId, target }) => [relationId, target]), [[6, relationshipNodeId(2, allowed.key)]]);
  assert.equal(graph.truncated, true);
});
