import { componentQuery, widgetSourceId, type FilterContribution, type PageDefinition, type PageWidget } from './model';
import { APPROVAL_STATUS_FIELD, APPROVAL_STATUS_LABEL, RECORD_METADATA_FIELDS } from './businessComponents';
import type { PlatformForm } from '@/services/api';

type QueryMap = Record<string, FilterContribution>;
type Labels = Record<string, string>;
type Condition = FilterContribution['filters'][number];

export function fieldLabels(source?: PlatformForm) {
  return Object.fromEntries([
    ...RECORD_METADATA_FIELDS.map(field => [field.fieldName, field.label]),
    [APPROVAL_STATUS_FIELD, APPROVAL_STATUS_LABEL],
    ...(source?.fields ?? []).filter(field => !field.archived).map(field => [field.field_name, field.label]),
  ]);
}

function describeCondition({field, op, value, endExclusive}: Condition, labels: Labels) {
  const name = labels[field] || field;
  if (op === 'between' && Array.isArray(value)) {
    const [start, end] = value;
    const date = (raw: unknown, exclusive = false) => {
      if (raw == null || raw === '') return '';
      if (!endExclusive) return String(raw);
      const point = new Date(String(raw));
      if (Number.isNaN(point.getTime())) return String(raw);
      if (exclusive) point.setDate(point.getDate() - 1);
      return point.toLocaleDateString('zh-CN');
    };
    const from = date(start);
    const to = date(end, true);
    return name + ' ' + (!from ? '截至 ' + to : !to ? '自 ' + from : from + ' 至 ' + to);
  }
  const operators: Labels = { contains: '包含 ', gte: '≥ ', lte: '≤ ' };
  return name + ' ' + (operators[op] || '') + (Array.isArray(value) ? value.join('、') : String(value));
}

/** Describe the submitted query, never unsaved values in a filter control. */
export function querySummary(query: FilterContribution, labels: Labels) {
  const conditions = query.filters.map(item => describeCondition(item, labels));
  if (query.search) conditions.push('关键词 ' + query.search);
  return [...new Set(conditions)];
}

export function dashboardScopes(
  definition: PageDefinition, queries: QueryMap, page: Condition[], charts: Record<string, string>,
  sources: Record<number, PlatformForm>,
) {
  const notes = new Map<string, { text: string; detail: string; applied?: boolean }>();
  const candidates = definition.widgets.filter(item => ['metric', 'chart', 'record-list'].includes(item.type));
  const exclusions = new Map<string, Set<string>>();
  for (const control of definition.widgets) {
    if (control.type !== 'record-filter') continue;
    const source = widgetSourceId(definition, control);
    if (!source) continue;
    const peers = candidates.filter(item => widgetSourceId(definition, item) === source);
    const targets = peers.filter(item => control.targetWidgetIds?.includes(item.id));
    if (!targets.length) continue;
    const query = queries[control.id];
    const labels = fieldLabels(sources[source]);
    const conditions = query?.ready !== false && query ? querySummary(query, labels) : [];
    const range = targets.length === candidates.length ? '全部组件' : '部分组件';
    const scope = targets.map(item => item.title).join('、');
    notes.set(control.id, {
      text: conditions.length ? (conditions.length === 1 ? conditions[0] : conditions.length + ' 项条件') + ' · ' + range : range,
      detail: [...conditions, '作用于 ' + scope].join('；'),
      applied: Boolean(conditions.length),
    });
    if (!conditions.length) continue;
    for (const item of peers) {
      if (targets.includes(item)) continue;
      const own = componentQuery(definition, queries, charts, item.id);
      const active = [...own.filters, ...(source === definition.sourceFormId ? page : [])];
      const missed = exclusions.get(item.id) ?? new Set<string>();
      for (const {field} of query.filters) {
        if (!active.some(filter => filter.field === field)) missed.add(labels[field] || field);
      }
      if (query.search && !own.search) missed.add('关键词');
      if (missed.size) exclusions.set(item.id, missed);
    }
  }
  for (const [id, omitted] of exclusions) {
    const item = candidates.find(widget => widget.id === id)!;
    const hasLocalFilters = item.type === 'record-list' && item.showFilters !== false;
    const fields = [...omitted].join('、');
    const all = !hasLocalFilters && omitted.size === 1 && !omitted.has('关键词');
    notes.set(id, {text: (all ? '全部' : '未跟随') + fields, detail: '此组件未应用筛选栏中的' + fields + '条件'});
  }
  return notes;
}

/** A link to records alone changes the list query, not the aggregate endpoint. */
export function aggregateLinks<T>(definition: PageDefinition | undefined, values: Record<string, T>) {
  if (!definition) return values;
  const ids = new Set(definition.widgets.filter(item => item.type === 'metric' || item.type === 'chart').map(item => item.id));
  if (!ids.size) return values;
  return Object.fromEntries(Object.entries(values).filter(([id]) =>
    definition.widgets.find(item => item.id === id)?.targetWidgetIds?.some(target => ids.has(target))));
}

/** Only reuse a visible result if all incoming links for that particular tile are unchanged. */
export function widgetQueryKeys(definition: PageDefinition | undefined, queries: QueryMap, charts: Record<string, string>) {
  const keys = new Map<string, string>();
  if (!definition) return keys;
  for (const target of definition.widgets) {
    if (target.type !== 'metric' && target.type !== 'chart') continue;
    const links = definition.widgets.filter(item => item.targetWidgetIds?.includes(target.id));
    keys.set(target.id, JSON.stringify(links.map(({id, type}) => [id, type === 'chart' ? charts[id] : queries[id]])));
  }
  return keys;
}

export function chartLinkText(value: string) {
  const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  return day ? Number(day[2]) + '月' + Number(day[3]) + '日' : value;
}

export function statisticalResultComplete(
  definition: PageDefinition,
  data?: {errors?: string[]; widgetErrors?: Record<string, string[]>; widgets?: Record<string, unknown>},
) {
  return Boolean(data && !data.errors?.length && definition.widgets.every(item =>
    (item.type !== 'metric' && item.type !== 'chart') || (data.widgets?.[item.id] && !data.widgetErrors?.[item.id]?.length)));
}

export function linkedChart(widget: PageWidget) {
  return widget.type === 'chart' && (widget.interaction ?? 'filter') === 'filter' && Boolean(widget.targetWidgetIds?.length);
}
