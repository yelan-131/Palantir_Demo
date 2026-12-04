import { getToolHelp } from '../../pages/AccountCenter/aiRegistryHelp';

export interface TracePresentationInput {
  id: string;
  kind: 'note' | 'tool' | 'result' | 'page' | 'skill';
  content: string;
  status?: string;
  tool?: string;
  skillId?: string;
  toolCallId?: string;
  stepId?: string;
  pageTitle?: string;
  sideEffect?: string;
  resultCount?: number;
  resultPayload?: unknown;
  summary?: string;
  error?: string;
  queryContext?: string;
  source?: 'dsh' | 'validation' | 'reasoning';
}

interface TraceResultPreviewItem {
  label: string;
  secondary?: string;
  description?: string;
}

export interface TraceResultPreview {
  items: TraceResultPreviewItem[];
  remaining: number;
}

export interface TracePresentationRow {
  id: string;
  kind: 'note' | 'tool' | 'page' | 'skill';
  content: string;
  status?: string;
  statusLabel?: string;
  tool?: string;
  skillId?: string;
  title?: string;
  resultCount?: number;
  resultPreview?: TraceResultPreview;
  detail?: string;
  queryContext?: string;
  hasResult?: boolean;
  source?: 'dsh' | 'validation' | 'reasoning';
}

const statusLabels: Record<string, string> = {
  active: '执行中',
  running: '执行中',
  completed: '已完成',
  waiting_confirmation: '待确认',
  rolled_back: '已回滚',
  skipped: '未执行',
  validation_failed: '参数校验失败',
  blocked: '操作受阻',
  failed: '执行失败',
  error: '执行失败',
  timeout: '执行超时',
  cancelled: '已取消',
  interrupted: '未收到结果',
  stopped: '已停止',
};

export function getTraceStatusLabel(status?: string): string | undefined {
  return status && Object.prototype.hasOwnProperty.call(statusLabels, status) ? statusLabels[status] : undefined;
}

export function getTraceQueryContext(tool: string | undefined, payload: unknown): string | undefined {
  if (tool !== 'platform.form_settings.query') return undefined;
  const args = resultObject(payload);
  if (!args) return undefined;
  const { form_id, form_code, form_name, application_id, subject } = args;
  if (form_id) return '按表单 ID 查找';
  if (typeof form_code === 'string' && form_code.trim()) return '按表单编码查找';
  if (typeof form_name === 'string' && form_name.trim()) return '按表单名称查找';
  if (application_id) return '按应用列出表单';
  if (subject === 'fields') return '列出表单和字段';
  return '列出表单';
}

const genericCountSummary = /^(?:Result count:\s*|结果(?:数)?[：:]?\s*)(\d+)[。.]?$/i;
const genericCompletedSummary = /^(?:Tool completed|工具已完成)[。.]?$/i;
const resultPreviewLimit = 6;
const readTools = new Set([
  'platform.application_settings.query', 'platform.form_settings.query', 'platform.identity_settings.query',
  'forms.query_records', 'forms.get_record', 'knowledge.search', 'pages.get', 'pages.query',
]);
const toolTitles: Record<string, string> = {
  'pages.get': '读取页面配置',
  'pages.create': '创建页面草稿',
  'pages.publish': '发布页面',
  'pages.update': '更新页面草稿',
  'menus.create_entry': '新增菜单入口',
  'menus.update_entry': '更新菜单入口',
  'menus.delete_entry': '删除菜单节点',
};

function resultObject(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}

const confirmationReceiptStatuses = new Set(['completed', 'failed', 'rolled_back', 'skipped', 'cancelled']);

export function reconcileConfirmationTrace(
  trace: TracePresentationInput[] | undefined,
  toolResults?: unknown,
  runStatus?: string,
): TracePresentationInput[] | undefined {
  if (!trace?.some(item => item.status === 'waiting_confirmation' && (item.kind === 'tool' || item.kind === 'result'))) return trace;

  const receipts = new Map<string, Record<string, unknown>[]>();
  if (Array.isArray(toolResults)) {
    for (const value of toolResults) {
      const receipt = resultObject(value);
      if (!receipt || typeof receipt.tool !== 'string' || typeof receipt.status !== 'string'
        || !confirmationReceiptStatuses.has(receipt.status)) continue;
      const previous = receipts.get(receipt.tool) || [];
      previous.push(receipt);
      receipts.set(receipt.tool, previous);
    }
  }

  return trace.map(item => {
    if (item.status !== 'waiting_confirmation' || (item.kind !== 'tool' && item.kind !== 'result')) return item;
    const receipt = item.tool ? receipts.get(item.tool)?.shift() : undefined;
    const status = typeof receipt?.status === 'string' ? receipt.status
      : runStatus === 'cancelled' ? 'cancelled'
      : runStatus === 'failed' ? (receipts.size ? 'skipped' : 'interrupted')
      : runStatus === 'completed' ? 'completed' : undefined;
    if (!status) return item;

    const resultItem = resultObject(receipt?.item);
    return {
      ...item,
      kind: 'result',
      status,
      resultCount: typeof resultItem?.result_count === 'number' ? resultItem.result_count : undefined,
      resultPayload: receipt?.result ?? resultItem?.payload,
      summary: typeof resultItem?.summary === 'string' ? resultItem.summary : undefined,
      error: typeof receipt?.error === 'string' ? receipt.error : undefined,
    };
  });
}

function previewText(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  const text = value.replace(/\s+/g, ' ').trim();
  return text.length > 72 ? `${text.slice(0, 71)}…` : text || undefined;
}

function previewForm(value: unknown, includeFields: boolean): TraceResultPreviewItem | undefined {
  const form = resultObject(value);
  const name = previewText(form?.name);
  const code = previewText(form?.code);
  if (name) {
    const fields = includeFields && Array.isArray(form?.fields)
      ? form.fields.flatMap(field => previewText(resultObject(field)?.label) || []) : [];
    const description = fields.length ? `字段 ${fields.slice(0, resultPreviewLimit).join('、')}${fields.length > resultPreviewLimit ? ` 等 ${fields.length} 个` : ''}` : undefined;
    return { label: name, secondary: code === name ? undefined : code, ...(description ? { description } : {}) };
  }
  return code ? { label: code } : undefined;
}

function previewRecord(value: unknown): TraceResultPreviewItem | undefined {
  const id = resultObject(value)?.id;
  if (typeof id === 'number' && Number.isSafeInteger(id) && id > 0) return { label: `记录 #${id}` };
  if (typeof id === 'string' && /^[1-9]\d{0,15}$/.test(id)) return { label: `记录 #${id}` };
  return undefined;
}

function resultData(value: unknown): Record<string, unknown> {
  const payload = resultObject(value);
  return resultObject(payload?.result) ?? payload ?? {};
}

function previewNamedResult(value: unknown): TraceResultPreviewItem | undefined {
  const result = resultObject(value);
  const label = previewText(result?.title) ?? previewText(result?.name) ?? previewText(result?.display_name)
    ?? previewText(result?.document_title) ?? previewText(result?.label);
  return label ? { label } : undefined;
}

function pageTitle(payload: Record<string, unknown>): string | undefined {
  return previewText(resultObject(payload.definition)?.title)
    ?? previewText(resultObject(payload.publishedDefinition)?.title) ?? previewText(payload.title);
}

function getQueryResults(tool: string, payload: Record<string, unknown>): { items: unknown[]; label: (value: unknown) => TraceResultPreviewItem | undefined } | undefined {
  if (tool === 'forms.get_record') {
    const record = resultObject(payload.record);
    return record ? { items: [record], label: previewRecord } : undefined;
  }
  if (tool === 'pages.get') {
    const title = pageTitle(payload);
    return title || payload.code ? { items: [{ title }], label: previewNamedResult } : undefined;
  }
  const collection = [payload.items, payload.records, payload.results, payload.nodes, payload.relations].find(Array.isArray);
  if (!collection) return undefined;
  const label = tool === 'platform.form_settings.query'
    ? (value: unknown) => previewForm(value, payload.subject === 'fields' || payload.subject === 'forms')
    : tool === 'forms.query_records' ? previewRecord
      : previewNamedResult;
  return { items: collection, label };
}

function getResultPreview(results: ReturnType<typeof getQueryResults>): TraceResultPreview | undefined {
  if (!results) return undefined;
  const items = results.items.map(results.label).filter((item): item is TraceResultPreviewItem => item !== undefined);
  if (!items.length) return undefined;
  return { items: items.slice(0, resultPreviewLimit), remaining: Math.max(0, items.length - resultPreviewLimit) };
}

function getActionDetail(tool: string, payload: Record<string, unknown>): string | undefined {
  if (tool === 'forms.create_form_definition') {
    const form = previewText(resultObject(payload.form)?.name) ?? previewText(payload.form_name);
    return form ? `已创建表单「${form}」` : undefined;
  }
  if (tool === 'forms.publish_to_menu') {
    const destination = previewText(payload.destination);
    return destination ? `已发布表单并挂载到「${destination}」` : undefined;
  }
  if (tool === 'forms.update_record' || tool === 'forms.create_dynamic_record_draft') {
    const record = previewRecord({ id: payload.record_id });
    if (!record) return undefined;
    const form = previewText(payload.form_name);
    const action = tool === 'forms.update_record' ? '已更新' : '已保存草稿';
    return `${action}${form ? `「${form}」的` : ''}${record.label}`;
  }
  const title = tool.startsWith('pages.') ? pageTitle(payload) : previewText(payload.title);
  if (!title) return undefined;
  switch (tool) {
    case 'pages.create': return `已创建页面草稿「${title}」`;
    case 'pages.publish': return `已发布页面「${title}」`;
    case 'pages.update': return `已更新页面草稿「${title}」`;
    case 'menus.create_entry': return `已新增菜单入口「${title}」`;
    case 'menus.update_entry': {
      const visibility = payload.visible === false ? '，当前已隐藏' : payload.visible === true ? '，当前显示' : '';
      return `已更新菜单入口「${title}」${visibility}`;
    }
    case 'menus.delete_entry': return `已删除菜单节点「${title}」`;
    default: return undefined;
  }
}

function toolRow(item: TracePresentationInput): TracePresentationRow {
  const hasResult = item.kind === 'result';
  const status = item.status || (hasResult ? 'completed' : 'running');
  const summary = item.summary?.trim();
  const countMatch = summary?.match(genericCountSummary);
  const tool = item.tool || '';
  const read = item.sideEffect ? item.sideEffect === 'read' : readTools.has(tool);
  const completed = hasResult && status === 'completed';
  const payload = resultData(item.resultPayload);
  const queryResults = completed && read ? getQueryResults(tool, payload) : undefined;
  const legacyCount = completed && read && readTools.has(tool)
    ? item.resultCount ?? (countMatch ? Number(countMatch[1]) : undefined) : undefined;
  const resultCount = queryResults?.items.length ?? legacyCount;
  const actionDetail = completed && !read ? getActionDetail(tool, payload) : undefined;
  const detail = item.error?.trim() || actionDetail || (hasResult && status !== 'waiting_confirmation' && summary
    && summary !== tool && summary !== status && summary !== payload.status
    && !countMatch && !genericCompletedSummary.test(summary) ? summary : undefined);
  const title = tool && (getToolHelp(tool)?.title || toolTitles[tool] || tool) || '工具';
  const statusLabel = getTraceStatusLabel(status) || (hasResult ? '已收到结果' : '执行中');
  return {
    id: item.toolCallId ? `trace-call:${item.toolCallId}:${item.tool ?? ''}` : item.id,
    kind: 'tool',
    content: title,
    tool: item.tool,
    title,
    status,
    statusLabel,
    resultCount,
    resultPreview: getResultPreview(queryResults),
    detail,
    queryContext: item.queryContext,
    hasResult,
  };
}

function mergeToolRows(previous: TracePresentationRow, next: TracePresentationRow): TracePresentationRow {
  const outcome = next.hasResult ? next : previous;
  return {
    ...outcome,
    id: previous.id,
    queryContext: previous.queryContext ?? next.queryContext,
  };
}

export function buildTracePresentation(items: TracePresentationInput[] = []) {
  const rows: TracePresentationRow[] = [];
  const correlatedRows = new Map<string, number>();
  const pendingLegacyCalls = new Map<string, number>();

  for (const [index, item] of items.entries()) {
    if (item.kind !== 'tool' && item.kind !== 'result') {
      rows.push({
        id: item.id, kind: item.kind, content: item.content, status: item.status,
        statusLabel: getTraceStatusLabel(item.status), skillId: item.skillId, source: item.source,
      });
      continue;
    }

    const row = toolRow(item);
    if (item.toolCallId) {
      const offset = correlatedRows.get(row.id);
      if (offset === undefined) {
        correlatedRows.set(row.id, rows.length);
        rows.push(row);
      } else {
        rows[offset] = mergeToolRows(rows[offset], row);
      }
      continue;
    }

    const previous = items[index - 1];
    const legacyPending = item.tool ? pendingLegacyCalls.get(item.tool) || 0 : 0;
    const adjacentLegacyPair = item.kind === 'result' && item.tool && legacyPending === 1
      && previous?.kind === 'tool' && previous.tool === item.tool && !previous.toolCallId;
    if (adjacentLegacyPair) {
      rows[rows.length - 1] = mergeToolRows(rows[rows.length - 1], row);
    } else {
      rows.push(row);
    }
    if (item.tool && (item.kind === 'tool' || legacyPending > 0)) {
      pendingLegacyCalls.set(item.tool, legacyPending + (item.kind === 'tool' ? 1 : -1));
    }
  }

  return { rows };
}
