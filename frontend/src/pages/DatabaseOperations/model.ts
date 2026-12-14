export type Tier = 'hot' | 'cold' | 'review' | 'held' | 'future';
export const tiers: Record<Tier, string> = {
  hot: '热数据', cold: '冷数据', review: '到期复核', held: '已冻结', future: '未来月份',
};
export const outcomes = {
  created: '已归档', reused: '已复用', verified: '核验一致',
  failed: '处理失败', interrupted: '运行中断', checked_only: '仅核验文件',
};
export const states = {
  idle: '等待运行', running: '运行中', ok: '本轮完成', failed: '运行失败',
  attention: '需检查', blocked: '已阻断', disabled: '未启用',
};
export interface Policy {
  enabled: boolean; hot_months: number; review_after_months: number; batch_months: number; hold_months: string[];
}
export interface Month {
  month: string; roots: number; details: number; body_bytes: number; tier: Tier;
}
export interface Receipt {
  copies: number; bytes: number; invalid: number; checked_at: string | null; outcome: keyof typeof outcomes;
}
export interface Control {
  mode: 'managed' | 'preview' | 'unavailable'; policy: Policy & { tenant_id: number; version: number };
  online: boolean; revision: string | null;
  pending: { id: string; requested_at: string } | null;
  worker: {
    status: keyof typeof states; heartbeat_at: string; interval_hours: number;
    started_at: string | null; finished_at: string | null; request_id: string | null;
    months: Record<string, Receipt>; results: Record<string, keyof typeof outcomes>;
  } | null;
}
export const kinds = { workflow: '流程', form: '表单', page: '组件页' };
export interface Overview {
  tenant_id: number; as_of: string; measured_at: string; control: Control;
  inventory: {
    engine: string; layout: string; audit_count: number; audit_bytes: number;
    months: Month[]; undated_roots: number; unresolved_details: number;
    history: {
      totals: Record<keyof typeof kinds, Record<string, number>>;
      workflow_instances: { missing_snapshot: number; unpinned: number };
    };
  };
}

export const format = (n: number) => n.toLocaleString('zh-CN');
export function bytes(n: number) {
  const unit = Math.min(4, Math.floor(Math.log2(Math.max(n, 1)) / 10));
  return Number((n / 1024 ** unit).toFixed(unit ? 1 : 0)) + ' ' + ['B', 'KiB', 'MiB', 'GiB', 'TiB'][unit];
}
export function time(value?: string | null) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';
}
const calendar = (month: string) => Number(month.slice(0, 4)) * 12 + Number(month.slice(5, 7));
export function tierFor(month: string, asOf: string, policy: Policy): Tier {
  const age = calendar(asOf) - calendar(month);
  if (policy.hold_months.includes(month)) return 'held';
  if (age < 0) return 'future';
  if (age <= policy.hot_months) return 'hot';
  return age > policy.review_after_months ? 'review' : 'cold';
}
export const isCold = (tier: Tier) => tier === 'cold' || tier === 'review';
export const problem = (row?: Receipt) => Boolean(row?.invalid || ['failed', 'interrupted'].includes(row?.outcome || ''));

export function metrics({ inventory, control }: Overview) {
  const distribution = (Object.keys(tiers) as Tier[]).map(tier => {
    const rows = inventory.months.filter(row => row.tier === tier);
    return { tier, count: rows.reduce((n, row) => n + row.roots + row.details, 0),
      size: rows.reduce((n, row) => n + row.body_bytes, 0) };
  });
  const history = Object.values(inventory.history.totals);
  const receipts = Object.values(control.worker?.months || {});
  const eligible = inventory.months.filter(row => isCold(row.tier));
  const covered = eligible.filter(row => control.worker?.months[row.month]?.copies);
  return {
    distribution, eligible: eligible.length, covered: covered.length,
    coldBytes: receipts.reduce((n, row) => n + row.bytes, 0),
    copies: receipts.reduce((n, row) => n + row.copies, 0),
    assigned: distribution.reduce((n, row) => n + row.count, 0),
    versionBytes: history.reduce((n, row) => n + row.body_bytes, 0),
    versions: history.reduce((n, row) => n + row.versions, 0),
    review: history.reduce((n, row) => n + row.review_versions, 0),
  };
}

export function notices(data: Overview) {
  const { inventory: inv, control: c } = data;
  const messages: string[] = [];
  if (c.mode === 'unavailable') messages.push('管理目录暂不可用，当前按示例策略预览。请检查权限、策略与任务回执。');
  if (c.mode === 'managed' && !c.online) messages.push(c.worker ? '维护进程心跳已过期，显示上次回执。请检查服务。' : '尚未收到维护进程心跳，请核对接入配置。');
  if (c.worker?.status === 'blocked') messages.push('新副本发布已暂停，请核对文件、源月份和明细关联。');
  if (c.worker?.status === 'failed') messages.push('最近一轮运行失败，请检查维护进程日志。');
  const failures = Object.values(c.worker?.months ?? {}).filter(problem).length;
  if (failures) messages.push(failures + ' 个月份存在副本异常或任务中断，请核验归档文件。');
  else if (c.worker?.status === 'attention') messages.push('最近一轮需要核对，请检查未归月事件和各月处理结果。');
  if (inv.undated_roots || inv.unresolved_details) messages.push(
    format(inv.undated_roots) + ' 条主事件无法归月，' + format(inv.unresolved_details) + ' 条明细无法关联。');
  const refs = inv.history.workflow_instances;
  if (refs.missing_snapshot || refs.unpinned) messages.push(
    '流程实例中有 ' + format(refs.missing_snapshot) + ' 条缺少快照，' + format(refs.unpinned) + ' 条未固定版本。');
  const future = inv.months.filter(row => row.tier === 'future').length;
  if (future) messages.push(future + ' 个未来月份未参与归档，请核对事件时间。');
  const old = inv.months.filter(row => row.tier === 'review').length;
  const review = metrics(data).review;
  if (old || review) messages.push((c.mode === 'managed' ? '' : '按示例策略，') + old + ' 个审计月份、' + format(review) + ' 个历史版本已到复核期。数据仍保留。');
  return messages;
}
