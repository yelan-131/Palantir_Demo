import { useEffect, useState } from 'react';
import { Alert, Button, Switch, Tabs } from 'antd';
import RefreshButton from '@/components/RefreshButton';
import PageLoader from '@/components/PageLoader';
import { StateBlock } from '@/components/StateBlock';
import { bytes, format, time } from './model';
import useMonitor from './useMonitor';

type Relation = { schema: string; table: string };
interface Sample {
  engine: string; measured_at: string; slow_ms: number;
  storage: { database_bytes: number; table_bytes: number | null; index_bytes: number | null;
    largest: (Relation & { total_bytes: number; index_bytes: number })[] | null } | null;
  disk: { total_bytes: number; used_bytes: number; available_bytes: number; sampled_at: string } | null;
  connections: { database: number; cluster: number; active: number | null; max_connections: number;
    full_visibility: boolean; stats_reset_at: string | null } | null;
  pool: { size: number; capacity: number; idle: number; checked_out: number; overflow: number } | null;
  slow: { count: number; running: { pid: number; query_id: string | null; elapsed_ms: number }[] } | null;
  statements: { count: number; top: { query_id: string; calls: number; mean_ms: number; max_ms: number; total_ms: number }[] } | null;
  indexes: { total: number; scanned: number; index_scans: number; seq_scans: number; scan_percent: number | null;
    unused_count: number; unused: (Relation & { index: string; bytes: number })[] } | null;
  locks: { count: number; waiting: { pid: number; wait_ms: number | null; blockers: number[] }[] } | null;
}

const size = (n?: number | null) => n == null ? '—' : bytes(n);
const ms = (n: number | null) => n == null ? '—' : n < 1000 ? Number(n.toFixed(1)) + ' ms' : (n / 1000).toFixed(2) + ' s';
const name = (r: Relation) => r.schema + '.' + r.table;

function Rows({ title, columns, rows, empty }: {
  title: string; columns: string[]; rows?: (string | number)[][]; empty: string;
}) {
  if (!rows?.length) return <p className="ops-empty-line">{rows ? empty : '暂未取得' + title + '，请检查统计配置与读取权限。'}</p>;
  return <div className="ops-scroll" tabIndex={0} role="region" aria-label={title}>
    <table><thead><tr>{columns.map(c => <th key={c} scope="col">{c}</th>)}</tr></thead>
      <tbody>{rows.map((row, i) => <tr key={i}>{row.map((v, j) => <td key={j}>{v}</td>)}</tr>)}</tbody>
    </table>
  </div>;
}

function Details({ data }: { data: Sample }) {
  const { locks, slow, statements, indexes, storage, connections } = data;
  const [tab, setTab] = useState(locks?.count ? 'locks' : slow?.count ? 'slow' : 'storage');
  return <section className="ops-ledger ops-monitor">
    <Tabs activeKey={tab} onChange={setTab} items={[
      { key: 'storage', label: '大表排行' },
      { key: 'slow', label: '慢查询' },
      { key: 'locks', label: '锁等待' },
      { key: 'indexes', label: '索引使用' },
    ]} />
    {tab === 'storage' && <>
      <Rows title="用户表占用" columns={['用户表', '索引占用', '总占用']} empty="当前数据库没有用户表。"
        rows={storage?.largest?.map(r => [name(r), bytes(r.index_bytes), bytes(r.total_bytes)])} />
      <p className="ops-note">按物理占用列出前 8 张用户表，含附属存储和索引。分区表按实际分区统计。</p>
    </>}
    {tab === 'slow' && <>
      <h3>正在执行 · 已达 {ms(data.slow_ms)}</h3>
      <Rows title="当前慢查询" columns={['查询指纹', '进程 PID', '已执行']} empty="当前未观测到超过阈值的查询。"
        rows={slow?.running.map(r => [r.query_id ?? '无指纹', r.pid, ms(r.elapsed_ms)])} />
      <h3>历史平均耗时 ≥ {ms(data.slow_ms)}{statements && ' · ' + format(statements.count) + ' 个指纹'}</h3>
      {statements ? <Rows title="历史慢查询" columns={['查询指纹', '调用次数', '平均耗时', '最长耗时', '累计耗时']}
        empty="可见历史中没有达到阈值的指纹。"
        rows={statements.top.map(r => [r.query_id, format(r.calls), ms(r.mean_ms), ms(r.max_ms), ms(r.total_ms)])} />
        : <p className="ops-empty-line">历史统计不可用，请核对会话读取权限和 pg_stat_statements 扩展。</p>}
      <p className="ops-note">每组最多显示 8 项。指纹用于关联同类查询，历史数据按累计执行时间计算，不展示 SQL 原文。</p>
    </>}
    {tab === 'locks' && <>
      <Rows title="锁等待" columns={['等待进程 PID', '阻塞进程 PID', '等待时长']} empty="采样时未发现等待中的锁。"
        rows={locks?.waiting.map(r => [r.pid, r.blockers.join('、') || '—', ms(r.wait_ms)])} />
      <p className="ops-note">显示等待最久的 8 项，每项最多列出 8 个阻塞进程。锁状态可能在下一次采样前变化。</p>
    </>}
    {tab === 'indexes' && <>
      {indexes && <div className="ops-meta">
        <span>已扫描 {format(indexes.scanned)} / {format(indexes.total)} 个索引</span>
        <span>索引扫描 {format(indexes.index_scans)} 次</span><span>顺序扫描 {format(indexes.seq_scans)} 次</span>
        <span>数据库统计重置于 {time(connections?.stats_reset_at)}</span>
      </div>}
      <h3>未扫描的普通索引{indexes && ' · ' + format(indexes.unused_count) + ' 个待复核'}</h3>
      <Rows title="索引统计" columns={['索引名', '所属表', '占用']} empty="当前没有待复核的索引。"
        rows={indexes?.unused.map(r => [r.index, name(r), bytes(r.bytes)])} />
      <p className="ops-note">按大小列出前 8 个候选，排除主键、唯一和约束等索引。请结合统计周期和低频业务复核，勿仅据此删除。</p>
    </>}
  </section>;
}

export default function Health() {
  const { data, busy, error, request } = useMonitor<Sample>('health');
  const [auto, setAuto] = useState(true);
  useEffect(() => {
    if (!auto || error) return;
    const timer = window.setInterval(() => { if (!document.hidden) void request(undefined, true); }, 30000);
    return () => window.clearInterval(timer);
  }, [auto, error]);
  if (!data) return !error ? <PageLoader /> : <StateBlock kind="error" title="无法读取数据库健康状态"
    description={error} action={<Button onClick={() => void request()}>重试</Button>} />;
  const { storage, disk, connections: c, pool, slow, indexes, locks } = data;
  const sqlite = data.engine === 'sqlite';
  const low = disk && disk.available_bytes / disk.total_bytes < 0.1;
  return <>
    <header className="ops-heading">
      <div><h1>数据库健康</h1><div className="ops-meta">
        <span>{sqlite ? 'SQLite' : 'PostgreSQL'} · 全库</span><span>采样于 {time(data.measured_at)}</span>
      </div></div>
      <div className="ops-actions">
        <label className="ops-toggle"><Switch size="small" checked={auto} onChange={setAuto} aria-label="自动采样" />每 30 秒更新</label>
        <RefreshButton busy={busy} onRefresh={() => request()} />
      </div>
    </header>
    {error && <Alert showIcon type="error" message={error + ' 已暂停刷新，当前为上次采样。'} />}
    {sqlite ? <section className="ops-notices"><h2>主库页容量 · {size(storage?.database_bytes)}</h2>
      <p>仅统计 SQLite 页数与页大小。连接池、数据卷、慢查询、索引与锁等待监控需要 PostgreSQL。</p>
    </section> : <>
      {!c?.full_visibility && <Alert showIcon type="warning" message="无法确认全部会话，活动客户端与慢查询统计不可用。请核对统计权限。" />}
      <section className="ops-board">
        <div className="ops-capacity">
          <h2>物理存储</h2>
          <dl className="ops-measures">
            <div><dt>当前数据库</dt><dd>{size(storage?.database_bytes)}</dd></div>
            <div><dt>用户表及附属存储</dt><dd>{size(storage?.table_bytes)}</dd></div>
            <div><dt>用户表索引</dt><dd>{size(storage?.index_bytes)}</dd></div>
          </dl>
          {storage?.table_bytes == null && <p className="ops-note">容量采样不完整，请检查表锁和统计权限。</p>}
          <div className="ops-between"><h3>数据卷</h3><span>{disk ? time(disk.sampled_at) : '尚无有效采样'}</span></div>
          {disk ? <>
            <div className="ops-distribution" aria-hidden="true"><i data-tier={low ? 'future' : 'hot'}
              style={{ width: disk.used_bytes / disk.total_bytes * 100 + '%' }} /></div>
            <div className="ops-between"><span>已用 {bytes(disk.used_bytes)} / {bytes(disk.total_bytes)}</span>
              <strong className={low ? 'ops-danger' : ''}>可用 {bytes(disk.available_bytes)}{low && ' · 低于 10%'}</strong></div>
          </> : <p className="ops-note">请检查 PostgreSQL 数据卷采样器和最近心跳。</p>}
        </div>
        <div className="ops-job">
          <h2>连接池与数据库连接</h2>
          {pool && <div className="ops-result">
            <div className="ops-between"><strong>已借出 {pool.checked_out} / {pool.capacity}</strong>
              <span>当前应用进程</span></div>
            <p>常驻上限 {pool.size} · 空闲 {pool.idle} · 临时扩容 {pool.overflow}</p>
          </div>}
          {c ? <><div className="ops-between"><h3>本库连接 {format(c.database)}</h3>
            <span>活动客户端 {c.active ?? '—'}</span></div>
            <p>集群连接 {format(c.cluster)} · 配置上限 {format(c.max_connections)}</p>
            <p>连接数包含后台进程，活动客户端包含本次采样。</p></> : <p>数据库连接统计暂不可用。</p>}
        </div>
      </section>
      <dl className="ops-signals">
        <div><dt>当前慢查询</dt><dd className={slow?.count ? 'ops-danger' : ''}>{slow?.count ?? '不可用'}</dd>
          <dt>执行时长 ≥ {ms(data.slow_ms)}</dt></div>
        <div><dt>锁等待</dt><dd className={locks?.count ? 'ops-danger' : ''}>{locks?.count ?? '—'}</dd>
          <dt>{locks?.count ? '最长 ' + ms(locks.waiting[0].wait_ms) : '等待中的锁请求'}</dt></div>
        <div><dt>索引扫描占比</dt><dd>{indexes?.scan_percent == null ? '—' : indexes.scan_percent + '%'}</dd>
          <dt>{indexes ? '索引与顺序扫描共 ' + format(indexes.index_scans + indexes.seq_scans) + ' 次' : '统计不可用'}</dt></div>
      </dl>
      <Details data={data} />
    </>}
  </>;
}
