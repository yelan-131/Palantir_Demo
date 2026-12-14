export interface WorkspaceItem {
  id: string;
  title: string;
  status: string;
  views?: string[];
  can_approve?: boolean;
  summary?: string;
  route_path?: string | null;
  form?: { id: number; name: string; code?: string } | null;
  application?: { name: string } | null;
  record?: { id: number } | null;
  workflow?: { id: number } | null;
  fields?: Array<{ label: string; value?: unknown }>;
  current_node?: string;
  updated_at?: string | null;
  created_at?: string | null;
}

export function itemTime(item: WorkspaceItem) {
  const raw = item.updated_at || item.created_at;
  if (!raw) return 0;
  const time = Date.parse(/T/.test(raw) && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(raw) ? `${raw}Z` : raw);
  return Number.isFinite(time) ? time : 0;
}

type ApprovalForm = { id: number; approval_configured?: boolean };

const statuses = {
  saved: { label: '已保存', tone: 'success', description: '普通填报，无需审批' },
  draft: { label: '草稿', tone: 'neutral', description: '已保存，尚未提交审批' },
  pending: { label: '待审批', tone: 'info', description: '等待审批人处理' },
  running: { label: '审批中', tone: 'info', description: '申请正在审核中' },
  done: { label: '已通过', tone: 'success', description: '审批已通过' },
  returned: { label: '已退回', tone: 'danger', description: '请补充后重新提交' },
  rejected: { label: '已驳回', tone: 'danger', description: '申请已被驳回' },
} as const;

// A form can lose its approval binding after an instance was created.
export function workspaceStatus(item: WorkspaceItem, forms?: ApprovalForm[]) {
  const saved = item.status === 'draft' && !item.workflow?.id
    && forms?.some(form => form.id === item.form?.id && form.approval_configured === false);
  const key = saved ? 'saved' : item.status;
  const meta = statuses[key as keyof typeof statuses] ?? { label: key, tone: 'neutral', description: key };
  return { key, ...meta };
}

// The API returns newest first. Only the first in-scope copy supplies display data.
export function uniqueWorkflowItems<T extends WorkspaceItem>(items: T[], source?: { formId: number; recordId: number }): T[] {
  const byId = new Map<string, T>();
  for (const item of items) {
    if (source && (item.form?.id !== source.formId || item.record?.id !== source.recordId)) continue;
    if (!byId.has(item.id)) byId.set(item.id, item);
  }
  // Check the full response in either order. Even a copy with no source can veto approval.
  for (const item of items) {
    const first = byId.get(item.id);
    if (!first?.can_approve || first === item) continue;
    if (!item.can_approve || item.workflow?.id !== first.workflow?.id
      || item.form?.id !== first.form?.id || item.record?.id !== first.record?.id
      || !item.views?.includes('pending') || !first.views?.includes('pending')) {
      byId.set(item.id, { ...first, can_approve: false });
    }
  }
  return [...byId.values()];
}

export function workspaceGroups(items: WorkspaceItem[], forms?: ApprovalForm[]) {
  const sorted = uniqueWorkflowItems(items).sort((a, b) => itemTime(b) - itemTime(a));
  const initiated = sorted.filter(item => item.views?.includes('initiated'));
  const unfinished = initiated.filter(item => ['returned', 'draft'].includes(workspaceStatus(item, forms).key));
  const unfinishedIds = new Set(unfinished.map(item => item.id));
  return {
    all: sorted,
    initiated,
    unfinished,
    waiting: initiated.filter(item => ['pending', 'running'].includes(item.status)),
    pending: sorted.filter(item => item.views?.includes('pending')),
    processed: sorted.filter(item => item.views?.includes('processed')),
    recent: sorted.filter(item => !unfinishedIds.has(item.id)),
  };
}

export function workspaceOverview(items: WorkspaceItem[], now = Date.now()) {
  const day = 24 * 60 * 60 * 1000;
  const datedItems = items.filter(item => Number.isFinite(itemTime(item)) && itemTime(item) > 0 && itemTime(item) <= now);
  const recentItems = datedItems.filter(item => itemTime(item) >= now - 7 * day)
    .sort((a, b) => itemTime(b) - itemTime(a));
  // Re-submitting a source record can produce more than one workflow item.
  const seen = new Set<string>();
  const recentUpdates = recentItems.filter(item => {
    const key = item.form?.id && item.record?.id ? `record:${item.form.id}:${item.record.id}` : `item:${item.id}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  const oldestWaiting = datedItems.filter(item => item.views?.includes('initiated') && ['pending', 'running'].includes(item.status))
    .sort((a, b) => itemTime(a) - itemTime(b))[0];
  return {
    recentUpdates,
    oldestWaiting,
    unchangedDays: oldestWaiting ? Math.floor((now - itemTime(oldestWaiting)) / day) : 0,
  };
}

export function workspaceItemRoute(item: WorkspaceItem, view: 'initiated' | 'pending' | 'processed' = 'initiated') {
  if (view === 'pending' && item.workflow?.id) return `/workflow?tab=pending&instance_id=${item.workflow.id}`;
  if (item.form?.id && item.record?.id) return `/dynamic/${item.form.id}?recordId=${item.record.id}`;
  // Runtime record pages preserve their existing permission checks and edit flow.
  if (item.route_path?.startsWith('/') && !item.route_path.startsWith('//')) {
    if (/[?&](recordId|record_id)=\d+/.test(item.route_path)) return item.route_path;
    if (item.record?.id && item.form?.id) return `${item.route_path}${item.route_path.includes('?') ? '&' : '?'}recordId=${item.record.id}`;
  }
  if (item.workflow?.id) return `/workflow?tab=${view}&instance_id=${item.workflow.id}`;
  return `/workflow?tab=${view}`;
}
