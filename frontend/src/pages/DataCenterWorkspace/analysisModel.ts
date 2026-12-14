import { objectTypeId, type ObjectRecord, type RuntimeObjectType, type RuntimeRelationType } from '../../services/objectRuntime';
import type { ActionOffer, AnalysisRequest, ObjectAddress, ObjectReference, RelationStep } from '../../services/ontologyOperations';

const traceRoles = new Set(['material_lot', 'material_issue', 'production_batch', 'inspection', 'delivery', 'product_instance']);
const matchRoles = new Set(['process_fit', 'product_spec', 'material_grade', 'process_version']);

export function analysisKind(model: RuntimeObjectType): AnalysisRequest['kind'] {
  const role = model.business_role ?? '';
  return traceRoles.has(role) ? 'trace' : matchRoles.has(role) ? 'match' : 'set';
}

export const analysisNames = { trace: '影响追溯', match: '材料适配', set: '关联查询' };
export const actionNames = { quality_review: '质量复核', material_substitution: '材料替代评审' };
export const stateNames = { active: '在役', retired: '已退役', not_started: '未投运', unknown: '待核对' };
export const originNames = { manual: '人工关联', reviewed: '审核确认', rule: '属性匹配' };

export type ActionDraft = { mode: 'submit' | number; note: string; token?: string; error?: string };

export function draftKey(request: AnalysisRequest, offer: ActionOffer) {
  return JSON.stringify([request, offer.kind, offer.target.instance_id]);
}

export function draftIsCurrent(draft: ActionDraft, offer: ActionOffer) {
  return draft.mode === 'submit'
    ? Boolean(offer.token && draft.token === offer.token)
    : offer.history.some(event => event.id === draft.mode && event.can_complete);
}

export function address(model: RuntimeObjectType, instanceId: string): ObjectAddress {
  return { object_id: objectTypeId(model), instance_id: instanceId };
}

export function recordChoices(items: ObjectRecord[], excludedId: string) {
  return items.filter(record => record.instance_id && record.instance_id !== excludedId).map(record => {
    const name = !record.masked_fields?.includes('name') && record.values.name;
    return { value: record.instance_id,
      label: record.key + (typeof name === 'string' && name !== record.key ? ' · ' + name : '') };
  });
}

export function recordLink(node: ObjectReference) {
  const params = new URLSearchParams({ view: 'browse', objectType: String(node.object_id), objectInstance: node.instance_id });
  return '/data-center/objects?' + params;
}

export function setGraphRoot(params: URLSearchParams, typeId: number, key?: string, instanceId?: string) {
  params.set('objectType', String(typeId));
  params.delete('objectKey');
  params.delete('objectInstance');
  if (instanceId) params.set('objectInstance', instanceId);
  else if (key) params.set('objectKey', key);
}

export function graphRecordPath(node: { typeId: number; key: string; instanceId?: string }) {
  const params = new URLSearchParams({ view: 'graph', objectView: 'records' });
  setGraphRoot(params, node.typeId, node.key, node.instanceId);
  return '?' + params;
}

export function relationOptions(current: string, models: RuntimeObjectType[], relations: RuntimeRelationType[]) {
  const names = new Map(models.filter(model => model.status === 'published' &&
    (model.record_bound ?? Boolean(model.record_binding))).map(model => [model.code, model.name]));
  return relations.filter(rel => rel.status === 'published').flatMap(rel =>
    (['outgoing', 'incoming'] as const).flatMap(direction => {
      const [own, next] = direction === 'outgoing' ? [rel.source, rel.target] : [rel.target, rel.source];
      if (own !== current || !names.has(next)) return [];
      const id = objectTypeId(rel);
      const prefix = direction === 'incoming' ? '反向 · ' : '';
      return [{ value: id + '/' + direction, label: prefix + (rel.name || rel.label) + ' · ' + names.get(next),
        step: { relation_id: id, direction }, next }];
    }));
}

export function resolveSteps(start: string, steps: RelationStep[], models: RuntimeObjectType[], relations: RuntimeRelationType[]) {
  let code = start;
  const path = [];
  for (const step of steps) {
    const option = relationOptions(code, models, relations).find(item =>
      item.step.relation_id === step.relation_id && item.step.direction === step.direction);
    if (!option) return { path, code, valid: false };
    path.push(option);
    code = option.next;
  }
  return { path, code, valid: true };
}
