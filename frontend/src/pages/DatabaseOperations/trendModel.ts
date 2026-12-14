import { bytes, format } from './model';

export const metrics = {
  pool_percent: ['连接池占用', '峰值', '%'],
  active: ['活动客户端', '峰值', ''],
  slow_count: ['慢查询数', '峰值', ''],
  slow_mean_ms: ['历史指纹平均耗时', '最高均值', 'ms'],
  lock_count: ['锁等待数', '峰值', ''],
  scan_percent: ['索引扫描占比', '期末值', '%'],
  database_bytes: ['数据库占用', '期末值', 'bytes'],
  disk_available_bytes: ['数据卷可用空间', '最低值', 'bytes'],
  disk_free_percent: ['数据卷可用占比', '最低值', '%'],
} as const;

export type Metric = keyof typeof metrics;
export type Point = { at: string; samples: number } & Record<Metric, number | null>;
export interface Incident {
  code: string; title: string; level: 'critical' | 'warning'; condition: string; advice: string;
  opened_at: string; last_seen_at: string; resolved_at: string | null;
}
interface Projection {
  status: 'ready' | 'insufficient' | 'stale'; observed_at: string | null; hours: number; coverage_percent: number;
  current_bytes: number | null; daily_change_bytes: number | null; daily_low_bytes: number | null;
  daily_high_bytes: number | null; projected_7d_bytes: number | null; projected_30d_bytes: number | null;
}
interface DiskProjection extends Projection {
  threshold_bytes: number | null; days_to_10_percent: number | null; days_to_full: number | null; risk: boolean | null;
}
interface Channel {
  enabled: boolean; misconfigured: boolean; pending: number; failed: number;
  last_sent_at: string | null; last_error_at: string | null;
}
export interface Series {
  mode: 'managed'; hours: number; step_minutes: number; sample_count: number; online: boolean;
  last_sample_at: string | null; points: Point[]; active: Incident[]; history: Incident[];
  forecast?: { database?: Projection; disk?: DiskProjection };
  delivery?: { wecom?: Channel; dingtalk?: Channel };
}

export function signedBytes(value?: number | null) {
  if (value == null) return '—';
  return (value > 0 ? '+' : value < 0 ? '−' : '') + bytes(Math.abs(value));
}

function after(days: number) {
  if (days < 1 / 24) return '1 小时内';
  return days < 1 ? format(Math.round(days * 24)) + ' 小时后' : format(days) + ' 天后';
}

export function diskOutlook(disk: DiskProjection) {
  if (disk.status !== 'ready') return '';
  const { days_to_10_percent: limit, days_to_full: full } = disk;
  if (full === 0) return '数据卷空间已耗尽。';
  if (limit == null) return disk.risk === false ? '可用空间未持续下降。' : '趋势不稳定，暂时无法预计耗尽时间。';
  const threshold = '10%' + (disk.threshold_bytes == null ? '' : '（' + bytes(disk.threshold_bytes) + '）');
  const warning = limit === 0 ? '可用空间已降至或低于 ' + threshold : '可用空间预计 ' + after(limit) + '降至 ' + threshold;
  return warning + (full == null ? '。' : '，预计 ' + after(full) + '耗尽。');
}

export function metricValue(metric: Metric, value?: number | null) {
  if (value == null) return '—';
  const unit = metrics[metric][2];
  if (unit === 'bytes') return bytes(value);
  return format(Number(value.toFixed(2))) + (unit === 'ms' ? ' ms' : unit);
}

export function series(data: Series, metric: Metric) {
  const values = data.points.map(p => p[metric]);
  const observations = values.filter((v): v is number => v != null);
  return {
    values, latest: values[values.length - 1], valid: observations.length,
    low: observations.length ? Math.min(...observations) : null,
    high: observations.length ? Math.max(...observations) : null,
  };
}
