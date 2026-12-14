import { useCallback, useEffect, useRef, useState } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { useEditorExit } from '@/hooks/useEditorExit';
import { useListMemory } from '@/hooks/useListMemory';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { isAxiosError } from 'axios';
import { Alert, Button, Descriptions, Empty, Flex, Form, Input, Modal, Select, Space, Steps, Table, Tag, Timeline, Typography, message } from 'antd';
import { FilePlus2, FileText, SquarePen } from 'lucide-react';
import { PlusOutlined } from '@/components/Icon/ant';
import OverlayHeading from '@/components/OverlayHeading';
import PageLoader from '@/components/PageLoader';
import RecordDrawer from '@/components/RecordDrawer';
import RefreshButton from '@/components/RefreshButton';
import { StateBlock } from '@/components/StateBlock';
import { useReportWorkspaceReadiness } from '@/components/AiChatWidget/workspaceReadiness';
import { actOnMaterialApplication, createMaterialApplication, editMaterialApplication, getMaterialApplication, listMaterialApplications, materialError, type MaterialAction, type MaterialApplication, type MaterialList, type MaterialStatus } from '../../services/materialApplications';
import { useAuthStore } from '../../stores/authStore';
import { formatServerDateTime } from '../../utils/dateTime';
import { canKeepPreviousResult, currentResult, type QueryResult } from '@/utils/refresh';
import './style.css';

const statuses: Record<MaterialStatus, { label: string; color: string }> = {
  draft: { label: '待提交', color: 'default' },
  pending: { label: '待审批', color: 'processing' },
  approved: { label: '已通过', color: 'success' },
  rejected: { label: '已驳回', color: 'error' },
  legacy: { label: '历史申请', color: 'default' },
};
const actions: Record<MaterialAction, string> = { submit: '提交审批', approve: '通过申请', reject: '驳回申请' };
const historyLabels: Record<string, string> = { ...actions, create: '登记草稿', edit: '修改申请', update: '修改申请', import: '历史申请迁入' };
const statusLabel = (value?: string) => value ? statuses[value as MaterialStatus]?.label || value : '—';
const statusTag = (row: MaterialApplication) => <Space wrap size={4}><Tag color={statuses[row.status]?.color}>{statusLabel(row.status)}</Tag>{row.is_legacy && row.legacy_status && <Tag>{row.legacy_status}</Tag>}</Space>;
const sourceRoute = (row: MaterialApplication) => {
  const route = typeof row.approval_source === 'string' ? row.approval_source : row.approval_source?.route;
  return route && /^\/workflow(?:\?|$)/.test(route) ? route : null;
};

type Draft = Pick<MaterialApplication, 'part_no' | 'title'>;
type Editor = { id: number | null; initial: Draft; open: boolean; status?: MaterialStatus };
type ListResult = QueryResult<{ data?: MaterialList; error?: string }>;

function recordId(params: URLSearchParams) {
  const id = Number(params.get('record_id') || params.get('recordId'));
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

export default function MaterialApplications({ embedded = false }: { embedded?: boolean }) {
  const user = useAuthStore(state => state.user);
  const scope = JSON.stringify([user?.tenant_id, user?.id, user?.is_admin, user?.roles]);
  return <MaterialWorkspace key={scope} embedded={embedded} />;
}

function MaterialWorkspace({ embedded }: { embedded: boolean }) {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const detailId = recordId(searchParams);
  const [query, setQuery] = useListMemory(embedded ? 'materials-embedded' : 'materials-query', { q: '', status: '', page: 1, page_size: 20 });
  const [search, setSearch] = useState(query.q);
  const key = JSON.stringify(query);
  const [result, setResult] = useState<ListResult>();
  const current = currentResult(result, key);
  const data = current?.data;
  const [listBusy, setListBusy] = useState(true);
  const loading = listBusy || !current;
  const [selected, setSelected] = useState<MaterialApplication | null>(null);
  const detail = selected?.id === detailId ? selected : null;
  const [detailLoading, setDetailLoading] = useState(detailId !== null);
  const [detailError, setDetailError] = useState('');
  const [editor, setEditor] = useState<Editor | null>(null);
  const [action, setAction] = useState<MaterialAction | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [blocked, setBlocked] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [editForm] = Form.useForm<Draft>();
  const [actionForm] = Form.useForm<{ comment?: string }>();
  const listRequest = useRef(0), detailRequest = useRef(0), selection = useRef(0);
  const editButton = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  const writing = useRef(false);
  const savedRecord = useRef<number>();
  useReportWorkspaceReadiness(Boolean(!embedded && !loading && data && !current?.error));

  const reloadList = useCallback(async () => {
    const request = ++listRequest.current;
    setListBusy(true);
    try {
      const response = await listMaterialApplications(query);
      if (request !== listRequest.current) return;
      const lastPage = Math.max(1, Math.ceil(response.data.total / query.page_size));
      if (query.page > lastPage) {
        setQuery(previous => previous === query ? { ...query, page: lastPage } : previous);
        return;
      }
      setResult({ key, value: { data: response.data } });
      return true;
    } catch (error) {
      if (request !== listRequest.current) return;
      setResult(previous => ({ key, value: {
        data: canKeepPreviousResult(error) ? currentResult(previous, key)?.data : undefined,
        error: materialError(error),
      } }));
    } finally {
      if (request === listRequest.current) setListBusy(false);
    }
  }, [key, query]);

  useRequestEffect(() => {
    void reloadList();
    return () => { listRequest.current++; };
  }, [reloadList]);

  const loadDetail = useCallback(async (id: number) => {
    const request = ++detailRequest.current;
    setDetailLoading(true);
    try {
      const response = await getMaterialApplication(id);
      if (request !== detailRequest.current) return;
      setSelected(response.data.data);
      setDetailError('');
      return true;
    } catch (error) {
      if (request !== detailRequest.current) return;
      if (!canKeepPreviousResult(error)) setSelected(null);
      setDetailError(materialError(error));
    } finally {
      if (request === detailRequest.current) setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    savedRecord.current = undefined;
    setDetailError('');
    setDetailLoading(detailId !== null);
    setEditor(null);
    setAction(null);
    setSaving(false);
    if (detailId === null) setSelected(null);
    return () => { selection.current++; detailRequest.current++; };
  }, [detailId]);
  useRequestEffect(() => { if (detailId !== null) void loadDetail(detailId); }, [detailId, loadDetail]);

  const refresh = async () => {
    const list = reloadList();
    const record = detailId === null ? true : loadDetail(detailId);
    const listId = listRequest.current, recordId = detailRequest.current;
    const [applied, updated] = await Promise.all([list, record]);
    return Boolean(applied && updated && listId === listRequest.current && recordId === detailRequest.current);
  };

  const openDetail = (id: number | null) => {
    const params = new URLSearchParams(searchParams);
    params.delete('recordId');
    if (id === null) params.delete('record_id'); else params.set('record_id', String(id));
    setSearchParams(params, { replace: true });
  };

  const begin = () => {
    setSaveError('');
    setBlocked(false);
    setDirty(false);
  };
  const openEditor = (row?: MaterialApplication) => {
    if (row && (!row.can_edit || row.is_legacy)) return;
    begin();
    setEditor({
      id: row?.id ?? null, status: row?.status, open: true,
      initial: { part_no: row?.part_no ?? '', title: row?.title ?? '' },
    });
  };
  const openAction = (next: MaterialAction) => { begin(); setAction(next); };
  const editing = editor?.open && editor.id === detailId;
  useEffect(() => {
    if (!editing) return;
    const frame = requestAnimationFrame(() => editForm.focusField('part_no'));
    return () => cancelAnimationFrame(frame);
  }, [editing, editForm]);

  const leaveEditor = () => {
    if (action) setAction(null);
    else if (editor?.id == null) setEditor(editor && { ...editor, open: false });
    else {
      setEditor(null);
      requestAnimationFrame(() => editButton.current?.focus({ preventScroll: true }));
    }
  };
  const { requestClose, confirming, discardDialog } = useEditorExit({
    open: Boolean(editing || action), dirty, busy: saving, onDiscard: leaveEditor,
    changesRecord: search => {
      const next = recordId(new URLSearchParams(search));
      // Create links to the new detail before React commits the form close.
      return next !== detailId && next !== savedRecord.current;
    },
  });

  const failure = (error: unknown) => {
    setSaveError(materialError(error));
    if (isAxiosError(error) && [401, 403, 404, 409].includes(error.response?.status || 0)) {
      // Keep the user's text for review, but never apply it against a newer status or approval step.
      setBlocked(true);
      setSelected(null);
      void refresh();
    }
  };

  const saveDraft = async (values: Draft) => {
    if (writing.current || saving || blocked || confirming || !editor || !editing) return;
    if (editor.id !== null && (!detail?.can_edit || detail.is_legacy || detail.status !== editor.status)) return;
    const version = selection.current;
    writing.current = true;
    setSaving(true);
    setSaveError('');
    try {
      const body = { part_no: values.part_no.trim(), title: values.title.trim() };
      const response = detail
        ? await editMaterialApplication(detail.id, { ...body, expected_status: detail.status })
        : await createMaterialApplication(body);
      if (version !== selection.current) return;
      const row = response.data.data;
      setSelected(row);
      setEditor(null);
      if (detailId !== row.id) {
        savedRecord.current = row.id;
        openDetail(row.id);
      } else requestAnimationFrame(() => editButton.current?.focus({ preventScroll: true }));
      void reloadList();
      message.success('申请已保存，确认后可提交审批');
    } catch (error) {
      if (version === selection.current) failure(error);
    } finally {
      writing.current = false;
      if (version === selection.current) setSaving(false);
    }
  };

  const performAction = async (values: { comment?: string }) => {
    if (writing.current || saving || blocked || confirming || !action || !detail || detail.is_legacy) return;
    if (action === 'submit' ? !detail.can_submit : !detail.can_approve) return;
    const version = selection.current;
    writing.current = true;
    setSaving(true);
    setSaveError('');
    try {
      const response = await actOnMaterialApplication(detail.id, action, {
        expected_status: detail.status,
        ...(action !== 'submit' && {
          comment: values.comment?.trim() || '',
          expected_workflow_id: detail.workflow_id,
          expected_step: detail.current_step ?? undefined,
        }),
      });
      if (version !== selection.current) return;
      const row = response.data.data;
      setSelected(row);
      setAction(null);
      void reloadList();
      if (action === 'submit') message.success('申请已提交审批');
      else if (row.status === 'pending') message.success(action === 'reject' ? '已驳回并流转至配置节点' : '已通过当前审批，流程仍在审批中');
      else message.success(row.status === 'approved' ? '申请已通过' : '申请已驳回，申请人可修改后重新提交');
    } catch (error) {
      if (version === selection.current) failure(error);
    } finally {
      writing.current = false;
      if (version === selection.current) setSaving(false);
    }
  };

  const filtered = Boolean(query.q || query.status);
  const retry = <Button disabled={loading} onClick={() => void reloadList()}>重试</Button>;
  const clearFilters = () => {
    setSearch('');
    setQuery({ ...query, q: '', status: '', page: 1 });
  };
  const emptyText = !data
    ? current?.error
      ? <StateBlock kind="error" title="申请加载失败" description={current.error} action={retry} />
      : <PageLoader />
    : filtered
      ? <StateBlock kind="no-match" title="没有符合条件的申请" action={<Button onClick={clearFilters}>清除筛选</Button>} />
      : <StateBlock kind="empty" title="暂无申请" description="登记申请并保存草稿后，可从详情提交审批。" />;

  const saveAlert = saveError && <Alert type="error" showIcon className="material-save-error" message={saveError}
    description={blocked ? '本次输入已保留。请取消后根据最新状态重新操作。' : undefined} />;
  const editorActions = <>
    {saveAlert}
    <Flex justify="end" wrap gap={8}>
      <Button disabled={saving || confirming} onClick={requestClose}>取消</Button>
      <Button type="primary" loading={saving} disabled={blocked || confirming} onClick={editForm.submit}>保存草稿</Button>
    </Flex>
  </>;
  const detailActions = detail && !detail.is_legacy && (detail.can_edit || detail.can_submit || detail.can_approve) &&
    <Flex wrap justify="end" gap={8}>
      {detail.can_edit && <Button ref={editButton} disabled={saving || detailLoading} onClick={() => openEditor(detail)}>修改申请</Button>}
      {detail.can_submit && <Button type="primary" disabled={saving || detailLoading} onClick={() => openAction('submit')}>{detail.status === 'rejected' ? '重新提交审批' : '提交审批'}</Button>}
      {detail.can_approve && <>
        <Button type="primary" disabled={saving || detailLoading} onClick={() => openAction('approve')}>通过申请</Button>
        <Button danger disabled={saving || detailLoading} onClick={() => openAction('reject')}>驳回申请</Button>
      </>}
    </Flex>;
  const canCloseDrawer = !(saving || confirming || action);
  const showEditor = editor && editor.id === detailId;
  const heading = showEditor
    ? <OverlayHeading icon={editor.id === null ? FilePlus2 : SquarePen} title={editor.id === null ? '登记料号申请' : '修改料号申请'}
        context={editor.id === null ? '料号申请' : [detail?.request_no, statusLabel(detail?.status)].filter(Boolean).join(' · ')} />
    : <OverlayHeading icon={FileText} title="料号申请详情" context={detail?.request_no} />;

  return <div className="material-applications" style={embedded ? { padding: '8px 0 24px' } : undefined}>
    <div className="material-applications-header">
      <Typography.Text type="secondary">提交后进入审批，驳回后可修改重提。审批通过不会自动新增或更新物料主数据。</Typography.Text>
      <Flex gap={8} wrap>
        <Button onClick={() => navigate('/workflow?tab=pending')}>流程与待办</Button>
        <RefreshButton busy={loading || detailLoading} onRefresh={refresh} aria-label="刷新料号申请" />
        <Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor()}>登记申请</Button>
      </Flex>
    </div>
    <Flex wrap gap={8} align="center" className="material-query">
      <Input.Search placeholder="搜索申请编号、料号、标题或申请人" aria-label="搜索料号申请" value={search} allowClear enterButton="搜索"
        onChange={event => {
          setSearch(event.target.value);
          if (!event.target.value && query.q) setQuery({ ...query, q: '', page: 1 });
        }}
        onSearch={q => setQuery({ ...query, q: q.trim(), page: 1 })} />
      <Select aria-label="申请状态" value={query.status}
        options={[{ value: '', label: '全部状态' }, ...Object.entries(statuses).map(([value, item]) => ({ value, label: item.label }))]}
        onChange={status => setQuery({ ...query, status, page: 1 })} />
      <Typography.Text type="secondary" role="status">{data ? `共 ${data.total} 条申请` : ''}</Typography.Text>
      {filtered && data?.total !== 0 && <Button type="link" onClick={clearFilters}>清除筛选</Button>}
    </Flex>
    <div className="material-summary">
      <span>{query.q ? `“${query.q}”的各状态数量` : '全部申请按状态统计'}</span>
      <dl>{Object.entries(statuses).map(([key, item]) => <div key={key}>
        <dt>{item.label}</dt><dd className="ui-num">{data?.counts?.[key as MaterialStatus] ?? '—'}</dd>
      </div>)}</dl>
    </div>
    {current?.error && data && <Alert type="warning" showIcon message={current.error} description="仍显示上次成功加载的申请列表。" action={retry} />}
    <Table<MaterialApplication> className="material-applications-table" rowKey="id" aria-busy={loading} dataSource={data?.data || []}
      tableLayout="fixed" locale={{ emptyText }}
      pagination={{ current: query.page, pageSize: query.page_size, total: data?.total || 0, showSizeChanger: true,
        responsive: true, pageSizeOptions: [20, 50, 100],
        onChange: (page, page_size) => setQuery({ ...query, page: page_size !== query.page_size ? 1 : page, page_size }) }}
      columns={[
        { title: '申请', key: 'title', className: 'material-title', render: (_, row) => <div>
          <Button type="link" onClick={() => openDetail(row.id)}>{row.title || row.request_no || '查看申请'}</Button>
          {row.title && <div><Typography.Text type="secondary">{row.request_no}</Typography.Text></div>}
        </div> },
        { title: '状态', key: 'status', width: 128, className: 'material-status', render: (_, row) => statusTag(row) },
        { title: '料号', dataIndex: 'part_no', width: 150, className: 'material-part', render: value => <><span>料号 </span>{value || '—'}</> },
        { title: '申请人', dataIndex: 'applicant', width: 112, className: 'material-applicant', render: value => <><span>申请人 </span>{value || '—'}</> },
        { title: '当前审批人', key: 'assignees', width: 144, className: 'material-assignee', render: (_, row) => <><span>当前审批人 </span>{row.current_assignees?.map(item => item.name).join('、') || '—'}</> },
        { title: '申请时间', dataIndex: 'applied_at', width: 184, className: 'material-date', render: value => <><span>申请时间 </span>{formatServerDateTime(value)}</> },
      ]}
    />

    <RecordDrawer title={heading} width={560} className="material-applications-detail" destroyOnHidden
      open={Boolean(editing || detailId !== null)} closable={{ disabled: !canCloseDrawer }}
      maskClosable={canCloseDrawer} keyboard={canCloseDrawer}
      onRequestClose={() => {
        if (!canCloseDrawer) return false;
        if (!editing) return true;
        requestClose();
        return false;
      }}
      onClose={() => openDetail(null)}
      footer={showEditor ? editorActions : detailActions}>
      {showEditor ? <Form<Draft> name="material-application" form={editForm} initialValues={editor.initial}
        layout="vertical" clearOnDestroy disabled={saving} scrollToFirstError={{ focus: true, block: 'nearest' }}
        onValuesChange={(_, values) => {
          setDirty(values.part_no !== editor.initial.part_no || values.title !== editor.initial.title);
          if (!blocked) setSaveError('');
        }}
        onFinish={saveDraft} onFinishFailed={({ errorFields }) => setSaveError(errorFields[0]?.errors[0] || '')}>
        <Form.Item className="form-field-primary" name="part_no" label="料号" rules={[{ required: true, whitespace: true, message: '请填写料号' }, { max: 100 }]}>
          <Input maxLength={100} placeholder="填写拟申请的料号" />
        </Form.Item>
        <Form.Item className="form-field-primary" name="title" label="申请标题" rules={[{ required: true, whitespace: true, message: '请填写申请标题' }, { max: 200 }]}>
          <Input maxLength={200} placeholder="描述申请内容" />
        </Form.Item>
        <Typography.Text type="secondary">保存后仍需提交审批。申请人和状态由系统记录。</Typography.Text>
      </Form> : <>
        {detailError && <Alert type={detail ? 'warning' : 'error'} showIcon message={detailError}
          description={detail ? '仍显示上次成功加载的申请详情。' : undefined}
          action={<Button disabled={detailLoading} onClick={() => detailId !== null && loadDetail(detailId)}>重试</Button>} />}
        {!detail && !detailError && <PageLoader />}
        {detail && <>
          {statusTag(detail)}
          <div className="overlay-record-heading"><Typography.Title level={4}>{detail.title}</Typography.Title></div>
          <Descriptions column={1} size="small" items={[
            { key: 'part', label: '料号', children: <strong className="overlay-record-key">{detail.part_no}</strong> },
            { key: 'applicant', label: '申请人', children: detail.applicant || '—' },
            { key: 'date', label: '申请时间', children: formatServerDateTime(detail.applied_at) },
            { key: 'assignees', label: '当前审批人', children: <strong className="overlay-key-value">{detail.current_assignees?.map(item => item.name).join('、') || '—'}</strong> },
            { key: 'workflow', label: '审批实例', children: detail.workflow_id ? `#${detail.workflow_id}${detail.workflow_version ? ` · 版本 ${detail.workflow_version}` : ''}` : detail.is_legacy ? '查看原审批关联' : '尚未提交' },
          ]} />
          {detail.is_legacy ? <Alert type="info" showIcon message="历史申请只读保留" description="原状态与原审批关联保留，不会重新创建审批实例。"
            action={sourceRoute(detail) ? <Button onClick={() => navigate(sourceRoute(detail)!)}>查看原审批</Button> : undefined} /> : <>
            <Steps size="small" current={detail.status === 'draft' ? 0 : detail.status === 'pending' || detail.status === 'rejected' ? 1 : 2}
              status={detail.status === 'rejected' ? 'error' : detail.status === 'approved' ? 'finish' : 'process'}
              items={[{ title: '待提交' }, { title: detail.status === 'rejected' ? '已驳回' : '待审批' }, { title: '已通过' }]} />
            {detail.status === 'rejected' && <Alert style={{ marginTop: 16 }} type="warning" showIcon message="申请已驳回，请查看审批意见。申请人可修改后重新提交。" />}
          </>}
          <Typography.Title level={5} style={{ marginTop: 24 }}>状态与审批历史</Typography.Title>
          {detail.history?.length ? <Timeline items={detail.history.map((item, index) => ({
            key: index, color: item.action === 'reject' ? 'red' : item.action === 'approve' ? 'green' : 'blue',
            children: <div>
              <strong>{historyLabels[item.action] || item.action || '记录更新'}</strong>
              <div><Typography.Text type="secondary">{formatServerDateTime(item.created_at)} · {item.actor_name || '系统'}</Typography.Text></div>
              {(item.from_status || item.to_status) && <div>{statusLabel(item.from_status)} → {statusLabel(item.to_status)}</div>}
              {item.workflow_id && <div><Typography.Text type="secondary">审批实例 #{item.workflow_id}</Typography.Text></div>}
              {item.comment && <div className="material-applications-history-comment">{item.comment}</div>}
            </div>,
          }))} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={detail.is_legacy ? '暂无迁入的审批历史，请查看原审批' : '暂无操作历史'} />}
          {!detail.is_legacy && <Typography.Text type="secondary">操作权限由申请人和当前审批任务决定。审批结果会写入历史，通过后不自动写入物料主数据。</Typography.Text>}
        </>}
      </>}
    </RecordDrawer>

    <Modal title={action ? actions[action] : ''} open={action !== null} centered destroyOnHidden
      onCancel={requestClose} onOk={actionForm.submit} confirmLoading={saving}
      keyboard={!saving && !confirming} maskClosable={!saving && !confirming} closable={{ disabled: saving || confirming }}
      okText={action === 'submit' ? '确认提交' : action === 'approve' ? '确认通过' : '确认驳回'}
      okButtonProps={{ danger: action === 'reject', disabled: blocked || confirming }}
      cancelButtonProps={{ disabled: saving || confirming }} cancelText="取消"
      footer={buttons => <>{saveAlert}{buttons}</>}>
      <Form form={actionForm} name="material-approval" layout="vertical" disabled={saving} clearOnDestroy
        onValuesChange={(_, values) => { setDirty(Boolean(values.comment)); if (!blocked) setSaveError(''); }}
        onFinish={performAction} scrollToFirstError={{ focus: true }} onFinishFailed={({ errorFields }) => setSaveError(errorFields[0]?.errors[0] || '')}>
        {action === 'submit'
          ? <Alert type="info" showIcon message={`提交料号 ${detail?.part_no || ''} 的申请`} description="提交后进入审批，审批期间不可修改。若被驳回，申请人可修改并重新提交，历史记录将保留。" />
          : <>
            <Typography.Paragraph>{action === 'approve' ? '通过后申请结束，不自动写入物料主数据。' : '驳回后申请人可修改并重新提交。请说明需要调整的内容。'}</Typography.Paragraph>
            <Form.Item name="comment" label={action === 'reject' ? '驳回理由' : '审批意见（可选）'} rules={[{ required: action === 'reject', whitespace: true, message: '请填写驳回理由' }, { max: 2000 }]}>
              <Input.TextArea rows={4} maxLength={2000} showCount placeholder={action === 'reject' ? '填写驳回原因和修改建议' : '填写本次审批依据'} />
            </Form.Item>
          </>}
      </Form>
    </Modal>
    {discardDialog}
  </div>;
}
