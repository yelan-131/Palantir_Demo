import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Popconfirm, Segmented, Tooltip } from 'antd';
import { Archive, CircleCheck, CircleHelp, Settings2, TriangleAlert } from 'lucide-react';
import { Icon } from '@/components/Icon';
import PageLoader from '@/components/PageLoader';
import RefreshButton from '@/components/RefreshButton';
import { StateBlock } from '@/components/StateBlock';
import api from '@/services/api';
import { isPlatformAdmin, useAuthStore } from '@/stores/authStore';
import { bytes, format, metrics, notices, problem, states, tiers, time, type Control, type Overview, type Policy } from './model';
import Ledger from './Ledger';
import Health from './Health';
import Diagnostics from './Diagnostics';
import Backups from './Backups';
import Trends, { type Monitoring } from './Trends';
import useMonitor from './useMonitor';
import PolicyEditor from './PolicyEditor';
import './style.css';

const base = '/admin/database-operations';

export default function DatabaseOperations() {
  const account = useAuthStore(state => state.user);
  const key = account?.tenant_id + '-' + account?.id;
  if (!isPlatformAdmin(account)) return <Workspace key={key} tenantId={account?.tenant_id} />;
  return <Platform key={key} />;
}

function Platform() {
  const [tab, setTab] = useState('审计与归档');
  const [hours, setHours] = useState(24);
  const monitor = useMonitor<Monitoring>(`monitor?hours=${hours}`);
  const count = monitor.data?.mode === 'managed' ? monitor.data.active.length : 0;
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) void monitor.request(undefined, true);
    }, 60000);
    return () => window.clearInterval(timer);
  }, [hours]);
  return <div className="ops-page">
    <nav aria-label="数据库运维视图">
      <Segmented value={tab} options={['审计与归档', '数据库健康', '性能诊断', {
        value: '趋势与告警', label: <span>趋势与告警{count > 0 && <b className="ops-danger"> {count}</b>}</span>,
      }, '备份与恢复']} onChange={setTab} />
    </nav>
    {tab === '审计与归档' ? <Workspace tenantId={1} /> : tab === '数据库健康' ? <Health />
      : tab === '性能诊断' ? <Diagnostics />
      : tab === '趋势与告警' ? <Trends {...monitor} hours={hours} setHours={setHours} /> : <Backups />}
  </div>;
}

function Workspace({ tenantId }: { tenantId?: number }) {
  const [data, setData] = useState<Overview>();
  const [draft, setDraft] = useState<Overview>();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const seq = useRef(0);
  const [expanded, setExpanded] = useState(false);
  const [showIssues, setShowIssues] = useState(0);

  const reload = async (statusOnly = false) => {
    const id = ++seq.current;
    if (!statusOnly) setLoading(true);
    try {
      if (statusOnly && data) {
        const state = (await api.get<Control>(base + '/status')).data;
        if (id !== seq.current) return false;
        if (state.policy.tenant_id !== data.tenant_id) throw Error();
        if (state.revision !== data.control.revision || state.mode !== data.control.mode) return await reload();
        if (data.control.pending && !state.pending) setFeedback('');
        setData({ ...data, control: state });
      } else {
        const result = (await api.get<Overview>(base, { timeout: 65000 })).data;
        if (id !== seq.current) return false;
        if (tenantId && result.tenant_id !== tenantId) throw Error();
        setData(result);
      }
      setError('');
      return true;
    } catch {
      if (id === seq.current) setError(statusOnly ? '任务状态更新失败，请刷新后核对。' : '读取运维数据失败，请检查数据库连接和管理权限。');
      return false;
    } finally {
      if (id === seq.current) setLoading(false);
    }
  };
  useEffect(() => {
    void reload();
    return () => { seq.current++; };
  }, []);
  const control = data?.control;
  useEffect(() => {
    if (!control || saving || loading || draft || error || control.mode !== 'managed') return;
    const interval = control.pending || control.worker?.status === 'running' ? 5000 : 30000;
    const timer = window.setInterval(() => { if (!document.hidden) void reload(true); }, interval);
    return () => window.clearInterval(timer);
  }, [data, loading, saving, draft, error]);

  const change = async (action: 'policy' | 'requests' | 'requests/cancel', updates: object) => {
    if (saving || loading || !data) return false;
    const id = ++seq.current;
    setSaving(true);
    setFeedback('');
    try {
      const state = (await api.request<Control>({ url: base + '/' + action,
        method: action === 'policy' ? 'PUT' : 'POST', data: updates })).data;
      if (id !== seq.current || state.policy.tenant_id !== data.tenant_id) return false;
      if (action !== 'policy') setData({ ...data, control: state });
      setError('');
      setFeedback(action === 'policy' ? '策略已保存，维护进程将在下次执行时读取。'
        : action === 'requests' ? '归档请求已提交，请查看任务状态。' : '已撤回待处理请求。');
      if (action === 'policy') await reload();
      return true;
    } catch (e) {
      if (id === seq.current) {
        const status = (e as { response?: { status: number } }).response?.status;
        setError(status === 409 ? '策略或任务状态已变化，请刷新后重试。' : '无法确认操作结果，请刷新后核对策略与任务状态。');
      }
      return false;
    } finally {
      setSaving(false);
    }
  };
  if (!data) return loading ? <PageLoader /> : <StateBlock kind="error" title="无法加载数据库运维中心"
    description={error} action={<Button onClick={() => void reload()}>重试</Button>} />;

  const { inventory: inv, control: c } = data;
  const { policy, worker } = c;
  const stats = metrics(data);
  const alerts = notices(data);
  const managed = c.mode === 'managed';
  const running = worker?.status === 'running';
  const failedMonths = Object.values(worker?.months ?? {}).some(problem);
  const preview = !managed;
  const pending = c.pending && !running;
  const title = running ? (c.online ? '运行中' : '执行状态待确认') : pending ? '等待处理' : preview ? '预览模式'
    : !worker ? '暂无回执' : states[worker.status];
  const unavailable = !managed || !policy.enabled || !c.online || running || Boolean(c.pending);
  const disabled = loading || saving || Boolean(error);
  const taskMessage = !managed ? '接入维护进程后可提交任务' : !c.online ? '请先检查维护进程心跳'
    : !policy.enabled ? '请先在保留策略中开启自动归档' : running ? '本轮尚未结束' : '';
  const hasStats = Boolean(worker && (Object.keys(worker.months).length || !['failed', 'running', 'blocked'].includes(worker.status)));
  return <div className="ops-page">
    <header className="ops-heading">
      <div>
        <h1>数据库运维中心</h1>
        <div className="ops-meta"><span>{inv.engine === 'postgresql' ? 'PostgreSQL' : 'SQLite'}
          {inv.layout === 'domains' ? ' · 分域' : inv.layout === 'public' ? ' · public' : ''}</span>
          <span>租户 {data.tenant_id}</span><span>统计于 {time(data.measured_at)}</span></div>
      </div>
      <div className="ops-actions">
        <RefreshButton busy={loading} disabled={saving} onRefresh={() => { setFeedback(''); return reload(); }} />
        <Button icon={<Icon icon={Settings2} />} onClick={() => setDraft(data)}
          disabled={disabled || Boolean(c.pending) || running}>{preview ? '预览策略' : '编辑策略'}</Button>
      </div>
    </header>
    {error && <Alert showIcon type="error" message={error + ' 当前显示上次读取的结果。'}
      action={<Button size="small" loading={loading} onClick={() => void reload()}>重试</Button>} />}
    {!error && feedback && <Alert showIcon closable message={feedback} type="success" afterClose={() => setFeedback('')} />}
    <section className="ops-board">
      <div className="ops-capacity">
        <h2>存储容量 <Tooltip title="在线容量仅统计本租户的审计变更前后正文及三类配置版本原文，不含索引、附件和物理开销。">
          <button className="ops-help" aria-label="容量统计口径"><Icon icon={CircleHelp} /></button></Tooltip></h2>
        <dl className="ops-measures">
          <div><dt>审计正文</dt><dd>{bytes(inv.audit_bytes)}</dd><dt>{format(inv.audit_count)} 条事件</dt></div>
          <div><dt>历史版本正文</dt><dd>{bytes(stats.versionBytes)}</dd><dt>{format(stats.versions)} 个版本</dt></div>
          <div><dt>加密冷副本</dt><dd>{hasStats ? bytes(stats.coldBytes) : '—'}</dd>
            <dt>{hasStats ? format(stats.copies) + ' 份副本' : '暂无容量回执'}</dt></div>
        </dl>
        <div className="ops-between"><h3>审计事件分布{preview && ' · 预览'}</h3><span>已归月 {format(stats.assigned)} 条</span></div>
        <div className="ops-distribution" aria-hidden="true">
          {stats.distribution.map(row => row.count > 0 && <i key={row.tier} data-tier={row.tier}
            style={{ width: row.count / stats.assigned * 100 + '%' }} />)}
        </div>
        <div className="ops-legend">
          {stats.distribution.map(row => (row.tier !== 'future' || row.count > 0) && <div key={row.tier}>
            <span className="ops-tier"><i data-tier={row.tier} />{tiers[row.tier]}</span>
            <b>{format(row.count)} 条</b><span>{bytes(row.size)}</span>
          </div>)}
        </div>
      </div>
      <div className="ops-job">
        <div className="ops-between"><h2>归档任务</h2>
          <span className={c.online ? 'ops-ok' : ''}>{managed ? (c.online ? '进程在线' : '心跳未确认') : '未接入'}</span></div>
        <div className="ops-between ops-result">
          <div><strong>{title}</strong><p>{pending ? '提交于 ' + time(c.pending?.requested_at) :
            running ? '开始于 ' + time(worker?.started_at) :
            worker ? '最近结束 ' + time(worker.finished_at) : '尚无可用的任务记录'}</p></div>
          {pending ? <Popconfirm key={c.pending?.id} title="撤回尚未执行的请求？" onConfirm={() => void change('requests/cancel',
            { revision: c.revision, request_id: c.pending?.id })}>
            <Button disabled={disabled}>撤回请求</Button></Popconfirm>
            : <Popconfirm key={c.revision} title="按当前策略执行一轮归档与核验？" disabled={disabled || unavailable}
              description="保留在线数据及原有副本。" onConfirm={() => void change('requests', { revision: c.revision })}>
              <Tooltip title={taskMessage}><span><Button type="primary" loading={saving}
                icon={<Icon icon={Archive} />} disabled={disabled || unavailable}>执行一轮</Button></span></Tooltip>
            </Popconfirm>}
        </div>
        <div className="ops-between"><h3>保留策略</h3>
          <span>{preview ? '示例策略' : policy.enabled ? '自动归档已开启' : '自动归档已关闭'}</span></div>
        <p>热数据保留当月及前 {policy.hot_months} 个月，超过 {policy.review_after_months} 个月复核。每批最多 {policy.batch_months} 个月。</p>
        <p>{worker ? '每轮间隔 ' + worker.interval_hours + ' 小时 · 上次心跳 ' + time(worker.heartbeat_at) :
          '维护进程独立运行，在线数据不会自动清理。'}</p>
        {hasStats && <p>符合冷副本条件的 {stats.eligible} 个月中，已有 {stats.covered} 个月登记副本。</p>}
      </div>
    </section>
    <section className="ops-notices" aria-label="异常与提醒">
      <div className="ops-between">
        <h2><Icon icon={alerts.length ? TriangleAlert : CircleCheck} />
          异常与提醒{alerts.length ? '（' + alerts.length + '）' : ''}</h2>
        <div className="ops-actions">
          {failedMonths && <button className="ops-link" onClick={() => setShowIssues(n => n + 1)}>查看异常月份</button>}
          {alerts.length > 1 && <button className="ops-link" aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}>{expanded ? '收起' : '全部展开'}</button>}
        </div>
      </div>
      {alerts.length ? (expanded ? alerts : alerts.slice(0, 1)).map(text => <p key={text}>{text}</p>)
        : <p>{preview ? '在线盘点未发现异常。当前仅按示例策略预览，无法确认归档状态。' : '本次盘点未发现需要处理的异常。'}</p>}
    </section>
    <Ledger data={data} showIssues={showIssues} />
    {draft && <PolicyEditor data={draft} busy={saving} onClose={() => setDraft(undefined)}
      onSave={(p: Policy, revision: string) => change('policy', { ...p, revision })} />}
  </div>;
}
