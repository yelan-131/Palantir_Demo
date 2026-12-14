import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Flex, Form, Input, Modal, Popconfirm, Select, Space, Switch, Table, Tag, Typography, message } from 'antd';
import { ChevronDown, Clock3 } from 'lucide-react';
import { Icon } from '@/components/Icon';
import { DeleteOutlined, EditOutlined, PlusOutlined, SearchOutlined } from '@/components/Icon/ant';
import OverlayHeading from '@/components/OverlayHeading';
import PageLoader from '@/components/PageLoader';
import RefreshButton from '@/components/RefreshButton';
import { useEditorExit } from '@/hooks/useEditorExit';
import { useListMemory } from '@/hooks/useListMemory';
import { deferEffect } from '@/utils/deferEffect';
import { canKeepPreviousResult, currentResult, type QueryResult } from '@/utils/refresh';
import { StateBlock } from '@/components/StateBlock';
import type { ColumnsType } from 'antd/es/table';
import { createScheduledJob, deleteScheduledJob, listScheduledJobs, triggerJob, updateScheduledJob } from '@/services/api';
import { useAuthStore } from '../../stores/authStore';
import './style.css';

interface ScheduledJob {
  id: number;
  name: string;
  cron: string;
  job_type: string;
  config?: Record<string, unknown> | string | null;
  is_active: boolean;
  last_run?: string | null;
}

interface JobForm {
  name: string;
  cron: string;
  job_type: string;
  config: string;
  is_active: boolean;
}

const jobTypes = [
  { value: 'report', label: '报表' },
  { value: 'sync', label: '同步' },
  { value: 'cleanup', label: '清理' },
];
const typeLabel = (type: string) => jobTypes.find((item) => item.value === type)?.label || type;

function errorText(error: unknown, fallback: string): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === 'string' ? `${fallback}：${detail}` : fallback;
}

function parseConfig(value?: string): Record<string, unknown> | null {
  if (!value?.trim()) return null;
  const parsed: unknown = JSON.parse(value);
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('配置必须是 JSON 对象');
  return parsed as Record<string, unknown>;
}

interface JobEditorProps {
  job: ScheduledJob | null;
  blocked: string;
  onInvalidated: () => void;
  onSaved: (fallback: boolean) => void;
  onClosed: () => void;
}

function JobEditor({ job, blocked: listBlock, onInvalidated, onSaved, onClosed }: JobEditorProps) {
  const [form] = Form.useForm<JobForm>();
  const [initial] = useState<JobForm>(() => ({
    name: job?.name || '',
    cron: job?.cron ?? '0 8 * * *',
    job_type: job?.job_type || 'report',
    config: job?.config ? (typeof job.config === 'string' ? job.config : JSON.stringify(job.config, null, 2)) : '',
    is_active: job?.is_active ?? true,
  }));
  const [open, setOpen] = useState(true);
  const [dirty, setDirty] = useState(false);
  const [advanced, setAdvanced] = useState(Boolean(initial.config));
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [invalidated, setInvalidated] = useState('');
  const blocked = invalidated || listBlock;
  const writeLocked = useRef(false);
  const { requestClose, confirming, discardDialog } = useEditorExit({
    open, dirty, busy: saving, onDiscard: () => setOpen(false),
  });

  const save = async (values: JobForm) => {
    if (!open || writeLocked.current || confirming || blocked) return;
    writeLocked.current = true;
    setSaving(true);
    setSaveError('');
    try {
      const payload = { ...values, name: values.name.trim(), cron: values.cron.trim(), config: parseConfig(values.config) };
      const response = job ? await updateScheduledJob(job.id, payload) : await createScheduledJob(payload);
      setOpen(false);
      onSaved(response.data?.source === 'fallback');
    } catch (error) {
      setSaving(false);
      const status = (error as { response?: { status?: number } })?.response?.status;
      if (status && [401, 403, 404, 409, 410, 412].includes(status)) {
        // A successful list reload cannot make the rejected form safe to submit again.
        const reason = status === 401 || status === 403 ? '当前账号没有保存权限'
          : status === 404 || status === 410 ? '任务已不存在' : '任务配置发生冲突';
        setInvalidated(`${reason}。已保留输入，请取消后查看刷新结果，按最新状态重新操作。`);
        onInvalidated();
      } else {
        writeLocked.current = false;
        setSaveError(errorText(error, '保存任务失败，请重试'));
      }
    }
  };

  return <>
    <Modal
      title={<OverlayHeading icon={Clock3} title={job ? '编辑任务' : '新建任务'} context={job?.name || '日常任务'} />}
      open={open} width={560} centered
      afterOpenChange={visible => { if (visible && !confirming) form.focusField('name'); }}
      afterClose={onClosed} onCancel={requestClose} onOk={form.submit}
      confirmLoading={saving} okText="保存配置" cancelText="取消"
      okButtonProps={{ disabled: Boolean(blocked) || confirming }}
      cancelButtonProps={{ disabled: saving || confirming }}
      keyboard={!saving && !confirming} maskClosable={!saving && !confirming} closable={{ disabled: saving || confirming }}
      footer={buttons => <>{(blocked || saveError) && <Alert type={blocked ? 'warning' : 'error'} showIcon className="scheduler-save-error" message={blocked || saveError} />}{buttons}</>}
    >
      <Form<JobForm> form={form} name="scheduled-job" layout="vertical" disabled={saving || Boolean(blocked)} initialValues={initial}
        onValuesChange={(_, values) => {
          setDirty((Object.keys(initial) as (keyof JobForm)[]).some(key => initial[key] !== values[key]));
          setSaveError('');
        }}
        onFinish={save}
        onFinishFailed={({ errorFields }) => {
          if (errorFields.some(field => field.name[0] === 'config')) setAdvanced(true);
          const first = errorFields[0];
          if (!first) return;
          setSaveError(first.errors[0]);
          requestAnimationFrame(() => form.scrollToField(first.name, { block: 'nearest', focus: true }));
        }}
      >
        <Form.Item name="name" label="任务名称" rules={[{ required: true, whitespace: true, message: '请输入任务名称' }]}><Input placeholder="例如：每日生产报告" /></Form.Item>
        <Form.Item name="job_type" label="任务类型" rules={[{ required: true, message: '请选择任务类型' }]}><Select options={jobTypes} /></Form.Item>
        <Form.Item name="cron" label="Cron 表达式" extra="例如：0 8 * * *（每天 08:00）。实际执行时间及调度由后端决定。" rules={[{ required: true, whitespace: true, message: '请输入 Cron 表达式' }]}><Input placeholder="0 8 * * *" /></Form.Item>
        <Form.Item name="is_active" label="启用状态" valuePropName="checked"><Switch checkedChildren="启用" unCheckedChildren="暂停" /></Form.Item>
        <Button type="text" className="scheduler-advanced-toggle" disabled={saving} aria-expanded={advanced} aria-controls="scheduler-advanced"
          icon={<Icon icon={ChevronDown} size={16} />} onClick={() => setAdvanced(!advanced)}>高级配置（JSON）</Button>
        <div id="scheduler-advanced" hidden={!advanced}>
          <Form.Item name="config" label="任务配置（JSON 对象，可选）" rules={[{ validator: async (_, value: string) => {
            try { parseConfig(value); } catch { throw new Error('请输入合法的 JSON 对象，例如 {"report_type":"daily_production"}'); }
          } }]}>
            <Input.TextArea rows={5} placeholder={'{\n  "report_type": "daily_production"\n}'} className="ui-mono" />
          </Form.Item>
        </div>
      </Form>
    </Modal>
    {discardDialog}
  </>;
}

export default function Scheduler() {
  const [messageApi, messageContext] = message.useMessage();
  const user = useAuthStore(state => state.user);
  const scope = JSON.stringify([user?.tenant_id, user?.id, user?.is_admin, user?.roles]);
  const activeScope = useRef(scope);
  const [result, setResult] = useState<QueryResult<{ jobs: ScheduledJob[]; fallback: boolean }>>();
  const current = currentResult(result, scope);
  const jobs = current?.jobs ?? null;
  const [loading, setLoading] = useState(true);
  const requestId = useRef(0);
  const [loadError, setLoadError] = useState('');
  const [query, setQuery] = useListMemory('scheduler-query', '');
  const [status, setStatus] = useListMemory('scheduler-status', 'all');
  const [page, setPage] = useListMemory('scheduler-page', 1);
  const [editor, setEditor] = useState<{ scope: string; job: ScheduledJob | null } | null>(null);
  const [pending, setPending] = useState<number[]>([]);

  const reload = useCallback(async () => {
    if (activeScope.current !== scope) return;
    const request = ++requestId.current;
    setLoading(true);
    try {
      const response = await listScheduledJobs();
      if (request !== requestId.current) return;
      setResult({ key: scope, value: {
        jobs: Array.isArray(response.data?.data) ? response.data.data : [],
        fallback: response.data?.source === 'fallback',
      } });
      setLoadError('');
      return true;
    } catch (error) {
      if (request !== requestId.current) return;
      if (!canKeepPreviousResult(error)) setResult(undefined);
      setLoadError(errorText(error, '任务列表加载失败'));
    } finally {
      if (request === requestId.current) setLoading(false);
    }
  }, [scope]);

  useEffect(() => {
    activeScope.current = scope;
    setEditor(null);
    setPending([]);
    setResult(undefined);
    setLoadError('');
    const cancel = deferEffect(() => { void reload(); });
    return () => {
      activeScope.current = '';
      requestId.current += 1;
      cancel();
    };
  }, [reload, scope]);

  const listLocked = loading || !jobs || Boolean(loadError);
  const rowLocked = (job: ScheduledJob) => listLocked || pending.includes(job.id) || !jobs?.includes(job);
  const openEditor = (job: ScheduledJob | null) => {
    if (scope !== activeScope.current || listLocked || (job && rowLocked(job))) return;
    setEditor({ scope, job });
  };
  const editing = editor?.job;
  const latest = editing && jobs?.find(job => job.id === editing.id);
  const editorBlocked = loading ? '正在刷新任务列表，请稍候。'
    : listLocked ? '无法确认最新任务和操作权限，请取消后刷新列表。'
    : editing && (!latest || pending.includes(editing.id) || editing.name !== latest.name || editing.cron !== latest.cron
        || editing.job_type !== latest.job_type || editing.is_active !== latest.is_active
        || JSON.stringify(editing.config) !== JSON.stringify(latest.config))
      ? '任务已变化或正在更新，请取消后重新打开。' : '';

  const runAction = async (job: ScheduledJob, action: 'toggle' | 'trigger' | 'delete') => {
    if (scope !== activeScope.current || rowLocked(job)) return;
    setPending((previous) => [...previous, job.id]);
    try {
      if (action === 'toggle') {
        await updateScheduledJob(job.id, { is_active: !job.is_active });
        messageApi.success(job.is_active ? '任务已设为暂停' : '任务已设为启用');
      } else if (action === 'trigger') {
        await triggerJob(job.id);
        messageApi.info('已记录手动触发日志，未执行实际任务。');
      } else {
        await deleteScheduledJob(job.id);
        messageApi.success('任务已删除');
      }
      await reload();
    } catch (error) {
      messageApi.error(errorText(error, '操作失败，请重试'));
    } finally {
      if (scope === activeScope.current) setPending((previous) => previous.filter((id) => id !== job.id));
    }
  };

  const columns: ColumnsType<ScheduledJob> = [
    { title: '任务名称', dataIndex: 'name', className: 'scheduler-name', render: (name: string) => <Typography.Text strong>{name}</Typography.Text> },
    { title: '状态', dataIndex: 'is_active', width: 80, className: 'scheduler-status', render: (active: boolean) => <Tag color={active ? 'success' : 'default'}>{active ? '启用' : '暂停'}</Tag> },
    { title: '类型', dataIndex: 'job_type', width: 76, className: 'scheduler-type', render: typeLabel },
    { title: 'Cron 表达式', dataIndex: 'cron', width: 144, className: 'scheduler-cron', render: (cron: string) => <Typography.Text code>{cron}</Typography.Text> },
    { title: '最近记录时间', dataIndex: 'last_run', width: 184, className: 'scheduler-last-run', render: (value?: string | null) =>
      <Typography.Text type="secondary">{value ? <><span>最近记录 </span>{value.replace('T', ' ')}</> : '暂无记录'}</Typography.Text> },
    {
      title: '操作', key: 'actions', width: 304, className: 'scheduler-actions',
      render: (_, job) => (
        <Flex wrap gap={2}>
          <Button type="text" size="small" icon={<EditOutlined />} disabled={rowLocked(job)} onClick={() => openEditor(job)}>编辑</Button>
          <Button type="text" size="small" disabled={rowLocked(job)} onClick={() => void runAction(job, 'toggle')}>{job.is_active ? '暂停' : '启用'}</Button>
          <Popconfirm disabled={rowLocked(job)} title="记录一次手动触发？" description="当前后端仅写入触发日志，不执行实际任务。" onConfirm={() => runAction(job, 'trigger')} okText="记录触发" cancelText="取消">
            <Button type="text" size="small" disabled={rowLocked(job)}>记录触发</Button>
          </Popconfirm>
          <Popconfirm disabled={rowLocked(job)} title={`删除任务「${job.name}」？`} description="删除后无法恢复。" onConfirm={() => runAction(job, 'delete')} okText="删除" cancelText="取消" okButtonProps={{ danger: true }}>
            <Button type="text" size="small" danger icon={<DeleteOutlined />} disabled={rowLocked(job)}>删除</Button>
          </Popconfirm>
        </Flex>
      ),
    },
  ];

  const visibleJobs = (jobs ?? []).filter((job) => (
    (status === 'all' || job.is_active === (status === 'active'))
    && `${job.name} ${job.cron} ${typeLabel(job.job_type)}`.toLowerCase().includes(query.trim().toLowerCase())
  ));
  const filtered = query.trim() !== '' || status !== 'all';
  const retry = <Button disabled={loading} onClick={() => void reload()}>重试</Button>;
  const emptyText = jobs === null
    ? loadError
      ? <StateBlock kind="error" title={loadError} action={retry} />
      : <PageLoader />
    : filtered
      ? <StateBlock kind="no-match" title="没有符合条件的任务" action={<Button onClick={() => { setQuery(''); setStatus('all'); setPage(1); }}>清除筛选</Button>} />
      : <StateBlock kind="empty" title="暂无任务" description="新建任务后，可在这里查看和调整运行配置。" />;

  return (
    <div className="scheduler-page">
      {messageContext}
      <Flex wrap justify="space-between" align="center" gap={8}>
        <Typography.Text type="secondary">配置报表、同步与清理任务。</Typography.Text>
        <Space>
          <RefreshButton busy={loading} onRefresh={reload} aria-label="刷新日常任务" />
          <Button type="primary" icon={<PlusOutlined />} disabled={listLocked} onClick={() => openEditor(null)}>新建任务</Button>
        </Space>
      </Flex>
      {current?.fallback && <Alert type="warning" showIcon message="后端数据库不可用，正在使用临时回退数据。修改可能在服务重启后丢失。" />}
      {loadError && jobs !== null && <Alert type="warning" showIcon message={loadError} description="仍显示上次加载的任务列表，刷新成功后可编辑。" action={retry} />}
      <Flex wrap align="center" gap={8}>
        <Input prefix={<SearchOutlined />} placeholder="搜索任务、类型或 Cron" aria-label="搜索日常任务" allowClear value={query} onChange={(event) => { setQuery(event.target.value); setPage(1); }} style={{ width: 'min(280px, 100%)' }} />
        <Select aria-label="任务状态筛选" value={status} onChange={value => { setStatus(value); setPage(1); }} style={{ width: 130 }} options={[{ value: 'all', label: '全部状态' }, { value: 'active', label: '启用' }, { value: 'paused', label: '暂停' }]} />
        <Typography.Text type="secondary" role="status">{jobs !== null ? `共 ${visibleJobs.length} 项` : ''}</Typography.Text>
      </Flex>
      <Table rowKey="id" columns={columns} dataSource={visibleJobs} aria-busy={loading} tableLayout="fixed"
        pagination={{ current: Math.min(page, Math.ceil(visibleJobs.length / 10) || 1), onChange: setPage, pageSize: 10, showSizeChanger: false, hideOnSinglePage: true, responsive: true }} locale={{ emptyText }} />
      {editor?.scope === scope && <JobEditor job={editor.job} blocked={editorBlocked} onClosed={() => setEditor(null)} onInvalidated={() => {
        if (scope !== activeScope.current) return;
        setResult(undefined);
        void reload();
      }} onSaved={fallback => {
        if (scope !== activeScope.current) return;
        messageApi.success(fallback ? '已保存至后端临时数据' : '任务配置已保存');
        void reload();
      }} />}
    </div>
  );
}
