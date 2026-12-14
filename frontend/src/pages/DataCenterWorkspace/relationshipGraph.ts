import { isAxiosError } from 'axios';
import {
  listObjectRecords, MAX_RECORD_BATCH, objectTypeId, readObjectInstance, readObjectRecord, readObjectRecords, type ObjectBindingForm,
  type ObjectRecord, type ObjectRecordDetail, type ObjectRecordPage, type ObjectRelationRecords,
  searchObjectRecords, type RelationshipFilter, type RuntimeObjectType,
} from '../../services/objectRuntime';

export const MAX_LOCAL_NODES = 60;
const MAX_LOCAL_EDGES = 120;
const MAX_OVERVIEW_NODES = 150;
const MAX_OVERVIEW_EDGES = 320;
const OVERVIEW_PAGE_SIZE = 100;
const MAX_EXPANSIONS = 12;
const REQUEST_BATCH_SIZE = 4;
const TYPE_QUERY_ROOT_LIMIT = 30;
const TYPE_QUERY_EXPANSION_LIMIT = 60;

export interface RelationshipRoot {
  typeId: number;
  typeName: string;
  key: string;
}

export interface RelationshipNode extends RelationshipRoot {
  instanceId?: string;
  id: string;
  values: ObjectRecord['values'];
  maskedFields?: readonly string[];
  updatedAt?: string | null;
  level: 0 | 1 | 2;
  bindingForm?: ObjectBindingForm;
  sources?: ObjectRecordDetail['sources'];
  recordMetadata?: ObjectRecord['record_metadata'];
}

export interface RelationshipEdge {
  id: string;
  source: string;
  target: string;
  label: string;
  relationId: number | string;
  code: string;
  kind?: 'candidate';
  origin?: 'manual' | 'reviewed' | 'property_match';
  validFrom?: string;
  validUntil?: string;
  evidenceNote?: string;
  reviewNote?: string;
  linkId?: number;
  symmetric?: boolean;
  strength?: number;
  evidence?: {
    sourceField: string;
    sourceValue: string;
    targetField: string;
    targetValue: string;
  };
}

export interface RelationshipGraph {
  rootId?: string;
  nodes: RelationshipNode[];
  edges: RelationshipEdge[];
  truncated: boolean;
  failedExpansions: number;
  unresolvedRelations: number;
}

export interface TypeRelationshipQueryInput {
  typeId: number;
  typeName: string;
  filters: RelationshipFilter[];
  relationIds: number[];
  depth: 1 | 2;
}

export interface TypeRelationshipQueryResult extends RelationshipGraph {
  rootTotal: number;
}

export const relationshipNodeId = (typeId: number, key: string) => JSON.stringify([typeId, key]);
export const relationshipEdgeId = (relationId: number | string, source: string, target: string) => JSON.stringify([String(relationId), source, target]);

export function traceRelationshipPath(edges: readonly RelationshipEdge[], start: string, end: string): string[] {
  const outgoing = new Map<string, string[]>();
  for (const edge of edges) {
    if (edge.kind === 'candidate' || edge.symmetric) continue;
    const targets = outgoing.get(edge.source) ?? [];
    targets.push(edge.target);
    outgoing.set(edge.source, targets);
  }

  const previous = new Map<string, string | undefined>([[start, undefined]]);
  const queue = [start];
  for (let index = 0; index < queue.length; index++) {
    const node = queue[index];
    if (node === end) {
      const path = [];
      for (let current: string | undefined = end; current !== undefined; current = previous.get(current)) path.push(current);
      return path.reverse();
    }
    for (const target of outgoing.get(node) ?? []) {
      if (previous.has(target)) continue;
      previous.set(target, node);
      queue.push(target);
    }
  }
  return [];
}

export function renameRelationshipNode(graph: RelationshipGraph, record: RelationshipNode, key: string, values: Record<string, unknown>): RelationshipGraph {
  const id = relationshipNodeId(record.typeId, key);
  return {
    ...graph,
    rootId: graph.rootId === record.id ? id : graph.rootId,
    nodes: graph.nodes.map(node => node.id === record.id ? { ...node, id, key, values: { ...node.values, ...values } } : node),
    edges: graph.edges.map(edge => {
      const source = edge.source === record.id ? id : edge.source;
      const target = edge.target === record.id ? id : edge.target;
      return source === edge.source && target === edge.target ? edge : { ...edge, id: relationshipEdgeId(edge.relationId, source, target), source, target };
    }),
  };
}

function makeNode(
  typeId: number, typeName: string, record: ObjectRecord, level: RelationshipNode['level'],
): RelationshipNode {
  return {
    id: relationshipNodeId(typeId, record.key),
    ...(record.instance_id && { instanceId: record.instance_id }),
    typeId,
    typeName,
    key: record.key,
    values: record.values,
    ...(record.masked_fields?.length && { maskedFields: record.masked_fields }),
    ...(record.record_metadata && { recordMetadata: record.record_metadata }),
    ...(record.binding_form && { bindingForm: record.binding_form }),
    updatedAt: record.updated_at,
    level,
  };
}

function addRecordDetail(node: RelationshipNode, detail: ObjectRecordDetail) {
  node.instanceId = detail.instance_id ?? node.instanceId;
  node.values = detail.values;
  node.maskedFields = detail.masked_fields;
  node.updatedAt = detail.updated_at;
  node.bindingForm = detail.binding_form ?? node.bindingForm;
  node.sources = detail.sources;
  if (detail.record_metadata) node.recordMetadata = detail.record_metadata;
}

function makeEdge(
  nodeId: string, relatedId: string, relation: ObjectRelationRecords, record: ObjectRelationRecords['records'][number],
): RelationshipEdge {
  const [source, target] = relation.direction === 'outgoing' ? [nodeId, relatedId] : [relatedId, nodeId];
  const id = relationshipEdgeId(relation.id, source, target);
  const evidence = record.evidence ?? (record.link_id ? undefined : relation.evidence);
  return {
    id, source, target, label: relation.name, relationId: relation.id, code: relation.code,
    ...(record.origin && { origin: record.origin }),
    ...(record.valid_from && { validFrom: record.valid_from }),
    ...(record.valid_until && { validUntil: record.valid_until }),
    ...(record.evidence_note && { evidenceNote: record.evidence_note }),
    ...(record.review_note && { reviewNote: record.review_note }),
    ...(record.link_id !== undefined && { linkId: record.link_id }),
    ...(evidence && { evidence: {
      sourceField: evidence.source_field, sourceValue: evidence.source_value,
      targetField: evidence.target_field, targetValue: evidence.target_value,
    } }),
  };
}

type DetailOutcome = { detail: ObjectRecordDetail } | { forbidden: boolean };

async function readDetails(nodes: readonly RelationshipNode[], signal?: AbortSignal): Promise<DetailOutcome[]> {
  const outcomes: DetailOutcome[] = [];
  for (let index = 0; index < nodes.length; index += MAX_RECORD_BATCH) {
    signal?.throwIfAborted();
    const batch = nodes.slice(index, index + MAX_RECORD_BATCH);
    try {
      const { data: { data: results } } = await readObjectRecords(
        batch.map(node => ({ object_id: node.typeId, key: node.key })), signal);
      outcomes.push(...batch.map((node, position): DetailOutcome => {
        const result = results[position];
        if (result?.data && node.instanceId && result.data.instance_id !== node.instanceId) {
          return { forbidden: false };
        }
        return result?.status === 200 && result.data ? { detail: result.data } : { forbidden: result?.status === 403 };
      }));
    } catch {
      signal?.throwIfAborted();
      outcomes.push(...batch.map(() => ({ forbidden: false })));
    }
  }
  signal?.throwIfAborted();
  return outcomes;
}

function relationshipTraversal(
  nodeLimit: number, edgeLimit: number, relationIds: readonly number[] = [], allowedTypeIds?: ReadonlySet<number>,
) {
  const allowedRelations = new Set(relationIds.map(String));
  const nodes = new Map<string, RelationshipNode>();
  const edges = new Map<string, RelationshipEdge>();
  const blocked = new Set<string>();
  const status = { truncated: false, unresolvedRelations: 0 };

  function collect(node: RelationshipNode, detail: ObjectRecordDetail, level: 1 | 2) {
    for (const relation of detail.relations) {
      if (allowedRelations.size && !allowedRelations.has(String(relation.id))) continue;
      if (allowedTypeIds && !allowedTypeIds.has(relation.related_object_id)) continue;
      if (relation.state !== 'matched') {
        status.unresolvedRelations++;
        continue;
      }
      if (relation.total > relation.records.length) status.truncated = true;
      for (const record of relation.records) {
        const typeId = relation.related_object_id;
        const relatedId = relationshipNodeId(typeId, record.key);
        if (blocked.has(relatedId)) continue;
        const edge = makeEdge(node.id, relatedId, relation, record);
        if (edges.has(edge.id)) continue;
        if (edges.size >= edgeLimit || (!nodes.has(relatedId) && nodes.size >= nodeLimit)) {
          status.truncated = true;
          continue;
        }
        if (!nodes.has(relatedId)) {
          nodes.set(relatedId, makeNode(typeId, relation.related_object_name, record, level));
        }
        edges.set(edge.id, edge);
      }
    }
  }

  return { nodes, edges, blocked, status, collect };
}

export async function loadRelationshipGraph(
  root: RelationshipRoot | { typeId: number; typeName: string; instanceId: string },
  depth: 1 | 2, signal?: AbortSignal, allowedTypeIds?: ReadonlySet<number>,
): Promise<RelationshipGraph> {
  signal?.throwIfAborted();
  const { data: { data: rootRecord } } = await ('instanceId' in root
    ? readObjectInstance(root.typeId, root.instanceId, signal) : readObjectRecord(root.typeId, root.key, signal));
  if ('instanceId' in root && rootRecord.instance_id !== root.instanceId) throw new Error('起点对象已变化，请重新选择。');
  signal?.throwIfAborted();
  const rootNode = makeNode(root.typeId, root.typeName, rootRecord, 0);
  addRecordDetail(rootNode, rootRecord);

  const { nodes, edges, status, collect } = relationshipTraversal(MAX_LOCAL_NODES, MAX_LOCAL_EDGES, [], allowedTypeIds);
  nodes.set(rootNode.id, rootNode);
  let failedExpansions = 0;
  collect(rootNode, rootRecord, 1);
  if (depth === 2) {
    const neighbors = [...nodes.values()].filter(node => node.level === 1);
    const expand = neighbors.slice(0, MAX_EXPANSIONS);
    if (neighbors.length > expand.length) status.truncated = true;

    for (const [position, outcome] of (await readDetails(expand, signal)).entries()) {
      if (!('detail' in outcome)) {
        failedExpansions++;
        continue;
      }
      const node = expand[position];
      addRecordDetail(node, outcome.detail);
      collect(node, outcome.detail, 2);
    }
  }

  return { rootId: rootNode.id, nodes: [...nodes.values()], edges: [...edges.values()], ...status, failedExpansions };
}

export async function loadTypeRelationshipQuery(
  { typeId, typeName, filters, relationIds, depth }: TypeRelationshipQueryInput, signal?: AbortSignal,
): Promise<TypeRelationshipQueryResult> {
  signal?.throwIfAborted();
  const { data: { data: result } } = await searchObjectRecords(typeId, {
    filters, page: 1, page_size: TYPE_QUERY_ROOT_LIMIT,
  }, signal);
  signal?.throwIfAborted();
  const { nodes, edges, blocked, status, collect } = relationshipTraversal(MAX_OVERVIEW_NODES, MAX_OVERVIEW_EDGES, relationIds);
  for (const record of result.items.slice(0, TYPE_QUERY_ROOT_LIMIT)) {
    const root = makeNode(typeId, typeName, record, 0);
    root.bindingForm ??= result.binding_form;
    nodes.set(root.id, root);
  }
  const roots = [...nodes.values()];
  status.truncated = roots.length < result.total;
  let failedExpansions = 0;

  async function expand(records: RelationshipNode[], level: 1 | 2) {
    const outcomes = await readDetails(records, signal);
    for (const [index, outcome] of outcomes.entries()) {
      if (!('detail' in outcome)) {
        status.truncated = true;
        if (outcome.forbidden) {
          const { id } = records[index];
          blocked.add(id);
          nodes.delete(id);
        } else {
          failedExpansions++;
        }
      }
    }
    for (const [index, outcome] of outcomes.entries()) {
      if (!('detail' in outcome)) continue;
      const node = records[index];
      addRecordDetail(node, outcome.detail);
      collect(node, outcome.detail, level);
    }
  }

  await expand(roots, 1);
  if (depth === 2) {
    // Starting records have already been expanded, including any linked to another starting record.
    const neighbors = [...nodes.values()].filter(node => node.level === 1);
    if (neighbors.length > TYPE_QUERY_EXPANSION_LIMIT) status.truncated = true;
    await expand(neighbors.slice(0, TYPE_QUERY_EXPANSION_LIMIT), 2);
  }
  return {
    rootTotal: result.total,
    nodes: [...nodes.values()],
    edges: [...edges.values()].filter(edge => !blocked.has(edge.source) && !blocked.has(edge.target)),
    ...status,
    failedExpansions,
  };
}

function isForbidden(error: unknown) {
  return isAxiosError(error) && error.response?.status === 403;
}

export async function loadRelationshipOverview(
  models: readonly RuntimeObjectType[], signal?: AbortSignal, allowedTypeIds?: ReadonlySet<number>,
): Promise<RelationshipGraph> {
  signal?.throwIfAborted();
  const types = models.map(model => ({ typeId: objectTypeId(model), typeName: model.name }))
    .filter(({ typeId }) => Number.isSafeInteger(typeId) && typeId > 0)
    .filter(({ typeId }) => !allowedTypeIds || allowedTypeIds.has(typeId))
    .sort((first, second) => first.typeId - second.typeId);
  const pages: { typeId: number; typeName: string; page: ObjectRecordPage }[] = [];
  let truncated = false;
  let failedExpansions = 0;
  let unresolvedRelations = 0;

  for (let index = 0; index < types.length; index += REQUEST_BATCH_SIZE) {
    const batch = types.slice(index, index + REQUEST_BATCH_SIZE);
    const outcomes = await Promise.allSettled(batch.map(({ typeId }) =>
      listObjectRecords(typeId, { page: 1, page_size: OVERVIEW_PAGE_SIZE }, signal)));
    signal?.throwIfAborted();
    for (const [position, outcome] of outcomes.entries()) {
      if (outcome.status === 'fulfilled') {
        pages.push({ ...batch[position], page: outcome.value.data.data });
      } else if (!isForbidden(outcome.reason)) {
        failedExpansions++;
      }
    }
  }

  // Two pages cover the overview limit. Only read the second when the first pages cannot fill it.
  if (pages.reduce((total, { page }) => total + page.items.length, 0) < MAX_OVERVIEW_NODES) {
    const remaining = pages.filter(({ page }) => page.total > page.items.length);
    for (let index = 0; index < remaining.length; index += REQUEST_BATCH_SIZE) {
      const batch = remaining.slice(index, index + REQUEST_BATCH_SIZE);
      const outcomes = await Promise.allSettled(batch.map(({ typeId }) =>
        listObjectRecords(typeId, { page: 2, page_size: OVERVIEW_PAGE_SIZE }, signal)));
      signal?.throwIfAborted();
      for (const [position, outcome] of outcomes.entries()) {
        const entry = batch[position];
        if (outcome.status === 'fulfilled') {
          const next = outcome.value.data.data;
          const items = new Map([...entry.page.items, ...next.items].map(record => [record.key, record]));
          entry.page = {
            ...entry.page,
            total: Math.max(entry.page.total, next.total),
            items: [...items.values()].slice(0, MAX_OVERVIEW_NODES),
          };
        } else if (isForbidden(outcome.reason)) {
          pages.splice(pages.indexOf(entry), 1);
        } else {
          failedExpansions++;
        }
      }
    }
  }
  if (pages.some(({ page }) => page.total > page.items.length)
      || pages.reduce((total, { page }) => total + page.total, 0) > MAX_OVERVIEW_NODES) truncated = true;

  const nodes = new Map<string, RelationshipNode>();
  // Take one record per type per pass so a large table cannot consume the graph by itself.
  for (let index = 0; index < MAX_OVERVIEW_NODES && nodes.size < MAX_OVERVIEW_NODES; index++) {
    for (const { typeId, typeName, page } of pages) {
      const record = page.items[index];
      if (!record) continue;
      const id = relationshipNodeId(typeId, record.key);
      if (nodes.has(id)) continue;
      const node = makeNode(typeId, typeName, record, 0);
      node.bindingForm = record.binding_form ?? page.binding_form;
      nodes.set(id, node);
      if (nodes.size === MAX_OVERVIEW_NODES) break;
    }
  }
  const details = new Map<string, ObjectRecordDetail>();
  const selected = [...nodes.values()];
  for (const [position, outcome] of (await readDetails(selected, signal)).entries()) {
    const node = selected[position];
    if ('detail' in outcome) {
      addRecordDetail(node, outcome.detail);
      details.set(node.id, outcome.detail);
    } else if (outcome.forbidden) {
      nodes.delete(node.id);
    } else {
      failedExpansions++;
    }
  }

  const edges = new Map<string, RelationshipEdge>();
  const partialPreviews: { nodeId: string; relation: ObjectRelationRecords }[] = [];
  for (const [nodeId, detail] of details) {
    for (const relation of detail.relations) {
      if (allowedTypeIds && !allowedTypeIds.has(relation.related_object_id)) continue;
      if (relation.state === 'restricted') continue;
      if (relation.state !== 'matched') {
        unresolvedRelations++;
        continue;
      }
      if (relation.total > relation.records.length) partialPreviews.push({ nodeId, relation });
      for (const record of relation.records) {
        const relatedId = relationshipNodeId(relation.related_object_id, record.key);
        const edge = makeEdge(nodeId, relatedId, relation, record);
        if (edges.has(edge.id)) continue;
        if (!nodes.has(relatedId) || edges.size === MAX_OVERVIEW_EDGES) {
          truncated = true;
          continue;
        }
        edges.set(edge.id, edge);
      }
    }
  }

  const visibleEdges = [...edges.values()];
  // Reading both ends can recover matches omitted from an individual relation preview.
  if (!truncated) truncated = partialPreviews.some(({ nodeId, relation }) => {
    const end = relation.direction === 'outgoing' ? 'source' : 'target';
    const visibleCount = visibleEdges.filter(edge => edge[end] === nodeId && String(edge.relationId) === String(relation.id)).length;
    return visibleCount < relation.total;
  });

  return { nodes: [...nodes.values()], edges: visibleEdges, truncated: truncated || failedExpansions > 0,
    failedExpansions, unresolvedRelations };
}
