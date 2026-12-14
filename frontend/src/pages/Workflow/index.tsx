import {
  CheckCircleOutlined,
  CloseOutlined,
  SearchOutlined,
  RightOutlined,
} from '@/components/Icon/ant';
import { Alert, Button, Drawer, Input, Modal, Select, Space, Tabs, Tag, Timeline, Typography, message, type InputRef } from 'antd';
import { useAuthStore } from '../../stores/authStore';
import RefreshButton from '@/components/RefreshButton';
import { useListMemory } from '@/hooks/useListMemory';
import { StateBlock } from '@/components/StateBlock';
import { deferEffect } from '@/utils/deferEffect';
import { canKeepPreviousResult, currentResult, type QueryResult } from '@/utils/refresh';
import { createRef, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { getFormReferenceOptions, wfApproveOrReject, wfListBusinessItems } from '@/services/api';
import { displayWorkflowValue } from './fieldDisplay';
import { uniqueWorkflowItems, workspaceStatus } from '../Workspace/workspaceData';
import { APPROVAL_NOTIFICATIONS_CHANGED } from '@/components/NotificationCenter';
import { WORKFLOW_VIEWS, normalizedWorkflowView as normalizedView } from '@/config/navigation';
import { formatServerDateTime } from '@/utils/dateTime';
import './workflow.css';

export type WorkflowTab = 'draft' | 'pending' | 'running' | 'done' | 'returned' | 'rejected';
type WorkflowViewTab = 'pending' | 'initiated' | 'processed';
type InboxTab = 'all' | WorkflowViewTab;

type WorkflowBusinessApplication = {
  id: number;
  name: string;
  code: string;
  default_route?: string | null;
};

type WorkflowBusinessForm = {
  id: number;
  name: string;
  code: string;
  status: string;
  approval_configured?: boolean;
  record_count?: number;
  applications?: WorkflowBusinessApplication[];
};

type WorkflowBusinessField = {
  field_name: string;
  label: string;
  value?: unknown;
  field_type?: string;
  control_type?: string | null;
  required?: boolean;
  enum_values?: Record<string, unknown> | null;
  ui_config?: Record<string, unknown> | null;
  value_labels?: Record<string, string>;
  changed?: boolean;
  old_value?: unknown;
  previous_value?: unknown;
  before_value?: unknown;
  new_value?: unknown;
};

type WorkflowBusinessItem = {
  id: string;
  source: 'dynamic_record' | 'workflow_instance' | string;
  status: WorkflowTab;
  raw_status?: string;
  views?: WorkflowViewTab[];
  can_approve?: boolean;
  title: string;
  summary?: string;
  application?: WorkflowBusinessApplication | null;
  applications?: WorkflowBusinessApplication[];
  form?: { id: number; name: string; code: string } | null;
  record?: { id: number; status?: string; created_at?: string | null; updated_at?: string | null } | null;
  workflow?: {
    id: number;
    workflow_id: number;
    initiator_id?: number | null;
    initiator_name?: string | null;
    current_node_id?: string;
    current_step?: number;
    approvals?: Array<{ id: number; node_id?: string | null; approver_id?: number | null; approver_name?: string | null; action?: string | null; comment?: string | null; acted_at?: string | null }>;
    current_assignees?: Array<{ id: number; name: string; username?: string | null }>;
  } | null;
  fields?: WorkflowBusinessField[];
  current_node?: string;
  current_assignees?: Array<{ id: number; name: string; username?: string | null }>;
  updated_at?: string | null;
  created_at?: string | null;
  route_path?: string | null;
};

type WorkflowBusinessDataset = {
  applications: WorkflowBusinessApplication[];
  forms: WorkflowBusinessForm[];
  items: WorkflowBusinessItem[];
  view_counts?: Partial<Record<WorkflowViewTab, number>>;
};

const approvalTabs = [{ key: 'all' as const, label: '全部' }, ...WORKFLOW_VIEWS];
const emptyTitles: Record<InboxTab, string> = {
  all: '暂无工作记录',
  pending: '暂无待审批',
  initiated: '暂无发起的记录',
  processed: '暂无已处理的申请',
};
const emptyDataset: WorkflowBusinessDataset = { applications: [], forms: [], items: [], view_counts: {} };

function actionLabel(action?: string | null) {
  return ({ approve: '审批通过', reject: '驳回申请', return: '退回申请', cancel: '取消申请' } as Record<string, string>)[action || ''] || action || '等待处理';
}

function actionError(error: unknown) {
  const response = error as { response?: { status?: number; data?: { detail?: unknown } } };
  const detail = response.response?.data?.detail;
  return { status: response.response?.status, message: typeof detail === 'string' ? detail : '操作失败，请刷新后重试' };
}

function unwrapDataset(payload: unknown): WorkflowBusinessDataset {
  const response = payload as { data?: unknown };
  const outer = response.data;
  const nested = outer && typeof outer === 'object' && 'data' in outer
    ? (outer as { data?: unknown }).data
    : outer;
  const data = nested as Partial<WorkflowBusinessDataset> | undefined;
  return {
    applications: Array.isArray(data?.applications) ? data.applications : [],
    forms: Array.isArray(data?.forms) ? data.forms : [],
    items: Array.isArray(data?.items) ? data.items : [],
    view_counts: data?.view_counts || {},
  };
}

function formatValue(value: unknown) {
  if (value === undefined || value === null || value === '') return '-';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function formatTime(value?: string | null) {
  return formatServerDateTime(value);
}

function fieldOldValue(field: WorkflowBusinessField) {
  if ('old_value' in field) return field.old_value;
  if ('previous_value' in field) return field.previous_value;
  if ('before_value' in field) return field.before_value;
  return undefined;
}

function fieldNewValue(field: WorkflowBusinessField) {
  if ('new_value' in field) return field.new_value;
  return field.value;
}

function isChangedField(field: WorkflowBusinessField) {
  const oldValue = fieldOldValue(field);
  if (field.changed) return true;
  if (oldValue === undefined) return false;
  return formatValue(oldValue) !== formatValue(fieldNewValue(field));
}

function isChoiceField(field: WorkflowBusinessField) {
  const fieldType = String(field.field_type || '').toLowerCase();
  const controlType = String(field.control_type || field.ui_config?.controlType || field.ui_config?.control_type || '').toLowerCase();
  return ['enum', 'select', 'radio', 'checkbox', 'relation', 'lookup', 'status'].some((type) => fieldType.includes(type) || controlType.includes(type));
}

function splitChoiceValues(value: unknown) {
  if (Array.isArray(value)) return value.map(formatValue);
  return [formatValue(value)];
}

function renderBusinessFieldValue(field: WorkflowBusinessField) {
  const changed = isChangedField(field);
  const value = fieldNewValue(field);
  const content = isChoiceField(field) && formatValue(value) !== '-' ? (
    <span className="workflow-business-choice-values">
      {splitChoiceValues(value).map((item) => (
        <Tag className="workflow-business-choice-tag" key={item}>{displayWorkflowValue(field, item)}</Tag>
      ))}
    </span>
  ) : (
    <strong>{displayWorkflowValue(field, value)}</strong>
  );

  return (
    <div className={changed ? 'workflow-business-sheet-value is-changed' : 'workflow-business-sheet-value'}>
      {content}
      {changed && <details className="workflow-field-change">
        <summary aria-label={`查看${field.label}变更前的值`}>变更前</summary>
        <span>{displayWorkflowValue(field, fieldOldValue(field))}</span>
      </details>}
    </div>
  );
}

function currentAssigneeLabel(item: WorkflowBusinessItem) {
  const assignees = item.current_assignees || item.workflow?.current_assignees || [];
  if (!assignees.length) return item.status === 'done' ? '已完成' : '-';
  return assignees.map((assignee) => assignee.name || assignee.username || `用户 #${assignee.id}`).join('、');
}

export default function WorkflowPage() {
  const currentUser = useAuthStore(state => state.user);
  const initiatorLabel = (item: WorkflowBusinessItem) => {
    const initiator = item.workflow;
    if (initiator?.initiator_name) return initiator.initiator_name;
    if (currentUser && initiator?.initiator_id === currentUser.id) return currentUser.display_name || currentUser.username;
    return initiator?.initiator_id ? `用户 #${initiator.initiator_id}` : undefined;
  };
  const navigate = useNavigate();
  const { key: locationKey } = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = searchParams.get('tab');
  const activeTab: InboxTab = searchParams.get('section') === 'materials' ? 'initiated' : tab === 'all' ? 'all' : normalizedView(tab);

  useEffect(() => {
    if (searchParams.get('section') !== 'materials') return;
    return deferEffect(() => {
      const next = new URLSearchParams(searchParams);
      next.delete('section');
      next.set('tab', 'initiated');
      setSearchParams(next, { replace: true });
    });
  }, [searchParams, setSearchParams]);
  const sourceFormId = Number(searchParams.get('source_form_id'));
  const sourceRecordId = Number(searchParams.get('source_record_id'));
  const sourceScoped = sourceFormId > 0 && sourceRecordId > 0;
  const scope = JSON.stringify([currentUser?.tenant_id, currentUser?.id, currentUser?.is_admin, currentUser?.roles,
    sourceScoped ? [sourceFormId, sourceRecordId] : null]);
  const [result, setResult] = useState<QueryResult<WorkflowBusinessDataset>>();
  const loaded = currentResult(result, scope);
  const dataset = loaded ?? emptyDataset;
  const sourceItems = dataset.items;
  const [busy, setLoading] = useState(true);
  const [failure, setFailure] = useState<QueryResult<string>>();
  const loadError = currentResult(failure, scope);
  // A new source renders once before its request starts. Don't announce an empty inbox then.
  const loading = busy || (!loaded && loadError === undefined);
  const firstLoad = loading && !loaded;
  const [query, setQuery] = useListMemory('workflow-query', '');
  const searchInput = useRef<InputRef>(null);
  const [formFilter, setFormFilter] = useListMemory<number | undefined>('workflow-source', undefined);
  const [selectedId, setSelectedId] = useListMemory<string | undefined>('workflow-selection', undefined);
  const [previousScope, setPreviousScope] = useListMemory('workflow-scope', scope);
  const [detailOpen, setDetailOpen] = useState(false);
  const openedInstance = useRef<string | null>(null);
  const [instanceNotice, setInstanceNotice] = useState('');
  const [approvalLoading, setApprovalLoading] = useState<'approve' | 'reject' | null>(null);
  const approvalDialog = useRef<ReturnType<typeof Modal.confirm>>();
  const detailSession = useRef(0);
  const loadRequestId = useRef(0);
  const invalidateApproval = () => {
    detailSession.current += 1;
    approvalDialog.current?.destroy();
    approvalDialog.current = undefined;
  };

  // A notification can change the URL before the new instance is available in the list.
  // Invalidate the previous dialog on commit, including when this route unmounts.
  useLayoutEffect(() => {
    setApprovalLoading(null);
    return invalidateApproval;
  }, [scope, locationKey, selectedId, detailOpen]);

  const loadItems = async () => {
    const request = ++loadRequestId.current;
    setLoading(true);
    try {
      const res = await wfListBusinessItems(sourceScoped
        ? { source_form_id: sourceFormId, source_record_id: sourceRecordId }
        : undefined);
      if (request !== loadRequestId.current) return;
      const next = unwrapDataset(res);
      next.items = uniqueWorkflowItems(next.items, sourceScoped ? { formId: sourceFormId, recordId: sourceRecordId } : undefined);
      const requests = new Map<string, Promise<Record<string, string>>>();
      await Promise.all(next.items.flatMap(item => (item.fields || []).map(async field => {
        if (!item.form || field.value == null || field.value === '') return;
        let relation = field.ui_config?.relation_config;
        try { if (typeof relation === 'string') relation = JSON.parse(relation); } catch { return; }
        if (!relation || typeof relation !== 'object') return;
        const source = relation as Record<string, unknown>;
        if (!source.target_model && !source.target_form_code && !source.source_kind) return;
        const settings = field.ui_config?.typeSettings as { search?: { filters?: Array<{ source?: string; sourceField?: string }> } } | undefined;
        const dependencies = (settings?.search?.filters || []).filter(filter => filter.source === 'field' && filter.sourceField).map(filter => filter.sourceField!);
        const context = Object.fromEntries((item.fields || []).filter(candidate => dependencies.includes(candidate.field_name)).map(candidate => [candidate.field_name, candidate.value]));
        const ids = Array.isArray(field.value) ? field.value : [field.value];
        const labels = await Promise.all(ids.filter(value => ['string', 'number'].includes(typeof value) && !String(value).includes('*')).map(async selected => {
          const key = JSON.stringify([item.form!.id, field.field_name, selected, context]);
          if (!requests.has(key)) requests.set(key, getFormReferenceOptions(item.form!.id, field.field_name, context, { selected: selected as string | number })
            .then(response => Object.fromEntries((response.data.data || []).map((option: { id: string | number; label: string }) => [String(option.id), option.label])))
            .catch(() => ({})));
          return requests.get(key)!;
        }));
        field.value_labels = Object.assign({}, ...labels);
      })));
      if (request !== loadRequestId.current) return;
      setResult({ key: scope, value: next });
      setFailure(undefined);
      return true;
    } catch (error) {
      if (request !== loadRequestId.current) return;
      setFailure({ key: scope, value: actionError(error).message });
      if (!canKeepPreviousResult(error)) {
        setResult(undefined);
        setSelectedId(undefined);
        setDetailOpen(false);
        openedInstance.current = null;
      }
    } finally {
      if (request === loadRequestId.current) setLoading(false);
    }
  };

  // A return to the same source can restore its controls. Clear only when the
  // effective source or account changes, before the previous filters can paint.
  useLayoutEffect(() => {
    if (previousScope === scope) return;
    setQuery('');
    setFormFilter(undefined);
    setSelectedId(undefined);
    setPreviousScope(scope);
  }, [previousScope, scope]);

  const notificationRefresh = useRef<ReturnType<typeof loadItems>>();
  useEffect(() => {
    setResult(undefined);
    setFailure(undefined);
    setDetailOpen(false);
    setInstanceNotice('');
    openedInstance.current = null;
    const cancelInitial = deferEffect(() => { void loadItems(); });
    const refresh = () => {
      cancelInitial();
      notificationRefresh.current = loadItems();
    };
    window.addEventListener(APPROVAL_NOTIFICATIONS_CHANGED, refresh);
    return () => {
      cancelInitial();
      loadRequestId.current += 1;
      notificationRefresh.current = undefined;
      window.removeEventListener(APPROVAL_NOTIFICATIONS_CHANGED, refresh);
    };
  }, [scope]);

  useEffect(() => {
    const requested = searchParams.get('instance_id');
    if (!requested) { openedInstance.current = null; setInstanceNotice(''); return; }
    if (loading || loadError || openedInstance.current === requested) return;
    const item = sourceItems.find(item => item.workflow?.id === Number(requested));
    if (!item) {
      setSelectedId(undefined);
      setDetailOpen(false);
      setInstanceNotice('该流程已不可查看或当前账号没有访问权限，请刷新待办或联系管理员。');
      return;
    }
    openedInstance.current = requested;
    setInstanceNotice('');
    setSelectedId(item.id);
    setDetailOpen(true);
    // Finished notifications belong to history; never leave them on pending.
    if (!sourceScoped && activeTab !== 'all' && !item.views?.includes(activeTab)) {
      const next = new URLSearchParams(searchParams);
      next.set('tab', item.views?.includes('initiated') ? 'initiated' : item.views?.includes('processed') ? 'processed' : 'pending');
      setSearchParams(next, { replace: true });
    }
  }, [sourceItems, sourceScoped, activeTab, loading, loadError, searchParams, setSearchParams]);

  const closeWorkflowDetail = () => {
    setDetailOpen(false);
    if (!searchParams.has('instance_id')) return;
    const next = new URLSearchParams(searchParams);
    next.delete('instance_id');
    setSearchParams(next, { replace: true });
  };

  const text = query.trim().toLowerCase();
  const hasFilters = Boolean(text || formFilter);
  const clearFilters = () => {
    setQuery('');
    setFormFilter(undefined);
    searchInput.current?.focus();
  };
  const matches = useMemo(() => !hasFilters ? sourceItems : sourceItems.filter(item => {
    if (formFilter && item.form?.id !== formFilter) return false;
    if (!text) return true;
    return [item.title, item.summary, item.form?.name, item.form?.code, item.application?.name,
      item.workflow?.id, item.record?.id, ...(item.fields || []).map(field => displayWorkflowValue(field, field.value))]
      .some(value => String(value || '').toLowerCase().includes(text));
  }), [sourceItems, hasFilters, formFilter, text]);
  // An item can belong to several views. Keep each authorized submission once in the summary.
  const view = sourceScoped ? 'all' : activeTab;
  const showUpdateTime = !sourceScoped && activeTab === 'all';
  const timeLabel = showUpdateTime ? '更新时间' : activeTab === 'initiated' ? '创建时间' : '申请时间';
  const filteredItems = view === 'all' ? matches : matches.filter(item => item.views?.includes(view));
  const total = view === 'all' ? sourceItems.length : sourceItems.filter(item => item.views?.includes(view)).length;
  const selectedItem = sourceItems.find((item) => item.id === selectedId);
  const selectedStatus = selectedItem && workspaceStatus(selectedItem, dataset.forms);
  const canApproveSelectedItem = Boolean(selectedItem?.can_approve && selectedItem.workflow?.id);

  // A refresh can remove the action while keeping the same row and detail open.
  useLayoutEffect(() => {
    if (!canApproveSelectedItem && !approvalLoading && approvalDialog.current) invalidateApproval();
  }, [canApproveSelectedItem, approvalLoading]);

  const countByTab = (tab: InboxTab) => tab === 'all' ? matches.length : matches.filter(item => item.views?.includes(tab)).length;

  const switchTab = (key: string) => {
    const nextParams = new URLSearchParams(searchParams);
    nextParams.set('tab', key);
    nextParams.delete('section');
    nextParams.delete('instance_id');
    setInstanceNotice('');
    setSearchParams(nextParams);
    setSelectedId(undefined);
    setDetailOpen(false);
  };

  const openWorkflowDetail = (record: WorkflowBusinessItem) => {
    setSelectedId(record.id);
    setDetailOpen(true);
  };

  const openSourceRecord = (item: WorkflowBusinessItem) => {
    if (item.route_path) navigate(item.route_path);
  };

  const handleWorkflowAction = (action: 'approve' | 'reject') => {
    if (!canApproveSelectedItem || !selectedItem?.workflow?.id || approvalLoading || loading || loadError) return;
    const item = selectedItem;
    const session = detailSession.current;
    const isCurrentDetail = () => session === detailSession.current;
    const commentRef = createRef<any>();
    approvalDialog.current = Modal.confirm({
      title: action === 'approve' ? '审批通过' : '驳回申请',
      content: (
        <div style={{ marginTop: 12 }}>
          <Typography.Text type="secondary">{item.title}</Typography.Text>
          <Input.TextArea
            ref={commentRef}
            rows={3}
            placeholder={action === 'reject' ? '请填写驳回理由（必填）' : '审批意见（可选）'}
            style={{ marginTop: 12 }}
          />
        </div>
      ),
      okText: action === 'approve' ? '通过' : '驳回',
      okButtonProps: { danger: action === 'reject' },
      cancelText: '取消',
      onOk: async () => {
        if (!isCurrentDetail()) return;
        const comment = commentRef.current?.resizableTextArea?.textArea?.value
          ?? commentRef.current?.input?.value
          ?? '';
        if (action === 'reject' && !String(comment).trim()) {
          message.warning('请填写驳回理由');
          throw new Error('请填写驳回理由');
        }
        setApprovalLoading(action);
        try {
          const response = await wfApproveOrReject(item.workflow!.id, {
            action, comment, expected_node_id: item.workflow!.current_node_id, expected_step: item.workflow!.current_step,
          });
          if (!isCurrentDetail()) return;
          const status = (response.data?.data ?? response.data)?.status;
          message.success(action === 'approve' ? '审批已通过' : status === 'pending' ? '已驳回并流转至配置节点' : '已驳回申请');
          // wfApproveOrReject broadcasts synchronously before its success promise resolves.
          await notificationRefresh.current;
          if (!isCurrentDetail()) return;
          closeWorkflowDetail();
          setSelectedId(undefined);
        } catch (error) {
          if (!isCurrentDetail()) return;
          const failure = actionError(error);
          message.error(failure.message);
          if (failure.status === 409 || failure.status === 403 || failure.status === 400) await loadItems();
          if (isCurrentDetail()) throw error;
        } finally {
          if (isCurrentDetail()) setApprovalLoading(null);
        }
      },
    });
  };

  const renderWorkflowDetail = () => {
    if (!selectedItem || !selectedStatus) return null;

    const fields = selectedItem.fields || [];
    const saved = selectedStatus.key === 'saved';
    const objectAction = selectedItem.route_path?.startsWith('/data-center/objects?');
    const metaFields = [
      ...(!objectAction ? [
        { label: '所属应用', value: selectedItem.application?.name || '未绑定应用' },
        { label: '业务表单', value: selectedItem.form?.name || '未绑定表单' },
      ] : []),
      { label: '发起人', value: initiatorLabel(selectedItem) || '—' },
      objectAction ? { label: '申请编号', value: `#${selectedItem.workflow?.id}` }
        : { label: '记录编号', value: selectedItem.record?.id ? `#${selectedItem.record.id}` : '-' },
      ...(saved ? [
        { label: '填报方式', value: selectedStatus.description },
        { label: '保存时间', value: formatTime(selectedItem.updated_at || selectedItem.created_at) },
      ] : [
        { label: '当前节点', value: selectedItem.current_node || selectedStatus.description },
        { label: '当前处理人', value: currentAssigneeLabel(selectedItem) },
      ]),
    ];
    const detailFields = fields.map((field) => ({
      ...field,
      label: field.label || field.field_name,
      value: fieldNewValue(field),
    }));
    const approvals = selectedItem.workflow?.approvals || [];
    const currentNodeId = selectedItem.workflow?.current_node_id;
    const currentNodeName = selectedItem.current_node || selectedStatus.label;
    const currentPendingApprovals = approvals.filter(approval =>
      currentNodeId && approval.node_id === currentNodeId && !approval.action && !approval.acted_at
    );
    const pendingNames = currentPendingApprovals.map(approval => approval.approver_name).filter(Boolean);
    const currentAssignees = currentAssigneeLabel(selectedItem);
    const waitingFor = currentAssignees === '-' ? pendingNames.join('、') : currentAssignees;
    const timelineItems = saved ? [] : [
      {
        color: `var(--mf-${selectedStatus.tone})`,
        children: (
          <div className="workflow-step-item">
            <strong>{currentNodeName}</strong>
            {currentPendingApprovals.length > 0 && <span>{waitingFor ? `等待 ${waitingFor} 处理` : '等待处理'}</span>}
          </div>
        ),
      },
      ...approvals.filter(approval => !currentPendingApprovals.includes(approval)).map((approval) => ({
        color: approval.action === 'reject' ? 'var(--mf-danger)' : approval.action ? 'var(--mf-success)' : 'var(--mf-muted)',
        children: (
          <div className="workflow-step-item">
            <strong>{currentNodeId && approval.node_id === currentNodeId ? currentNodeName : approval.node_id || '审批节点'}</strong>
            <span>{approval.action ? `${approval.approver_name || '处理人'} ${actionLabel(approval.action)} · ${formatTime(approval.acted_at)}` : `等待 ${approval.approver_name || '处理人'} 处理`}</span>
            {approval.comment && <span>意见：{approval.comment}</span>}
          </div>
        ),
      })),
    ];

    return (
      <div className="workflow-detail-content">
        <Tabs
          className="workflow-detail-tabs"
          items={[
            {
              key: 'form',
              label: objectAction ? '申请依据' : '表单数据',
              children: (
                <div className="workflow-tab-page">
                  <section className="workflow-business-sheet">
                    {detailFields.length > 0 && <div className="workflow-business-sheet-grid">
                      {detailFields.map((field) => (
                        <div className="workflow-business-sheet-cell" key={field.label}>
                          <span className="workflow-business-sheet-label">
                            {field.required ? <em>*</em> : null}
                            {field.label}
                          </span>
                          {renderBusinessFieldValue(field)}
                        </div>
                      ))}
                    </div>}
                    <div className="workflow-business-sheet-grid">
                      {metaFields.map(field => <div className="workflow-business-sheet-cell" key={field.label}>
                        <span className="workflow-business-sheet-label">{field.label}</span>
                        <div className="workflow-business-sheet-value"><strong>{field.value}</strong></div>
                      </div>)}
                    </div>
                  </section>
                </div>
              ),
            },
            ...(saved ? [] : [{
              key: 'progress',
              label: '流程进度',
              children: (
                <div className="workflow-tab-page">
                  <div className="workflow-progress-card">
                    <div className="workflow-form-section-title">审批记录</div>
                    <p className="workflow-progress-updated">更新于 {formatTime(selectedItem.updated_at || selectedItem.created_at)}</p>
                    <Timeline items={timelineItems} />
                  </div>

                </div>
              ),
            }]),
          ]}
        />
        {canApproveSelectedItem && (
          <div className="workflow-detail-approval-actions">
            <Button
              danger
              icon={<CloseOutlined />}
              loading={approvalLoading === 'reject'}
              disabled={Boolean(approvalLoading || loadError || loading)}
              onClick={() => handleWorkflowAction('reject')}
            >
              驳回
            </Button>
            <Button
              type="primary"
              icon={<CheckCircleOutlined />}
              loading={approvalLoading === 'approve'}
              disabled={Boolean(approvalLoading || loadError || loading)}
              onClick={() => handleWorkflowAction('approve')}
            >
              通过
            </Button>
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="workflow-page workflow-approval-page">
      {sourceScoped && <Alert style={{ marginBottom: 16 }} type="info" showIcon message="历史申请的原流程记录" description="此处只显示对应来源记录的流程。没有审批实例的历史申请不会自动生成新审批。" action={<Button onClick={() => setSearchParams({ tab: 'initiated' })}>返回我的申请</Button>} />}

      {instanceNotice && <Alert style={{ marginBottom: 16 }} type="warning" showIcon message={instanceNotice} />}
      {loadError && <Alert type={loaded ? 'warning' : 'error'} showIcon
        message={loaded ? '刷新失败，当前显示上次加载的审批任务。' : '审批任务读取失败'}
        description={loadError} action={<Button disabled={loading} onClick={loadItems}>重试</Button>} />}

      <section className="workflow-inbox" aria-label="流程与待办">
        {!sourceScoped && <Tabs
          className="workflow-approval-tabs"
          tabBarGutter={0}
          activeKey={activeTab}
          onChange={switchTab}
          items={approvalTabs.map((item) => {
            const count = countByTab(item.key);
            return { key: item.key, label: (
              <span className="workflow-approval-tab-label">
                <span>{item.label}</span>
                <span className="workflow-approval-tab-count" aria-hidden={!loaded}>{loaded ? count : '—'}</span>
              </span>
            ) };
          })}
        />}

        <div role="search" className="workflow-approval-filters">
          <Input ref={searchInput} aria-label="搜索申请" allowClear prefix={<SearchOutlined />} placeholder="搜索记录、表单或编号" value={query} onChange={event => setQuery(event.target.value)} />
          <Select aria-label="来源表单" allowClear showSearch optionFilterProp="label" placeholder="所有来源表单" value={formFilter} onChange={setFormFilter} options={dataset.forms.map(form => ({ value: form.id, label: form.name }))} />
          <RefreshButton busy={loading} onRefresh={loadItems} />
          <Button type="link" onClick={() => navigate('/')}>返回工作台</Button>
        </div>

        {loaded && hasFilters && <div className="workflow-match-summary">
          <span role="status">匹配 {filteredItems.length} 条，共 {total} 条</span>
          <Button size="small" type="link" onClick={clearFilters}>清除筛选</Button>
        </div>}

        <div className="workflow-approval-list" aria-busy={loading}>
          {!firstLoad && filteredItems.length > 0 && (
            <div className="workflow-ledger-head" aria-hidden="true">
              <span>事项</span>
              <span>发起人</span>
              <span>{timeLabel}</span>
              <span>状态</span>
              <span>操作</span>
            </div>
          )}
          {firstLoad ? (
            <div className="workflow-empty-state" role="status">正在加载流程记录…</div>
          ) : filteredItems.length ? filteredItems.map((item) => {
            const initiator = initiatorLabel(item);
            const status = workspaceStatus(item, dataset.forms);
            const formName = item.form?.name;
            const formPrefix = formName ? `${formName} - ` : '';
            const title = formPrefix && item.title.startsWith(formPrefix)
              ? item.title.slice(formPrefix.length) || item.title
              : item.title;
            return (
              <button type="button" className="workflow-inbox-row" aria-current={item.id === selectedId || undefined} key={item.id} onClick={() => openWorkflowDetail(item)}>
                <span className="workflow-inbox-request">
                  <strong className="workflow-inbox-title">{title}</strong>
                  {formName && formName !== title && <span className="workflow-inbox-source">{formName}</span>}
                </span>
                <span className="workflow-inbox-meta"><span>发起人</span>{initiator || '—'}</span>
                <span className="workflow-inbox-meta workflow-inbox-time">
                  <span>{timeLabel}</span>
                  {formatTime(showUpdateTime ? item.updated_at || item.created_at : item.created_at || item.updated_at)}
                </span>
                <span className="workflow-inbox-status" data-status={status.key} data-tone={status.tone}>{status.label}</span>
                <span className="workflow-inbox-action">
                  {item.can_approve && item.workflow?.id ? '处理' : '查看详情'}
                  <RightOutlined aria-hidden="true" />
                </span>
              </button>
            );
          }) : (
            !loadError && (hasFilters && total > 0
              ? <StateBlock kind="no-match" title="没有匹配的记录" description="试试其他关键词或来源表单。" />
              : <StateBlock kind="empty" title={sourceScoped ? '没有可查看的原流程记录' : emptyTitles[activeTab]}
                  description={!sourceScoped && activeTab === 'initiated' ? '新申请可从对应业务表单发起。' : undefined} />)
          )}
        </div>
      </section>

      <Drawer
        className="workflow-detail-drawer workflow-approval-drawer"
        closable={{ placement: 'end' }}
        title={selectedItem && selectedStatus ? (
          <div className="workflow-approval-drawer-heading">
            <span>{selectedItem.title}</span>
            <span className="workflow-approval-status" data-status={selectedStatus.key} data-tone={selectedStatus.tone}>
              {selectedStatus.label}
            </span>
          </div>
        ) : '流程详情'}
        width="min(560px, calc(100vw - 12px))"
        placement="right"
        open={detailOpen && Boolean(selectedItem)}
        onClose={closeWorkflowDetail}
        extra={selectedItem ? (
          <Space size={6}>
            <Button size="small" disabled={!selectedItem.route_path} onClick={() => openSourceRecord(selectedItem)}>
              {selectedItem.route_path?.startsWith('/data-center/objects?') ? '查看对象' : '打开表单'}
            </Button>
          </Space>
        ) : null}
      >
        {renderWorkflowDetail()}
      </Drawer>
    </div>
  );
}
