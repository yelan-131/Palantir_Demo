import { useEffect, useState } from 'react';
import { Alert, Button, Input, Modal, Table, Tabs } from 'antd';
import { DatabaseBackup } from 'lucide-react';
import { Icon } from '@/components/Icon';
import RefreshButton from '@/components/RefreshButton';
import PageLoader from '@/components/PageLoader';
import { StateBlock } from '@/components/StateBlock';
import { bytes, format, time } from './model';
import useMonitor from './useMonitor';
import BackupPlan, { PlanSummary, type Schedule } from './BackupPlan';

const labels = { create: '新建备份', verify: '校验', drill: '恢复演练', restore: '恢复到新库',
  replicate: '异地复制', fetch: '取回本地', catalog: '刷新异地目录' };
const outcomes = { running: '执行中', ok: '已完成', expired: '已失效', failed: '失败', interrupted: '执行中断', partial: '部分完成' };
type Action = keyof typeof labels;
type Target = { id: string; created_at?: string };
type Copy = Target & { created_at: string; size: number };
type Job = {
  id: string; backup_id: string; action: Action; status: keyof typeof outcomes; database: string | null;
  scheduled: boolean; pruned: number; replicated: boolean; local_ready: boolean;
  tables: number | null; started_at: string; finished_at: string | null;
};
interface BackupsState {
  mode: 'disabled' | 'unavailable' | 'managed'; online: boolean;
  pending: { action: Action; requested_at: string } | null;
  report: Schedule & { heartbeat_at: string; total: number; total_bytes: number; copies: Copy[];
    history: Job[]; remote_copies: Copy[] } | null;
}
const detail = {
  catalog: '读取异地仓库最近 100 份备份的目录信息。目录记录不代表文件已通过完整性校验。',
  replicate: '将本地密文复制到已配置的异地仓库，完整读回并比对。已有同名文件不会被覆盖。',
  fetch: '下载密文并校验完整性，验证通过后加入本地备份列表。随后可单独进行恢复演练。',
  create: '创建当前 PostgreSQL 数据库的加密逻辑备份，覆盖所有租户。附件、外部存储和集群角色需另行备份。',
  verify: '读取完整密文，校验认证信息和归档目录。校验通过后仍建议进行恢复演练。',
  drill: '在隔离服务器新建临时库，恢复后检查用户表数量，随后清理本次临时库。演练会占用额外磁盘空间。',
  restore: '在隔离服务器创建并保留一份完整数据库，供人工验收。请先确认磁盘空间充足。此操作不会替换在线库或切换业务连接。',
};

function result(job: Job) {
  if (job.status === 'partial') return job.local_ready ? '本地备份完成，后续处理异常' : '目录更新异常';
  if (job.status !== 'ok') return outcomes[job.status];
  if (job.action === 'replicate') return '已复制并核验';
  if (job.action === 'fetch') return '已取回并核验';
  if (job.action === 'catalog') return '目录已更新';
  if (job.action === 'verify') return '校验通过';
  if (job.action === 'create') return (job.replicated ? '已创建并复制' : '已创建')
    + (job.pruned ? ' · 已清理 ' + job.pruned + ' 份' : '');
  return (job.action === 'drill' ? '演练通过' : '已恢复') + ' · ' + job.tables + ' 张表';
}

export default function Backups() {
  const { data, busy, error, request } = useMonitor<BackupsState>('backups');
  const [selection, setSelection] = useState<{ action: Action; copy?: Target; revision: string }>();
  const [older, setOlder] = useState('');
  const [editor, edit] = useState<Schedule>();
  const [remoteId, setRemoteId] = useState('');
  const [tab, setTab] = useState('copies');
  const report = data?.report;
  const latest = report?.history[0];
  const running = latest?.status === 'running';
  const pending = data?.pending;
  const blocked = !data?.online || !report || busy || !!pending || running || !!error;
  useEffect(() => {
    if (data?.mode !== 'managed' || busy || selection || editor || error) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) void request(undefined, true);
    }, pending || running ? 3000 : 15000);
    return () => window.clearInterval(timer);
  }, [data, busy, selection, editor, error]);

  if (!data) return !error ? <PageLoader /> : <StateBlock kind="error" title="无法读取备份状态"
    description={error} action={<Button onClick={() => void request()}>重试</Button>} />;

  function choose(action: Action, copy?: Target) {
    if (report && !blocked) setSelection({ action, copy, revision: report.revision });
  }
  function actions(copy: Target) {
    const disabled = blocked || !/^[0-9a-f]{32}$/.test(copy.id);
    return <div className="ops-row-actions">
      {report?.remote_enabled && <Button disabled={disabled} size="small" onClick={() => choose('replicate', copy)}>异地复制</Button>}
      {(['verify', 'drill', 'restore'] as const).map(action =>
        <Button key={action} disabled={disabled} size="small" onClick={() => choose(action, copy)}>{labels[action]}</Button>)}
    </div>;
  }
  async function confirm() {
    if (blocked || !selection) return;
    const ok = await request({ action: selection.action, backup_id: selection.copy?.id, revision: selection.revision });
    setSelection(undefined);
    if (ok && selection.action !== 'catalog') setTab('history');
  }
  const managed = data.mode === 'managed';
  const failed = latest && !running && latest.status !== 'ok';
  return <>
    <header className="ops-heading">
      <div><h1>备份与恢复</h1><div className="ops-meta">
        <span>PostgreSQL · 全库逻辑备份</span>
        {managed && <span>{data.online ? '进程在线' : '心跳未确认'} · 上次心跳 {time(report?.heartbeat_at)}</span>}
      </div></div>
      <div className="ops-actions">
        <RefreshButton busy={busy} disabled={!!selection} onRefresh={() => request()} />
        {report?.automation && <Button disabled={blocked} onClick={() => edit(report)}>备份计划</Button>}
        <Button type="primary" icon={<Icon icon={DatabaseBackup} />} disabled={blocked} onClick={() => choose('create')}>新建备份</Button>
      </div>
    </header>
    {error && <Alert type="error" showIcon message={error + ' 当前显示上次状态。'} />}
    {!managed ? <section className="ops-notices">
      <StateBlock kind={data.mode === 'disabled' ? 'empty' : 'error'}
        title={data.mode === 'disabled' ? '尚未接入备份服务' : '备份控制目录不可用'}
        description={data.mode === 'disabled' ? '请配置 PostgreSQL 备份进程、独立密钥和隔离恢复服务器。'
          : '请核对控制卷、访问权限和回执格式，修复后刷新。'} />
    </section> : <>
      {!data.online && <Alert type="warning" showIcon message="备份进程离线或尚未就绪。请先检查进程并核对上次任务结果。" />}
      {report?.remote_error && <Alert showIcon type="error" message="异地操作异常，请核对仓库及权限，并重试失败的复制或取回任务。" />}
      {report?.prune_error && <Alert showIcon type="warning" message="保留策略上次执行异常，请核对本地空间和异地副本。" />}
      <section className="ops-board">
        <div className="ops-capacity">
          <h2>加密备份</h2>
          <dl className="ops-measures">
            <div><dt>备份份数</dt><dd>{report ? format(report.total) : '—'}</dd></div>
            <div><dt>合计占用</dt><dd>{report ? bytes(report.total_bytes) : '—'}</dd></div>
            <div><dt>最近一份</dt><dd>{report?.copies.length ? bytes(report.copies[0].size) : '—'}</dd></div>
          </dl>
          <p className="ops-note">包含所有租户的数据库内容。附件、外部存储及集群角色需单独备份。</p>
        </div>
        <div className="ops-job"><h2>{pending || running ? '当前任务' : '最近任务'}</h2>
          <div className="ops-result" role="status">
            <strong className={failed && !pending ? 'ops-danger' : ''}>
              {pending ? labels[pending.action] + ' · 等待处理' : latest ? labels[latest.action] + ' · ' + result(latest) : '暂无任务'}
            </strong>
            <p>{pending ? '提交于 ' + time(pending.requested_at) : latest
              ? (running ? '开始于 ' + time(latest.started_at) : '结束于 ' + time(latest.finished_at)) : '新建备份后可进行校验和演练。'}</p>
          </div>
          <p>{failed && !pending ? '请检查备份文件、密钥、磁盘和隔离服务器，核对是否遗留新库。'
            : '恢复只写入独立服务器的新库，线上连接保持不变。'}</p>
        </div>
      </section>
      {report?.automation && <PlanSummary report={report} />}
      <section className="ops-ledger ops-monitor">
        <Tabs activeKey={tab} onChange={setTab} items={[
          { key: 'copies', label: '备份列表' }, { key: 'remote', label: '异地容灾' }, { key: 'history', label: '任务记录' },
        ]} />
        {tab === 'remote' ? !report?.remote_enabled ? <StateBlock compact kind="empty" title="尚未接入异地仓库"
          description="请为备份进程接入独立的 S3 兼容存储。凭据仅保存在部署环境。" /> : <>
          <div className="ops-between">
            <span>上次读取 {time(report.catalog_at)}</span>
            <Button disabled={blocked} onClick={() => choose('catalog')}>刷新异地目录</Button>
          </div>
          <div className="ops-older">
            <label htmlFor="ops-remote-id">按备份编号取回</label>
            <Input id="ops-remote-id" placeholder="输入完整的 32 位备份编号" value={remoteId} autoComplete="off"
              status={remoteId && !/^[0-9a-f]{32}$/.test(remoteId) ? 'error' : undefined}
              onChange={e => setRemoteId(e.target.value.trim().toLowerCase())} />
            <Button disabled={blocked || !/^[0-9a-f]{32}$/.test(remoteId) || report.copies.some(c => c.id === remoteId)}
              onClick={() => choose('fetch', { id: remoteId })}>取回本地</Button>
          </div>
          <Table<Copy> className="ops-copy-list" rowKey="id" size="small" dataSource={report.remote_copies} scroll={{ x: 720 }}
            pagination={{ pageSize: 8, hideOnSinglePage: true, showSizeChanger: false }}
            locale={{ emptyText: <StateBlock compact kind="empty" title={report.catalog_at ? '暂无异地备份' : '请先刷新异地目录'} /> }}
            columns={[
              { title: '异地写入时间', width: 174, render: (_, r) => time(r.created_at) },
              { title: '备份编号', dataIndex: 'id', render: id => <span className="ops-id">{id}</span> },
              { title: '大小', width: 110, align: 'right', render: (_, r) => bytes(r.size) },
              { title: '操作', width: 128, render: (_, r) => report.copies.some(c => c.id === r.id) ? '本地已有副本'
                : <Button size="small" disabled={blocked} onClick={() => choose('fetch', r)}>取回本地</Button> },
            ]} />
          <p className="ops-note">列出最近 100 份异地对象。取回时会验证编号、密文和归档目录。完成后请在备份列表中发起恢复演练。</p>
        </> : tab === 'copies' ? <>
          {report && report.total > report.copies.length && <div className="ops-older">
            <label htmlFor="ops-older-id">按编号操作更早的备份</label>
            <Input id="ops-older-id" placeholder="输入完整的 32 位备份编号" value={older} autoComplete="off"
              status={older && !/^[0-9a-f]{32}$/.test(older) ? 'error' : undefined}
              onChange={event => setOlder(event.target.value.trim().toLowerCase())} />
            {actions({ id: older })}
          </div>}
          <Table<Copy> className="ops-copy-list" rowKey="id" size="small" dataSource={report?.copies ?? []} scroll={{ x: 800 }}
            pagination={{ pageSize: 8, hideOnSinglePage: true, showSizeChanger: false }}
            locale={{ emptyText: <StateBlock kind="empty" compact title={report ? '暂无备份' : '等待备份目录回执'} /> }}
            columns={[
              { title: '生成时间', render: (_, r) => time(r.created_at), width: 174 },
              { title: '备份编号', dataIndex: 'id', render: id => <span className="ops-id">{id}</span> },
              { title: '大小', align: 'right', width: 110, render: (_, r) => bytes(r.size) },
              { title: '操作', width: report?.remote_enabled ? 340 : 268, render: (_, r) => actions(r) },
            ]} />
          <p className="ops-note">列出最近 100 份密文。校验用于检查文件完整性，恢复演练会试建数据库并清理演练库。</p>
        </> : <>
          <Table<Job> className="ops-job-list" rowKey="id" size="small" dataSource={report?.history ?? []} scroll={{ x: 900 }}
            pagination={{ pageSize: 8, hideOnSinglePage: true, showSizeChanger: false }}
            locale={{ emptyText: <StateBlock kind="empty" compact title={pending ? '等待进程领取任务' : '暂无任务记录'} /> }}
            columns={[
              { title: '任务', width: 112, render: (_, r) => r.scheduled ? '定时备份' : labels[r.action] },
              { title: '备份编号', width: 190, render: (_, r) => <span className="ops-id">{r.action === 'catalog' ? '—' : r.backup_id}</span> },
              { title: '开始时间', width: 165, render: (_, r) => <><span className="ops-small-label">开始 </span>{time(r.started_at)}</> },
              { title: '结束时间', width: 165, render: (_, r) => <><span className="ops-small-label">结束 </span>{time(r.finished_at)}</> },
              { title: '结果与保留库名', render: (_, r) => <div className="ops-id">{result(r)}{r.database && <div>{r.database}</div>}</div> },
            ]} />
          <p className="ops-note">保留最近 40 条执行记录。已完成的恢复仍需核对数据、权限与业务可用性。</p>
        </>}
      </section>
    </>}
    {editor && <BackupPlan initial={editor} busy={busy} onClose={() => edit(undefined)} onSave={async plan => {
      const ok = await request(plan, false, true);
      if (ok) edit(undefined);
      return ok;
    }} />}
    {selection && <Modal open title={labels[selection.action]} okText={'确认' + labels[selection.action]} cancelText="取消"
      confirmLoading={busy} okButtonProps={{ disabled: blocked }} closable={!busy} maskClosable={false}
      onCancel={() => { if (!busy) setSelection(undefined); }} onOk={() => void confirm()}>
      <p>{detail[selection.action]}</p>
      {selection.copy && <p className="ops-id">备份编号 {selection.copy.id}
        {selection.copy.created_at ? ' · ' + time(selection.copy.created_at) : ' · 进程会先核对文件是否存在并验证其完整性。'}</p>}
    </Modal>}
  </>;
}
