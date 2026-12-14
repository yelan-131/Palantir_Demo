import { useRef, useState } from 'react';
import { Alert, Button, Segmented, Select, Tabs } from 'antd';
import ReactECharts from 'echarts-for-react';
import type { EChartsOption } from 'echarts';
import { TECH_WHITE_CHART_THEME_NAME } from '@/theme/charts';
import { TECH_WHITE_PALETTE as colors } from '@/theme/techWhite';
import PageLoader from '@/components/PageLoader';
import RefreshButton from '@/components/RefreshButton';
import { StateBlock } from '@/components/StateBlock';
import { format, time } from './model';
import Forecast from './Forecast';
import { metricValue, metrics, series, type Incident, type Metric, type Series } from './trendModel';

export type Monitoring = Series | { mode: 'disabled' };
interface Props {
  data?: Monitoring; hours: number; setHours: (n: number) => void; busy: boolean; error: string;
  request: () => Promise<boolean>;
}

const related: Record<string, Metric> = {
  disk: 'disk_free_percent', capacity: 'disk_free_percent', growth: 'database_bytes', pool: 'pool_percent',
  locks: 'lock_count', slow: 'slow_count', spike: 'active',
};
const choices = Object.entries(metrics).map(([value, [label]]) => ({ value, label }));
const windows = [{ label: '1 小时', value: 1 }, { label: '24 小时', value: 24 }, { label: '7 天', value: 168 }];

function Timeline({ data, metric }: { data: Series; metric: Metric }) {
  const { values, valid, low, high, latest } = series(data, metric);
  const [name, method, unit] = metrics[metric];
  const display = (n: number | null) => metricValue(metric, n);
  const option: EChartsOption = {
    animation: false,
    tooltip: { trigger: 'axis', confine: true, valueFormatter: value => display(typeof value === 'number' ? value : null) },
    grid: { top: 18, left: 8, bottom: 8, right: 16, containLabel: true },
    xAxis: {
      type: 'category', boundaryGap: false, data: data.points.map(p => time(p.at)),
      axisLabel: { hideOverlap: true, formatter: (_, i) => {
        const date = new Date(data.points[i].at);
        const clock = date.toTimeString().slice(0, 5);
        return data.hours === 168 ? (date.getMonth() + 1) + '/' + date.getDate() + ' ' + clock : clock;
      } },
    },
    yAxis: { type: 'value', scale: unit === 'bytes', min: unit === 'bytes' ? undefined : 0,
      max: unit === '%' ? 100 : undefined, minInterval: unit === '' ? 1 : undefined,
      axisLabel: { formatter: display } },
    series: [{ name, type: 'line', data: values, connectNulls: false, smooth: false,
      showAllSymbol: true, symbol: 'circle', symbolSize: valid > 40 ? 3 : 6, itemStyle: { color: colors.primary } }],
  };
  return <>
    <div className="ops-trend-stats">
      <span>最近时段 <b>{display(latest)}</b></span><span>最低 <b>{display(low)}</b></span>
      <span>最高 <b>{display(high)}</b></span><span>每 {data.step_minutes} 分钟取{method}</span>
    </div>
    {valid ? <div role="img" aria-label={name + '趋势，最低 ' + display(low) + '，最高 ' + display(high)}>
      <ReactECharts option={option} notMerge theme={TECH_WHITE_CHART_THEME_NAME} style={{ height: 245 }} />
    </div> : <StateBlock compact kind="empty" title="所选时段暂无有效读数"
      description="请检查采样状态、统计权限或更换指标。" />}
    <p className="ops-note">每分钟采样，空缺时段保留断点。连接池数据来自负责采样的应用进程。</p>
  </>;
}

function Incidents({ items, active, showTrend }: {
  items: Incident[]; active: boolean; showTrend: (metric: Metric) => void;
}) {
  return <>
    {items.map(item =>
      <article className="ops-incident" key={item.code + item.opened_at}>
        <div>
          <h3><span className={active ? 'ops-' + item.level : 'ops-resolved'}>
            {active ? item.level === 'critical' ? '严重' : '预警' : '已恢复'}</span>{item.title}</h3>
          <p>{item.condition}</p><p>{item.advice} {related[item.code] &&
            <button type="button" className="ops-link" onClick={() => showTrend(related[item.code])}>查看趋势</button>}</p>
        </div>
        <div className="ops-incident-dates">
          <span>触发于 {time(item.opened_at)}</span>
          <span>{active ? '最近出现 ' + time(item.last_seen_at) : '恢复于 ' + time(item.resolved_at)}</span>
        </div>
      </article>)}
    {!items.length && <p className="ops-empty-line">{active ? '暂无已触发的告警。' : '所选时段没有恢复记录。'}</p>}
    <p className="ops-note">{active ? '当前告警跨时段显示，连续两次正常采样后恢复。'
      : '列出所选时段最近 40 条恢复记录。'}</p>
  </>;
}

function Channels({ data }: { data: Series['delivery'] }) {
  if (!data) return <p className="ops-empty-line">暂未获取消息渠道状态，请检查监测服务版本。</p>;
  return <>
    {([['企业微信', data.wecom], ['钉钉', data.dingtalk]] as const).map(([name, channel]) => {
      if (!channel) return <p className="ops-empty-line" key={name}>暂未获取{name}的渠道状态。</p>;
      const { enabled, misconfigured, pending, failed, last_sent_at, last_error_at } = channel;
      return <article className="ops-incident" key={name}>
        <div>
          <h3><span className={misconfigured ? 'ops-warning' : undefined}>
            {misconfigured ? '配置异常' : enabled ? '已配置' : '未配置'}
          </span>{name}</h3>
          <p>待发送 {format(pending)} 条 · <span className={failed ? 'ops-critical' : undefined}>发送失败 {format(failed)} 条</span></p>
          {misconfigured && <p>请检查服务端的{name}机器人凭据。</p>}
        </div>
        <div className="ops-incident-dates">
          <span>最近发送成功 {time(last_sent_at)}</span>
          <span>最近出错 {time(last_error_at)}</span>
        </div>
      </article>;
    })}
    <p className="ops-note">在服务端配置群机器人后，告警触发和恢复时会发送消息。待发送含重试，发送记录保留 8 天。</p>
  </>;
}

export default function Trends({ data, hours, setHours, busy, error, request }: Props) {
  const [metric, setMetric] = useState<Metric>('pool_percent');
  const chart = useRef<HTMLElement>(null);
  const [view, setView] = useState('active');
  if (!data) return !error ? <PageLoader /> : <StateBlock kind="error" title="趋势与告警读取失败"
    description={error} action={<Button onClick={() => void request()}>重试</Button>} />;
  const current = data.mode === 'managed' && data.hours === hours ? data : undefined;
  function showTrend(next: Metric) {
    setMetric(next);
    chart.current?.focus();
    chart.current?.scrollIntoView({ block: 'nearest' });
  }
  return <>
    <header className="ops-heading">
      <div><h1>趋势与告警</h1>
        {current && <div className="ops-meta"><span>最近采样 {time(current.last_sample_at)}</span>
          <span>所选时段 {format(current.sample_count)} 次采样</span></div>}
      </div>
      <div className="ops-actions">
        <Segmented options={windows} value={hours} onChange={setHours} />
        <RefreshButton busy={busy} onRefresh={() => request()} />
      </div>
    </header>
    {error && <Alert type="error" showIcon message={error + ' 如有数据，仍为上次读取的结果。'} />}
    {data.mode === 'disabled' && <section className="ops-notices">
      <StateBlock kind="empty" title="尚未接入持续采样" description="请在 PostgreSQL 部署中配置独立的监测目录，重启后端后会自动采样。" />
    </section>}
    {busy && !current && <PageLoader />}
    {current && <>
      {!current.online && <Alert showIcon type="warning" message="采样尚未开始或已中断，请检查应用进程和监测目录。告警可能未及时更新。" />}
      <section className="ops-ledger ops-monitor">
        <Tabs activeKey={view} onChange={next => {
          setView(next);
          if (next === 'forecast') setMetric('disk_available_bytes');
        }} destroyOnHidden items={[
          { key: 'active', label: '当前告警 · ' + current.active.length,
            children: <Incidents items={current.active} active showTrend={showTrend} /> },
          { key: 'history', label: '已恢复 · ' + current.history.length,
            children: <Incidents items={current.history} active={false} showTrend={showTrend} /> },
          { key: 'forecast', label: '容量预测', children: <Forecast data={current.forecast} showTrend={showTrend} /> },
          { key: 'channels', label: '消息渠道', children: <Channels data={current.delivery} /> },
        ]} />
      </section>
      <section className="ops-ledger ops-trend" ref={chart} tabIndex={-1}>
        <div className="ops-between"><h2>性能趋势</h2>
          <Select aria-label="趋势指标" value={metric} options={choices} onChange={setMetric} />
        </div>
        <Timeline data={current} metric={metric} />
      </section>
    </>}
  </>;
}
