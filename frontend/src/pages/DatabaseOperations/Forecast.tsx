import { format, time } from './model';
import { diskOutlook, metricValue, signedBytes, type Metric, type Series } from './trendModel';

export default function Forecast({ data, showTrend }: {
  data: Series['forecast']; showTrend: (metric: Metric) => void;
}) {
  if (!data) return <p className="ops-empty-line">暂未获取容量预测，请检查监测服务版本。</p>;
  const rows = [
    { label: '数据卷可用空间', metric: 'disk_available_bytes', value: data.disk },
    { label: '数据库占用', metric: 'database_bytes', value: data.database },
  ] as const;
  return <>
    {rows.map(({ label, metric, value }) => {
      if (!value) return <p key={metric} className="ops-empty-line">暂未获得{label}预测。</p>;
      const ready = value.status === 'ready';
      const disk = metric === 'disk_available_bytes' ? data.disk : undefined;
      return <article className="ops-incident" key={metric}>
        <div>
          <h3>
            {!ready && <span className={value.status === 'stale' ? 'ops-warning' : undefined}>
              {value.status === 'stale' ? '采样已过期' : '样本不足'}
            </span>}
            {ready && disk?.risk && <span className="ops-warning">空间预警</span>}
            {label}
          </h3>
          {ready && disk && <p>{diskOutlook(disk)}</p>}
          {ready ? <>
            <div className="ops-trend-stats">
              <span>最近读数 <b>{metricValue(metric, value.current_bytes)}</b></span>
              <span>日变化 <b>{signedBytes(value.daily_change_bytes)}</b></span>
              <span>7 天后 <b>{metricValue(metric, value.projected_7d_bytes)}</b></span>
              <span>30 天后 <b>{metricValue(metric, value.projected_30d_bytes)}</b></span>
            </div>
            <p>日变化四分位区间 {signedBytes(value.daily_low_bytes)} 至 {signedBytes(value.daily_high_bytes)}</p>
          </> : <p>最近读数 {metricValue(metric, value.current_bytes)}
            {value.status === 'stale' && '，请检查采样进程和读取权限。'}</p>}
          <button type="button" className="ops-link" onClick={() => showTrend(metric)}>查看{label}趋势</button>
        </div>
        <div className="ops-incident-dates">
          <span>最近采样 {time(value.observed_at)}</span>
          <span>有效 {format(value.hours)} 小时 · 分钟覆盖率 {format(value.coverage_percent)}%</span>
        </div>
      </article>;
    })}
    <p className="ops-note">按最近最多 8 天的每小时中位数估算，数据卷变化包含其他服务的占用。扩容后重新积累数据卷样本。</p>
    {rows.some(({ value }) => value?.status === 'insufficient') &&
      <p className="ops-note">至少需要 24 个有效小时（每小时采样 ≥ 30 次）、60% 的分钟覆盖率和最近 10 分钟内的 3 次有效采样。</p>}
  </>;
}
