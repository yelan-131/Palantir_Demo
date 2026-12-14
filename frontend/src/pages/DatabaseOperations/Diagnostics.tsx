import { useState } from 'react';
import { Alert, Button, Tabs } from 'antd';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { Icon } from '@/components/Icon';
import PageLoader from '@/components/PageLoader';
import RefreshButton from '@/components/RefreshButton';
import { StateBlock } from '@/components/StateBlock';
import { bytes, format, time } from './model';
import useMonitor from './useMonitor';

interface Statement {
  query_id: string; calls: number; mean_ms: number; max_ms: number; total_ms: number;
  share_percent: number | null; hit_percent: number | null; temp_bytes: number; advice: string;
}
interface Candidate {
  kind: 'sequential' | 'duplicate' | 'unused'; schema: string; table: string; index: string | null;
  peer: string | null; scans: number; seq_scans: number; rows_read: number; bytes: number; advice: string;
}
interface Replication {
  role: 'primary' | 'standby'; read_only: boolean; full_visibility: boolean;
  connected: number | null; streaming: number | null; receiver: string | null;
  replay_lag_bytes: number | null; paused: boolean | null;
  replicas: { state: string | null; sync_state: string | null; lag_bytes: number | null }[];
}
interface Report {
  mode: 'managed'; measured_at: string; expected_standbys: number; replay_limit_mib: number;
  statements: { count: number; total_ms: number; top: Statement[] } | null;
  indexes: { stats_reset_at: string | null; items: Candidate[] } | null;
  replication: Replication | null;
}

const duration = (ms: number) => ms < 1000 ? format(ms) + ' ms' : format(Number((ms / 1000).toFixed(2))) + ' s';
const percent = (n: number | null) => n == null ? '—' : format(n) + '%';
const lag = (n: number | null) => n == null || n < 0 ? '未知' : bytes(n);
const kinds = { sequential: '频繁顺序扫描', duplicate: '重复索引', unused: '未扫描索引' };

function Statements({ data }: { data: Report['statements'] }) {
  const [expanded, setExpanded] = useState<string | null>();
  if (!data) return <p className="ops-empty-line">暂未取得指纹统计。请核实 pg_stat_statements 扩展、预加载设置和统计权限。</p>;
  if (!data.top.length) return <p className="ops-empty-line">当前数据库还没有记录到已完成的顶层查询。</p>;
  const selected = expanded === undefined ? data.top[0].query_id : expanded;
  return <>
    <div className="ops-meta">
      <span>共 {format(data.count)} 个查询指纹</span><span>累计执行 {duration(data.total_ms)}</span>
      <span>按累计耗时列出前 10 项，展开查看诊断</span>
    </div>
    <div className="ops-sql-grid ops-sql-head" aria-hidden="true">
      <span>查询指纹</span><span>耗时占比</span><span>累计耗时</span><span>调用次数</span><span>平均耗时</span><span>最长耗时</span>
    </div>
    {data.top.map(row => {
      const open = selected === row.query_id;
      return <article className="ops-sql-row" key={row.query_id}>
        <button type="button" className="ops-sql-grid" aria-expanded={open}
          onClick={() => setExpanded(open ? null : row.query_id)}>
          <span><Icon icon={open ? ChevronDown : ChevronRight} />{row.query_id}</span>
          <span className="ops-sql-share" aria-label={'耗时占比 ' + percent(row.share_percent)}>
            <span aria-hidden="true"><i style={{ width: percent(row.share_percent ?? 0) }} /></span>{percent(row.share_percent)}
          </span>
          <span><small>累计</small>{duration(row.total_ms)}</span>
          <span><small>调用</small>{format(row.calls)}</span>
          <span><small>平均</small>{duration(row.mean_ms)}</span>
          <span><small>最长</small>{duration(row.max_ms)}</span>
        </button>
        {open && <div className="ops-sql-advice">
          <p>{row.advice}</p>
          <div className="ops-meta"><span>共享缓冲命中率 {percent(row.hit_percent)}</span>
            <span>临时块读写 {bytes(row.temp_bytes)}</span></div>
        </div>}
      </article>;
    })}
    <p className="ops-note">占比按当前库所有可见顶层调用的执行时间计算。可用指纹对照慢查询记录，诊断页不读取 SQL 正文。</p>
  </>;
}

function Indexes({ data }: { data: Report['indexes'] }) {
  if (!data) return <p className="ops-empty-line">索引统计不可用。请检查 track_counts 设置与权限。</p>;
  return <>
    <div className="ops-meta">
      <span>数据库统计重置于 {time(data.stats_reset_at)}</span>
      <span>每类最多 5 项，需人工复核</span>
    </div>
    {data.items.map(r => <article key={JSON.stringify([r.schema, r.table, r.index])} className="ops-incident ops-index-review">
      <div>
        <h3><span className="ops-warning">{kinds[r.kind]}</span>{r.schema}.{r.table}</h3>
        {r.index && <p>{r.index}{r.peer && ' · 对照 ' + r.peer}</p>}
        <p>{r.advice}</p>
      </div>
      <div className="ops-incident-dates">
        <span>{r.index ? '索引' : '表'}占用 {bytes(r.bytes)}</span>
        <span>索引扫描 {format(r.scans)} 次{!r.index && ' · 顺序扫描 ' + format(r.seq_scans) + ' 次'}</span>
        {!r.index && <span>顺序读取 {format(r.rows_read)} 行</span>}
      </div>
    </article>)}
    {!data.items.length && <p className="ops-empty-line">当前没有达到复核条件的表或索引。</p>}
    <p className="ops-note">请覆盖完整业务周期，在测试库核对执行计划、写入成本和依赖。此处不会自动建删索引。</p>
  </>;
}

function ReplicaStatus({ report }: { report: Report }) {
  const { replication: r, expected_standbys: expected, replay_limit_mib: limit } = report;
  if (!r) return <p className="ops-empty-line">暂时无法确认节点角色，请检查数据库连接与统计权限。</p>;
  const primary = r.role === 'primary';
  return <>
    <div className="ops-trend-stats">
      <span>当前节点 <b>{primary ? '主库' : '备库'}</b></span>
      <span>默认事务 <b>{r.read_only ? '只读' : '读写'}</b></span>
      {primary && r.full_visibility && <>
        <span>物理连接 <b>{r.connected}</b></span><span>流复制中 <b>{r.streaming}</b></span>
      </>}
    </div>
    <p className="ops-note">{expected
      ? '写入口目标为至少 ' + expected + ' 个流复制备库，每个回放差距不超过 ' + limit + ' MiB。'
      : '当前未设置主库的备库数量目标，复制告警关闭。'}</p>
    {!r.full_visibility ? <p className="ops-empty-line">复制详情不可见，请检查统计权限。</p> : primary ? <>
      {r.replicas.map((peer, i) =>
        <article className="ops-incident" key={i}>
          <div><h3>物理连接 {i + 1}</h3>
            <p>发送状态 {peer.state ?? '未知'} · 同步模式 {peer.sync_state ?? '未知'}</p></div>
          <span className={expected && peer.lag_bytes != null && peer.lag_bytes > limit * 1024 ** 2 ? 'ops-critical' : ''}>
            回放差距 {lag(peer.lag_bytes)}
          </span>
        </article>)}
      {!r.replicas.length && <p className="ops-empty-line">当前未观测到物理复制连接。</p>}
      <p className="ops-note">最多列出 16 个直接连接。回放差距按主库当前位置与对端已回放的 WAL 字节数计算，连接数无法证明备库可提升。</p>
    </> : <article className="ops-incident">
      <div><h3>接收进程 {r.receiver ?? '未观测到'}</h3>
        <p>日志回放{r.paused == null ? '状态未知' : r.paused ? '已暂停' : '未暂停'}</p></div>
      <span>已接收待回放 {lag(r.replay_lag_bytes)}</span>
    </article>}
    <h3>故障切换</h3>
    <p className="ops-note">由运维人员在部署主机执行。先隔离旧主库，确认备库回放位置后再提升。切换后核验写入口并重建备库。</p>
  </>;
}

export default function Diagnostics() {
  const { data, error, request, busy } = useMonitor<Report | { mode: 'disabled' }>('diagnostics');
  if (!data) return !error ? <PageLoader /> : <StateBlock kind="error" title="无法获取诊断数据"
    description={error} action={<Button onClick={() => void request()}>重试</Button>} />;
  const report = data.mode === 'managed' ? data : undefined;
  const role = report?.replication;
  return <>
    <header className="ops-heading">
      <div><h1>性能诊断</h1>
        {report && <div className="ops-meta"><span>采样于 {time(report.measured_at)}</span>
          <span>{!role ? '节点角色未知' : role.role === 'standby' ? '备库 · 只读' : role.read_only ? '主库 · 只读' : '主库'}</span>
          {role?.streaming != null && <span>{role.streaming} 个连接正在流复制</span>}
        </div>}
      </div>
      <RefreshButton busy={busy} onRefresh={() => request()} />
    </header>
    {error && <Alert showIcon type="error" message={error + ' 当前为上次读取的结果。'} />}
    {report ? <section className="ops-ledger ops-monitor">
      <Tabs items={[
        { key: 'sql', label: 'SQL 耗时', children: <Statements data={report.statements} /> },
        { key: 'indexes', label: '索引建议' + (report.indexes ? ' · ' + report.indexes.items.length : ''),
          children: <Indexes data={report.indexes} /> },
        { key: 'replication', label: '主从复制', children: <ReplicaStatus report={report} /> },
      ]} />
    </section> : <section className="ops-notices"><StateBlock kind="empty" title="当前数据库不提供性能诊断"
      description="连接 PostgreSQL 后可查看 SQL 指纹、索引建议和复制状态。" /></section>}
  </>;
}
