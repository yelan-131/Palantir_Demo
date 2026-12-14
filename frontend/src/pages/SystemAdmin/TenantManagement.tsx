import ShortFormDrawer from '@/components/ShortFormDrawer';
import { useDiscardChanges, useFormChanges } from '@/hooks/useDiscardChanges';
import { PropertyGroup, PropertyInspectorHeader } from '@/components/PropertyInspector';
import InspectorTabs from '@/components/PropertyInspector/InspectorTabs';
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import {
  Alert,
  Button,
  Collapse,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Pagination,
  Progress,
  Select,
  Skeleton,
  Space,
  Spin,
  Tag,
  Typography,
  message,
} from 'antd';
import type { FormInstance } from 'antd';
import {
  AppstoreOutlined,
  BankOutlined,
  CloseOutlined,
  CopyOutlined,
  DatabaseOutlined,
  EditOutlined,
  LinkOutlined,
  MailOutlined,
  PlusOutlined,
  ReloadOutlined,
  SaveOutlined,
  SendOutlined,
  TeamOutlined,
} from '@/components/Icon/ant';
import {
  PlatformTenantDetail,
  PlatformTenantInvite,
  PlatformTenantItem,
  PlatformTenantUpdatePayload,
  TenantStatus,
  platformCreateTenant,
  platformCreateTenantInvite,
  platformCreateTenantPasswordReset,
  platformGetTenant,
  platformListTenants,
  platformResendTenantInvite,
  platformRevokeTenantInvite,
  platformUpdateTenant,
} from '@/services/api';
import { formatServerDateTime } from '@/utils/dateTime';
import { inviteStatusLabel, TenantAuditGroups, TenantMembersGroups } from './TenantActivityPanels';
import { useVisibleElementWidth } from './useVisibleElementWidth';
import './tenantFormDialog.css';
import './tenantConfiguration.css';
import './tenantDirectory.css';

const statusColor: Record<TenantStatus, string> = {
  active: 'green',
  suspended: 'orange',
  archived: 'default',
};

const statusLabel: Record<TenantStatus, string> = {
  active: '启用',
  suspended: '停用',
  archived: '归档',
};

const onboardingLabel: Record<PlatformTenantItem['onboardingStatus'], string> = {
  uninvited: '未邀请',
  pending: '待管理员激活',
  ready: '已开通',
};

const lifecycleLabel: Record<TenantStatus, string> = {
  active: '恢复使用',
  suspended: '停用租户',
  archived: '归档租户',
};

const splitDomains = (value?: string): string[] =>
  (value || '')
    .split(/[\s,;，；]+/)
    .map((item) => item.trim().replace(/^@/, '').toLowerCase())
    .filter(Boolean);

const formatTime = (value?: string | null) => formatServerDateTime(value);

const tenantErrors: Record<string, string> = {
  'Tenant slug already exists': '租户标识已被使用，请换一个',
  'Duplicate tenant domain': '邮箱域名重复，请检查后提交',
  'Invalid tenant email domain': '请输入有效的邮箱域名',
  'Admin email domain must belong to the tenant': '首位管理员的邮箱须使用已填写的租户域名',
  'Enter a valid invite email address': '请输入有效的邀请邮箱',
  'User already exists': '该邮箱在此租户已有启用的账号',
  'Use the latest invite to resend': '该邀请已被替换，请刷新后重发最新邀请',
  'The platform tenant cannot be suspended or archived': '平台租户受保护，无法停用或归档',
  'A reason is required to change the tenant status': '请填写操作原因',
};

const getApiError = (error: unknown, fallback: string) => {
  const detail = (error as any)?.response?.data?.detail;
  if (typeof detail !== 'string') return fallback;
  const domainConflict = detail.match(/^Tenant domain already exists: (.+)$/);
  return domainConflict ? `邮箱域名 ${domainConflict[1]} 已被其他租户使用` : tenantErrors[detail] || fallback;
};

const loginPath = (slug: string) => `/login?tenant=${encodeURIComponent(slug)}`;

function OnboardingTag({ tenant }: { tenant: PlatformTenantItem }) {
  const status = tenant.onboardingStatus;
  return <Tag color={status === 'ready' ? 'green' : status === 'pending' ? 'blue' : undefined}>{onboardingLabel[status]}</Tag>;
}

function TenantListStatus({ state, label }: { state: TenantStatus | PlatformTenantItem['onboardingStatus']; label: string }) {
  return <span className="tenant-list-status" data-state={state}>{label}</span>;
}

function TenantDirectoryRow({ tenant, position, selected, showSummary, onSelect }: {
  tenant: PlatformTenantItem;
  position: number;
  selected: boolean;
  showSummary: boolean;
  onSelect: (trigger: HTMLButtonElement) => void;
}) {
  const id = useId();
  const { name, slug, status, onboardingStatus } = tenant;
  const isPlatformTenant = tenant.id === 1;
  const descriptionIds = [`${id}-sequence`, isPlatformTenant && `${id}-kind`, `${id}-key`, `${id}-states`, showSummary && `${id}-summary`];
  const domains = showSummary ? tenant.domains?.map(({ domain }) => domain).join('、') || '未绑定' : '';
  const usage = showSummary ? [
    `用户 ${formatCount(tenant.usage?.users ?? 0)}`,
    `应用 ${formatCount(tenant.usage?.applications ?? 0)}`,
    `记录 ${formatCount(tenant.usage?.dynamicRecords ?? 0)}`,
    `待邀 ${formatCount(tenant.pendingInvitesCount ?? 0)}`,
  ].join(' · ') : '';
  const lastLogin = showSummary ? formatTime(tenant.lastLoginAt) : '';

  return (
    <button
      type="button"
      className="tenant-directory-row"
      data-tenant-id={tenant.id}
      aria-current={selected || undefined}
      aria-labelledby={`${id}-name`}
      aria-describedby={descriptionIds.filter(Boolean).join(' ')}
      onClick={(event) => onSelect(event.currentTarget)}
    >
      <span className="tenant-directory-sequence ui-num" id={`${id}-sequence`}>
        <span className="tenant-directory-sr-only">序号</span>
        {position}
      </span>
      <span className="tenant-directory-identity">
        <span className="tenant-directory-icon"><BankOutlined aria-hidden="true" /></span>
        <span className="tenant-directory-name">
          <strong className="tenant-directory-truncate" id={`${id}-name`} title={name}>{name}</strong>
          {isPlatformTenant && <Tag id={`${id}-kind`}>平台租户</Tag>}
        </span>
      </span>
      <span className="tenant-directory-key" id={`${id}-key`}>
        <span className="tenant-directory-sr-only">租户标识</span>
        <span className="tenant-directory-truncate" title={slug}>{slug}</span>
      </span>
      <span className="tenant-directory-states" id={`${id}-states`}>
        <span className="tenant-directory-state">
          <span className="tenant-directory-sr-only">可用状态</span>
          <TenantListStatus state={status} label={statusLabel[status] || status} />
        </span>
        <span className="tenant-directory-state">
          <span className="tenant-directory-sr-only">开通进度</span>
          <TenantListStatus state={onboardingStatus} label={onboardingLabel[onboardingStatus]} />
        </span>
      </span>
      {showSummary && (
        <span className="tenant-directory-summary" id={`${id}-summary`}>
          <span className="tenant-directory-truncate" title={domains}>{domains}</span>
          <span className="tenant-directory-truncate" title={usage}>{usage}</span>
          <span className="tenant-directory-truncate" title={lastLogin}>{lastLogin}</span>
        </span>
      )}
    </button>
  );
}

const limitValue = (value: unknown): number | null | undefined => {
  if (value === null) return null;
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : undefined;
};

const tenantQuotas = [
  { key: 'users', label: '用户', fieldLabel: '用户上限', max: 100000, icon: TeamOutlined },
  { key: 'applications', label: '应用', fieldLabel: '应用上限', max: 10000, icon: AppstoreOutlined },
  { key: 'dynamicRecords', label: '动态记录', fieldLabel: '动态记录上限', max: 100000000, icon: DatabaseOutlined },
] as const;

const tenantLanguages = [
  { label: '简体中文', value: 'zh-CN' },
  { label: 'English', value: 'en-US' },
];

type TenantQuotaKey = (typeof tenantQuotas)[number]['key'];
type TenantDetailTab = 'overview' | 'configuration' | 'members' | 'audit';

const tenantEditLabels: Partial<Record<TenantDetailTab, string>> = {
  overview: '编辑租户属性',
  configuration: '编辑配置',
};

const tenantLimit = (tenant: PlatformTenantItem, key: TenantQuotaKey) =>
  limitValue((tenant.effectiveLimits ?? tenant.limits)?.[key]);

const formatCount = new Intl.NumberFormat('zh-CN').format;

interface TenantFormValues {
  name: string;
  slug?: string;
  admin_email?: string;
  domains?: string;
  config_brandName?: string;
  config_defaultLanguage?: string;
  limits?: Partial<Record<TenantQuotaKey, number | null>>;
}

function tenantEditValues(tenant: PlatformTenantDetail): TenantFormValues {
  return {
    name: tenant.name,
    domains: tenant.domains?.map(({ domain }) => domain).join('\n'),
    config_brandName: typeof tenant.config?.brandName === 'string' ? tenant.config.brandName : undefined,
    config_defaultLanguage: typeof tenant.config?.defaultLanguage === 'string' ? tenant.config.defaultLanguage : undefined,
    limits: {
      users: tenantLimit(tenant, 'users'),
      applications: tenantLimit(tenant, 'applications'),
      dynamicRecords: tenantLimit(tenant, 'dynamicRecords'),
    },
  };
}

function tenantSettingsChanges(values: TenantFormValues, initial: TenantFormValues): PlatformTenantUpdatePayload {
  const changes: PlatformTenantUpdatePayload = {};
  const name = values.name?.trim() ?? '';
  const brandName = (values.config_brandName ?? '').trim();
  const defaultLanguage = values.config_defaultLanguage;
  const domains = splitDomains(values.domains);

  if (name !== initial.name.trim()) changes.name = name;
  if (brandName !== (initial.config_brandName ?? '').trim()) changes.config = { brandName };
  if (defaultLanguage !== undefined && defaultLanguage !== initial.config_defaultLanguage) {
    changes.config = { ...changes.config, defaultLanguage };
  }
  if (domains.join('\n') !== splitDomains(initial.domains).join('\n')) changes.domains = domains;

  for (const { key } of tenantQuotas) {
    const value = values.limits?.[key] ?? null;
    if (value !== (initial.limits?.[key] ?? null)) changes.limits = { ...changes.limits, [key]: value };
  }
  return changes;
}

export default function TenantManagement({ active }: { active: boolean }) {
  const [tenants, setTenants] = useState<PlatformTenantItem[]>([]);
  const [query, setQuery] = useState('');
  const [tenantPage, setTenantPage] = useState(1);
  const [tenantPageSize, setTenantPageSize] = useState(100);
  const [selectedTenantId, setSelectedTenantId] = useState<number | null>(null);
  const [detail, setDetail] = useState<PlatformTenantDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState('');
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [detailTab, setDetailTab] = useState<TenantDetailTab>('overview');
  const [createOpen, setCreateOpen] = useState(false);
  const [editBaseline, setEditBaseline] = useState<TenantFormValues | null>(null);
  const [editDirty, setEditDirty] = useState(false);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [lifecycleTarget, setLifecycleTarget] = useState<TenantStatus | null>(null);
  const [inviteAction, setInviteAction] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [recentInvite, setRecentInvite] = useState<PlatformTenantInvite>();
  const workbench = useRef<HTMLDivElement>(null);
  const workbenchWidth = useVisibleElementWidth(workbench);
  // Keep the directory and the properties panel side by side when space allows.
  const dockDetail = workbenchWidth >= 820;
  const tenantList = useRef<HTMLDivElement>(null);
  const dockedDetail = useRef<HTMLElement>(null);
  const detailTrigger = useRef<HTMLElement | null>(null);
  const currentTenantId = useRef<number | null>(null);
  const defaultSelectionHandled = useRef(false);
  const detailRequest = useRef(0);
  const detailInspector = useRef<HTMLDivElement>(null);
  const editButton = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  const slugTouched = useRef(false);
  const fallbackSlug = useRef('');
  const [createForm] = Form.useForm<TenantFormValues>();
  const [editForm] = Form.useForm<TenantFormValues>();
  const [inviteForm] = Form.useForm();
  const [lifecycleForm] = Form.useForm<{ reason: string }>();

  const loadTenants = useCallback(async () => {
    setLoading(true);
    setListError('');
    try {
      const res = await platformListTenants();
      const rows = res.data?.data || [];
      setTenants(rows);
      return rows;
    } catch (error) {
      setListError(getApiError(error, '加载租户列表失败'));
    } finally {
      setLoading(false);
    }
  }, []);

  const searchTerm = query.trim().toLowerCase();
  const filteredTenants = useMemo(() => {
    if (!searchTerm) return tenants;
    return tenants.filter((tenant) => (
      [tenant.name, tenant.slug, ...(tenant.domains ?? []).map(({ domain }) => domain)]
        .some((value) => value.toLowerCase().includes(searchTerm))
    ));
  }, [searchTerm, tenants]);
  const currentPage = Math.min(tenantPage, Math.max(1, Math.ceil(filteredTenants.length / tenantPageSize)));
  const pageStart = (currentPage - 1) * tenantPageSize;
  const pagedTenants = filteredTenants.slice(pageStart, pageStart + tenantPageSize);

  const loadDetail = useCallback(async (tenantId: number) => {
    const request = ++detailRequest.current;
    setDetailLoading(true);
    setDetailError('');
    try {
      const res = await platformGetTenant(tenantId);
      if (request === detailRequest.current) setDetail(res.data?.data || null);
    } catch (error) {
      if (request === detailRequest.current) setDetailError(getApiError(error, '加载租户详情失败'));
    } finally {
      if (request === detailRequest.current) setDetailLoading(false);
    }
  }, []);

  useRequestEffect(() => {
    void loadTenants();
  }, [loadTenants]);

  const firstTenantId = filteredTenants[0]?.id;
  useEffect(() => {
    if (!dockDetail || firstTenantId === undefined || defaultSelectionHandled.current) return;
    defaultSelectionHandled.current = true;
    currentTenantId.current = firstTenantId;
    setSelectedTenantId(firstTenantId);
    void loadDetail(firstTenantId);
  }, [dockDetail, firstTenantId, loadDetail]);

  useEffect(() => {
    if (dockDetail && selectedTenantId !== null && detailTrigger.current) dockedDetail.current?.focus();
  }, [dockDetail, selectedTenantId]);

  const editGuard = useDiscardChanges({
    open: active && Boolean(editBaseline), dirty: editDirty, busy: saving, onDiscard: () => closeEdit(),
  });
  const leaveDetail = editGuard.requestDiscard;
  const createChanges = useFormChanges();
  const createGuard = useDiscardChanges({
    open: active && createOpen, dirty: createChanges.dirty, busy: saving, onDiscard: () => setCreateOpen(false),
  });
  const inviteChanges = useFormChanges();

  const changeDetailTab = (tab: TenantDetailTab) => {
    detailInspector.current?.querySelector('.ant-tabs-content-holder')?.scrollTo({ top: 0 });
    setDetailTab(tab);
  };

  const openDetail = (tenant: PlatformTenantItem, trigger?: HTMLElement) => {
    if (saving || tenant.id === currentTenantId.current) return;
    leaveDetail(() => {
      defaultSelectionHandled.current = true;
      detailTrigger.current = trigger ?? null;
      currentTenantId.current = tenant.id;
      setEditBaseline(null);
      setEditDirty(false);
      setDetail(null);
      setRecentInvite(tenant.adminInvite);
      setDetailTab('overview');
      setSelectedTenantId(tenant.id);
      void loadDetail(tenant.id);
    }, '切换租户会丢弃当前详情中尚未保存的修改。');
  };

  const refreshCurrent = async () => {
    const tenantId = currentTenantId.current;
    await Promise.all([loadTenants(), tenantId !== null ? loadDetail(tenantId) : undefined]);
  };

  const copyText = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      message.success('链接已复制');
    } catch {
      message.warning('浏览器不允许自动复制，请手动复制链接');
    }
  };

  const showInviteLink = (invite?: PlatformTenantInvite) => {
    const url = invite?.inviteUrl;
    if (!invite || !url) return;
    Modal.info({
      title: '邀请链接已生成',
      width: 720,
      content: (
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Typography.Text type="secondary">
            {invite.email} / {invite.role}，邮件{invite.emailDelivered ? '已发送' : '未发送，开发环境可复制链接'}。
          </Typography.Text>
          <Input value={url} aria-label="邀请链接" readOnly suffix={<Button size="small" aria-label="复制邀请链接" icon={<CopyOutlined />} onClick={() => copyText(url)} />} />
        </Space>
      ),
    });
  };

  const showResetLink = (resetUrl?: string, emailDelivered?: boolean) => {
    if (!resetUrl) return;
    Modal.info({
      title: '密码重置链接已生成',
      width: 720,
      content: (
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Typography.Text type="secondary">邮件{emailDelivered ? '已发送' : '未发送，开发环境可复制链接'}。</Typography.Text>
          <Input value={resetUrl} readOnly suffix={<Button size="small" icon={<CopyOutlined />} onClick={() => copyText(resetUrl)} />} />
        </Space>
      ),
    });
  };

  const openCreate = () => {
    slugTouched.current = false;
    fallbackSlug.current = `workspace-${Date.now().toString(36)}`;
    createForm.resetFields();
    createForm.setFieldsValue({
      config_brandName: 'ManuFoundry',
      config_defaultLanguage: 'zh-CN',
    });
    createChanges.capture(createForm.getFieldsValue(true));
    setCreateOpen(true);
  };

  const suggestSlug = (changes: { name?: string; slug?: string }) => {
    if ('slug' in changes) slugTouched.current = true;
    if (changes.name === undefined || slugTouched.current) return;
    const name = changes.name.trim();
    const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 100).replace(/^-+|-+$/g, '');
    createForm.setFieldValue('slug', name ? slug || fallbackSlug.current : undefined);
  };

  const openEdit = (tenant: PlatformTenantDetail) => {
    const initialValues = tenantEditValues(tenant);
    editForm.resetFields();
    editForm.setFieldsValue(initialValues);
    setEditDirty(false);
    setEditBaseline(initialValues);
    changeDetailTab('configuration');
    requestAnimationFrame(() => detailInspector.current?.querySelector<HTMLElement>('.ant-tabs-tabpane-active .ant-form-item input')?.focus());
  };

  const closeEdit = () => {
    setEditBaseline(null);
    setEditDirty(false);
    requestAnimationFrame(() => {
      const focusTarget = editButton.current ?? detailInspector.current?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]');
      focusTarget?.focus();
    });
  };

  const closeDetail = () => {
    leaveDetail(() => {
      const focusTarget = detailTrigger.current?.isConnected
        ? detailTrigger.current
        : tenantList.current?.querySelector<HTMLButtonElement>('button[aria-current]');
      detailRequest.current += 1;
      currentTenantId.current = null;
      setSelectedTenantId(null);
      setDetail(null);
      setRecentInvite(undefined);
      setEditBaseline(null);
      setEditDirty(false);
      if (dockDetail) requestAnimationFrame(() => focusTarget?.focus());
    }, '关闭租户详情会丢弃尚未保存的修改。');
  };

  const createTenant = async (values: TenantFormValues) => {
    if (saving || !values.slug || !values.admin_email) return;
    setSaving(true);
    try {
      const res = await platformCreateTenant({
        name: values.name.trim(),
        slug: values.slug,
        domains: splitDomains(values.domains),
        admin_email: values.admin_email.trim(),
        config: { brandName: values.config_brandName, defaultLanguage: values.config_defaultLanguage },
      });
      const tenant = res.data.data;
      setCreateOpen(false);
      openDetail(tenant);
      setQuery('');
      const rows = await loadTenants();
      const createdIndex = rows?.findIndex((row) => row.id === tenant.id) ?? -1;
      if (createdIndex >= 0) {
        setTenantPage(Math.floor(createdIndex / tenantPageSize) + 1);
        requestAnimationFrame(() => {
          tenantList.current?.querySelector(`[data-tenant-id="${tenant.id}"]`)?.scrollIntoView({ block: 'nearest' });
        });
      }
      if (tenant.adminInvite?.emailDelivered === false) message.warning('租户已创建，邀请邮件发送失败');
      else message.success('租户已创建，管理员邀请已发送');
    } catch (error) {
      message.error(getApiError(error, '创建租户失败'));
    } finally {
      setSaving(false);
    }
  };

  const updateTenant = async (values: TenantFormValues) => {
    if (saving || !detail || !editBaseline) return;
    const changes = tenantSettingsChanges(values, editBaseline);
    if (!Object.keys(changes).length) {
      closeEdit();
      return;
    }

    setSaving(true);
    try {
      await platformUpdateTenant(detail.id, changes);
      message.success('租户配置已更新');
      closeEdit();
      await refreshCurrent();
    } catch (error) {
      message.error(getApiError(error, '更新租户失败'));
    } finally {
      setSaving(false);
    }
  };

  const changeLifecycle = async ({ reason }: { reason: string }) => {
    if (saving || !detail || !lifecycleTarget) return;
    setSaving(true);
    try {
      await platformUpdateTenant(detail.id, { status: lifecycleTarget, suspended_reason: reason.trim() });
      setLifecycleTarget(null);
      message.success(`租户已${statusLabel[lifecycleTarget]}`);
      await refreshCurrent();
    } catch (error) {
      message.error(getApiError(error, '更新租户状态失败'));
    } finally {
      setSaving(false);
    }
  };

  const openInvite = (tenant?: PlatformTenantItem | PlatformTenantDetail) => {
    const target = tenant || detail;
    if (!target) return;
    if (target.status !== 'active') {
      message.warning('停用或归档租户不能生成邀请');
      return;
    }
    if (selectedTenantId !== target.id) return;
    inviteForm.resetFields();
    inviteForm.setFieldsValue({ role: target.onboardingStatus === 'ready' ? 'member' : 'admin' });
    inviteChanges.capture(inviteForm.getFieldsValue(true));
    setInviteOpen(true);
  };

  const sendInvite = async (values: { email: string; role: 'admin' | 'member' }) => {
    if (saving || !selectedTenantId) return;
    setSaving(true);
    try {
      const res = await platformCreateTenantInvite(selectedTenantId, { email: values.email, role: values.role });
      const invite = res.data.data;
      if (invite.emailDelivered === false) message.warning('邀请已创建，邮件发送失败');
      else message.success('邀请邮件已发送');
      setInviteOpen(false);
      showInviteLink(res.data?.data);
      await refreshCurrent();
    } catch (error) {
      message.error(getApiError(error, '生成邀请失败'));
    } finally {
      setSaving(false);
    }
  };

  const revokeInvite = async (inviteId: number) => {
    if (!selectedTenantId || inviteAction !== null) return;
    setInviteAction(inviteId);
    try {
      await platformRevokeTenantInvite(selectedTenantId, inviteId);
      if (currentTenantId.current === selectedTenantId && recentInvite?.id === inviteId) setRecentInvite(undefined);
      message.success('邀请已撤销');
      await refreshCurrent();
    } catch (error) {
      message.error(getApiError(error, '撤销邀请失败'));
    } finally {
      setInviteAction(null);
    }
  };

  const resendInvite = async (inviteId: number) => {
    if (!selectedTenantId || inviteAction !== null) return;
    setInviteAction(inviteId);
    try {
      const res = await platformResendTenantInvite(selectedTenantId, inviteId);
      if (currentTenantId.current === selectedTenantId) {
        if (detailTab === 'overview') setRecentInvite(res.data.data);
        else showInviteLink(res.data.data);
      }
      if (res.data.data.emailDelivered === false) message.warning('邀请已更新，邮件发送失败');
      else message.success('邀请邮件已重发');
      await refreshCurrent();
    } catch (error) {
      message.error(getApiError(error, '重发邀请失败'));
    } finally {
      setInviteAction(null);
    }
  };

  const createPasswordReset = async (userId: number) => {
    if (!selectedTenantId || detail?.status !== 'active') return;
    try {
      const res = await platformCreateTenantPasswordReset(selectedTenantId, userId);
      if (currentTenantId.current !== selectedTenantId) return;
      message.success('重置链接已生成');
      showResetLink(res.data?.data?.resetUrl, res.data?.data?.emailDelivered);
    } catch (error) {
      message.error(getApiError(error, '生成重置链接失败'));
    }
  };

  const selectedTenant = detail ?? tenants.find((tenant) => tenant.id === selectedTenantId);
  const detailDocked = dockDetail && selectedTenantId !== null;
  const showListSummary = !detailDocked && workbenchWidth >= 960;
  const lifecycleTitle = lifecycleTarget === 'suspended' && detail?.status === 'archived'
    ? '取消归档' : lifecycleTarget && lifecycleLabel[lifecycleTarget];

  const detailTitle = selectedTenant?.name ?? '租户详情';
  const detailActions = (
    <>
      {editBaseline ? (
        <>
          <Button size="small" type="primary" icon={<SaveOutlined />} aria-label="保存租户属性" loading={saving} onClick={() => editForm.submit()}>保存</Button>
          <Button size="small" icon={<CloseOutlined />} aria-label="取消更改" disabled={saving} onClick={editGuard.requestClose}>取消</Button>
        </>
      ) : (
        <>
          {detail && tenantEditLabels[detailTab] && (
            <Button ref={editButton} size="small" icon={<EditOutlined />} aria-label={tenantEditLabels[detailTab]} title={tenantEditLabels[detailTab]} onClick={() => openEdit(detail)}>编辑</Button>
          )}
          {detail && (
            <Button
              size="small"
              type="text"
              icon={<SendOutlined />}
              aria-label="邀请租户用户"
              title="邀请租户用户"
              disabled={saving || detail.status !== 'active'}
              onClick={() => openInvite()}
            />
          )}
          <Button size="small" type="text" aria-label="刷新租户详情" title="刷新租户详情" icon={<ReloadOutlined />} loading={detailLoading} onClick={() => selectedTenantId && loadDetail(selectedTenantId)} />
        </>
      )}
    </>
  );
  const detailContent = (
    <>
      {detailError && <Alert className="tenant-detail-feedback" type="error" showIcon message={detailError} action={<Button onClick={() => selectedTenantId && loadDetail(selectedTenantId)}>重试</Button>} />}
      {detailLoading && !detail && <Spin className="tenant-detail-feedback" aria-label="加载租户详情" />}
      {detail && (
        <div ref={detailInspector} className="tenant-detail-inspector property-inspector" aria-busy={saving}>
          <Form
            name="tenant-properties"
            className="tenant-properties-form"
            form={editForm}
            layout="horizontal"
            colon={false}
            size="small"
            disabled={saving}
            onValuesChange={(_changed, values) => {
              if (editBaseline) setEditDirty(Boolean(Object.keys(tenantSettingsChanges(values, editBaseline)).length));
            }}
            onFinish={updateTenant}
            onFinishFailed={({ errorFields }) => {
              const field = errorFields[0]?.name;
              if (!field) return;
              const groupName = field[0] === 'domains' ? 'domains' : field[0] === 'limits' ? 'limits' : 'profile';
              setDetailTab('configuration');
              requestAnimationFrame(() => {
                const group = detailInspector.current?.querySelector<HTMLDetailsElement>(`details[data-property-section="${groupName}"]`);
                if (group) group.open = true;
                editForm.scrollToField(field, { focus: true, block: 'nearest' });
              });
            }}
          >
            <InspectorTabs
              className="tenant-detail-inspector-tabs"
              aria-label="租户详情分类"
              animated={false}
              activeKey={detailTab}
              onChange={(key) => changeDetailTab(key as TenantDetailTab)}
              items={[
                {
                  key: 'overview', label: '概览', children: <OverviewTab
                    tenant={detail}
                    recentInvite={recentInvite}
                    inviteAction={inviteAction}
                    onCopy={copyText}
                    onInvite={() => openInvite()}
                    onResend={resendInvite}
                    onLifecycle={(status) => { lifecycleForm.resetFields(); setLifecycleTarget(status); }}
                  />,
                },
                {
                  key: 'configuration', label: '配置', forceRender: Boolean(editBaseline), children: (
                    <>
                      <TenantProfileGroup tenant={detail} editing={Boolean(editBaseline)} />
                      <TenantDomainGroup tenant={detail} editing={Boolean(editBaseline)} />
                      <TenantLimitGroups tenant={detail} editing={Boolean(editBaseline)} />
                    </>
                  ),
                },
                {
                  key: 'members', label: '成员', children: (
                    <TenantMembersGroups
                      tenant={detail}
                      onCreate={() => openInvite(detail)}
                      onRevoke={revokeInvite}
                      onResend={resendInvite}
                      inviteAction={inviteAction}
                      onReset={createPasswordReset}
                    />
                  ),
                },
                {
                  key: 'audit', label: '审计', children: (
                    <>
                      <TenantAuditGroups tenant={detail} />
                      <PropertyGroup title="记录信息" defaultOpen={false}>
                        <dl className="tenant-detail-values">
                          <div><dt>租户标识</dt><dd>{detail.slug}</dd></div>
                          <div><dt>创建时间</dt><dd>{formatTime(detail.createdAt)}</dd></div>
                          <div><dt>更新时间</dt><dd>{formatTime(detail.updatedAt)}</dd></div>
                          <div><dt>审计记录总数</dt><dd>{formatCount(detail.usage?.auditLogs ?? 0)}</dd></div>
                        </dl>
                      </PropertyGroup>
                    </>
                  ),
                },
              ].map((item) => ({ ...item, disabled: saving }))}
            />
          </Form>
        </div>
      )}
    </>
  );

  return (
    <div className="tenant-management">
      <div className="identity-directory-toolbar tenant-management-toolbar">
        <Input.Search
          className="identity-directory-search tenant-directory-search"
          aria-label="搜索租户"
          placeholder="搜索租户名称、标识或邮箱域名"
          allowClear
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setTenantPage(1);
            tenantList.current?.scrollTo({ top: 0 });
          }}
        />
        <Space>
          <Button aria-label="刷新租户列表" title="刷新租户列表" icon={<ReloadOutlined />} loading={loading} onClick={loadTenants} />
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>新建租户</Button>
        </Space>
      </div>

      <div ref={workbench} className={`tenant-workbench${detailDocked ? ' is-docked' : ''}`}>
        <section className="identity-directory-list tenant-workbench-list" aria-label="租户列表" aria-busy={loading}>
          {listError && <Alert type="error" showIcon message={listError} action={<Button onClick={loadTenants}>重试</Button>} />}
          <div ref={tenantList} className={`tenant-directory-scroll${showListSummary ? ' has-summary' : ''}`}>
            {pagedTenants.length > 0 ? (
              <>
                <div className="tenant-directory-head" aria-hidden="true">
                  <span className="tenant-directory-sequence-heading">序号</span>
                  <span>租户名称</span>
                  <span>租户标识</span>
                  <span className="tenant-status-heading">可用状态</span>
                  <span className="tenant-status-heading">开通进度</span>
                  {showListSummary && <><span>邮箱域名</span><span>运营摘要</span><span>最近登录</span></>}
                </div>
                <ul className="tenant-directory-rows" role="list">
                  {pagedTenants.map((tenant, index) => (
                    <li key={tenant.id}>
                      <TenantDirectoryRow
                        tenant={tenant}
                        position={pageStart + index + 1}
                        selected={tenant.id === selectedTenantId}
                        showSummary={showListSummary}
                        onSelect={(trigger) => openDetail(tenant, trigger)}
                      />
                    </li>
                  ))}
                </ul>
              </>
            ) : loading ? (
              <Skeleton className="tenant-directory-placeholder" active title={false} paragraph={{ rows: 2 }} />
            ) : !listError && (
              <p className="tenant-directory-placeholder">{searchTerm ? '未找到匹配的租户' : '暂无租户'}</p>
            )}
          </div>
          {pagedTenants.length > 0 && (
            <footer className="tenant-directory-footer">
              <span aria-live="polite">共 {formatCount(filteredTenants.length)} 个租户</span>
              {filteredTenants.length > 20 && (
                <Pagination
                  current={currentPage}
                  pageSize={tenantPageSize}
                  total={filteredTenants.length}
                  size="small"
                  showSizeChanger={{ getPopupContainer: (trigger) => trigger.ownerDocument.body }}
                  pageSizeOptions={[20, 50, 100, 200]}
                  onChange={(page, pageSize) => {
                    setTenantPage(page);
                    setTenantPageSize(pageSize);
                    tenantList.current?.scrollTo({ top: 0 });
                  }}
                />
              )}
            </footer>
          )}
        </section>
        {detailDocked && (
          <aside
            ref={dockedDetail}
            className="tenant-workbench-detail property-inspector"
            aria-label={`租户详情 ${detailTitle}`}
            tabIndex={-1}
          >
            <PropertyInspectorHeader
              title={detailTitle}
              titleAccessory={selectedTenant && <Tag color={statusColor[selectedTenant.status]}>{statusLabel[selectedTenant.status]}</Tag>}
              className="property-inspector-header-compact"
              actions={<>
                {detailActions}
                <Button size="small" type="text" icon={<CloseOutlined />} aria-label="关闭租户详情" title="关闭租户详情" disabled={saving} onClick={closeDetail} />
              </>}
            />
            {detailContent}
          </aside>
        )}
      </div>

      {!dockDetail && (
        <Drawer
          rootClassName="tenant-detail-drawer"
          title={<PropertyInspectorHeader title={detailTitle} context={selectedTenant?.slug} className="property-inspector-header-compact" />}
          open={active && selectedTenantId !== null}
          width="min(400px, 100vw)"
          onClose={closeDetail}
          keyboard={!saving && !editGuard.confirming}
          maskClosable={!saving && !editGuard.confirming}
          extra={<div className="property-inspector-header-actions">{detailActions}</div>}
        >
          {detailContent}
        </Drawer>
      )}

      {editGuard.discardDialog}
      {createGuard.discardDialog}
      <Modal
        className="tenant-form-dialog"
        title="新建租户"
        open={active && createOpen}
        width={720}
        centered
        destroyOnHidden
        cancelText="取消"
        cancelButtonProps={{ autoInsertSpace: false, disabled: saving }}
        okText="创建并发送邀请"
        okButtonProps={{ icon: <SendOutlined /> }}
        onOk={() => createForm.submit()}
        confirmLoading={saving}
        onCancel={createGuard.requestClose} keyboard={!saving && !createGuard.confirming}
        maskClosable={!saving && !createGuard.confirming}
      >
        <TenantCreateForm form={createForm} onFinish={createTenant} onValuesChange={changes => {
          suggestSlug(changes);
          createChanges.track(createForm.getFieldsValue(true));
        }} />
      </Modal>

      <ShortFormDrawer title="邀请租户用户" open={active && inviteOpen} submitText="发送邀请" onSubmit={() => inviteForm.submit()}
        dirty={inviteChanges.dirty} busy={saving} onClose={() => setInviteOpen(false)}>
        <Form form={inviteForm} disabled={saving} layout="vertical" onFinish={sendInvite}
          onValuesChange={() => inviteChanges.track(inviteForm.getFieldsValue(true))}>
          <Form.Item label="租户">{selectedTenant?.name}</Form.Item>
          <Form.Item label="邮箱" name="email" rules={[{ required: true, type: 'email', message: '请输入有效邮箱' }]}>
            <Input placeholder="user@example.com" />
          </Form.Item>
          <Form.Item label="角色" name="role" rules={[{ required: true }]}>
            <Select disabled={selectedTenant?.onboardingStatus !== 'ready'}
              options={[
                { label: '租户管理员', value: 'admin' },
                { label: '普通成员', value: 'member' },
              ]}
            />
          </Form.Item>
        </Form>
      </ShortFormDrawer>

      <Modal
        title={lifecycleTitle}
        open={active && Boolean(lifecycleTarget)}
        okText={lifecycleTitle || undefined}
        okButtonProps={{ danger: lifecycleTarget === 'archived' || (lifecycleTarget === 'suspended' && detail?.status === 'active') }}
        onOk={() => lifecycleForm.submit()}
        confirmLoading={saving}
        onCancel={() => { if (!saving) setLifecycleTarget(null); }}
        destroyOnClose
      >
        <Typography.Paragraph>
          {lifecycleTarget === 'active'
            ? `${detail?.name ?? ''}的成员可以重新登录，系统将恢复邀请和密码重置。`
            : detail?.status === 'archived'
              ? `${detail.name}将从归档转为停用。成员仍无法登录，可在核对配置后恢复使用。`
              : `${detail?.name ?? ''}的成员将无法登录，现有会话停止使用。业务数据和审计记录会保留。`}
        </Typography.Paragraph>
        <Form form={lifecycleForm} layout="vertical" onFinish={changeLifecycle} preserve={false}>
          <Form.Item label="操作原因" name="reason" rules={[{ required: true, whitespace: true, message: '请填写操作原因' }]}>
            <Input.TextArea rows={3} maxLength={500} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}

function OverviewTab({ tenant, recentInvite, inviteAction, onCopy, onInvite, onResend, onLifecycle }: {
  tenant: PlatformTenantDetail;
  recentInvite?: PlatformTenantInvite;
  inviteAction: number | null;
  onCopy: (text: string) => void;
  onInvite: () => void;
  onResend: (inviteId: number) => void;
  onLifecycle: (status: TenantStatus) => void;
}) {
  const invite = tenant.latestAdminInvite;
  const inviteUrl = invite?.status === 'pending' && recentInvite?.id === invite.id ? recentInvite.inviteUrl : undefined;
  const canResend = invite?.status === 'pending' || invite?.status === 'expired';
  const adminNotice = invite?.status === 'expired' ? '管理员邀请已过期'
    : invite?.status === 'revoked' ? '管理员邀请已撤销'
    : invite?.status === 'accepted' ? '当前没有可用管理员' : onboardingLabel[tenant.onboardingStatus];
  return (
    <div className="tenant-detail-overview">
      {tenant.status !== 'active' && (
        <Alert type="warning" showIcon message="租户当前不可用" description={tenant.suspendedReason || '停用或归档后用户无法登录，邀请和密码重置也会被禁止。'} />
      )}
      {tenant.onboardingStatus !== 'ready' && (
        <Alert
          type={invite?.emailDelivered === false || invite?.status === 'expired' ? 'warning' : 'info'}
          showIcon
          message={adminNotice}
          description={(
            <Space direction="vertical" size={8}>
              <Typography.Text>
                {invite ? `${invite.email} · ${inviteStatusLabel[invite.status]}` : '发送邀请，让首位管理员激活账号并接手工作区。'}
              </Typography.Text>
              {invite?.status === 'pending' && (
                <Typography.Text type="secondary">
                  {invite.emailDelivered === false ? '邮件发送失败，可重发邀请。' : invite.emailDelivered ? '邀请邮件已发送。' : '邀请已生成。'}
                  {invite.expiresAt && `有效至 ${formatTime(invite.expiresAt)}`}
                </Typography.Text>
              )}
              {tenant.status === 'active' && (
                <Space wrap>
                  {canResend ? (
                    <Button size="small" loading={inviteAction === invite.id} onClick={() => onResend(invite.id)}>重发邀请</Button>
                  ) : <Button size="small" onClick={onInvite}>邀请管理员</Button>}
                  {inviteUrl && <Button size="small" icon={<CopyOutlined />} onClick={() => onCopy(inviteUrl)}>复制邀请链接</Button>}
                </Space>
              )}
            </Space>
          )}
        />
      )}
      <PropertyGroup title="状态与访问">
        <dl className="tenant-detail-values">
          <div><dt>可用状态</dt><dd><Tag color={statusColor[tenant.status]}>{statusLabel[tenant.status]}</Tag></dd></div>
          <div><dt>开通进度</dt><dd><OnboardingTag tenant={tenant} /></dd></div>
          <div><dt>登录入口</dt><dd>
            <Space wrap size={6}>
              <Typography.Link href={loginPath(tenant.slug)} target="_blank" rel="noopener noreferrer">打开登录页</Typography.Link>
              <Button type="text" size="small" aria-label="复制租户登录入口" icon={<CopyOutlined />} onClick={() => onCopy(new URL(loginPath(tenant.slug), window.location.origin).href)} />
            </Space>
          </dd></div>
          <div><dt>最近登录</dt><dd>{formatTime(tenant.lastLoginAt)}</dd></div>
        </dl>
        {tenant.id !== 1 && (
          <div className="tenant-detail-group-body">
            <Space wrap>
              {tenant.status === 'active' && <Button danger onClick={() => onLifecycle('suspended')}>停用租户</Button>}
              {tenant.status === 'suspended' && <Button onClick={() => onLifecycle('active')}>恢复使用</Button>}
              {tenant.status === 'archived' ? <Button onClick={() => onLifecycle('suspended')}>取消归档</Button>
                : <Button danger onClick={() => onLifecycle('archived')}>归档租户</Button>}
            </Space>
          </div>
        )}
      </PropertyGroup>
      <PropertyGroup title="资源概况">
        <dl className="tenant-overview-counts">
          {tenantQuotas.map(({ key, label }) => <div key={key}><dt>{label}</dt><dd>{formatCount(tenant.usage?.[key] ?? 0)}</dd></div>)}
          <div><dt>表单</dt><dd>{formatCount(tenant.usage?.forms ?? 0)}</dd></div>
          <div><dt>报表</dt><dd>{formatCount(tenant.usage?.reports ?? 0)}</dd></div>
        </dl>
      </PropertyGroup>
    </div>
  );
}

function TenantProfileGroup({ tenant, editing }: { tenant: PlatformTenantDetail; editing: boolean }) {
  const brandName = typeof tenant.config?.brandName === 'string' ? tenant.config.brandName.trim() : '';
  const language = typeof tenant.config?.defaultLanguage === 'string' ? tenant.config.defaultLanguage : '';
  const languageLabel = tenantLanguages.find(({ value }) => value === language)?.label ?? language;

  return (
    <PropertyGroup title="基本资料" section="profile">
      {editing ? <><TenantNameField /><TenantProfileFields /></> : (
        <dl className="tenant-detail-values">
          <div><dt>租户名称</dt><dd>{tenant.name}</dd></div>
          <div><dt>品牌名</dt><dd>{brandName || <span className="tenant-config-muted">未设置</span>}</dd></div>
          <div><dt>默认语言</dt><dd>{languageLabel || <span className="tenant-config-muted">未设置</span>}</dd></div>
        </dl>
      )}
    </PropertyGroup>
  );
}

function TenantLimitGroups({ tenant, editing }: { tenant: PlatformTenantDetail; editing: boolean }) {
  return (
    <>
      {editing && (
        <PropertyGroup title="资源限额" section="limits" hint="清空一项并保存可设为不限。调低限额会限制后续新增，已有数据仍可使用。">
          {tenantQuotas.map(({ key, fieldLabel, max }) => (
            <Form.Item key={key} label={fieldLabel} name={['limits', key]}>
              <InputNumber min={1} max={max} precision={0} placeholder="不限" className="tenant-config-limit-input" />
            </Form.Item>
          ))}
        </PropertyGroup>
      )}
      <PropertyGroup title={editing ? '当前用量与已生效上限' : '资源限额'}>
        <ul className="tenant-config-quotas">
          {tenantQuotas.map(({ key, label, icon: QuotaIcon }) => (
            <li className="tenant-config-quota" key={key}>
              <h4><QuotaIcon />{label}</h4>
              <QuotaUsage label={label} used={tenant.usage?.[key] ?? 0} limit={tenantLimit(tenant, key)} />
            </li>
          ))}
        </ul>
      </PropertyGroup>
    </>
  );
}

function QuotaUsage({ label, used, limit }: { label: string; used: number; limit?: number | null }) {
  const remaining = typeof limit === 'number' ? limit - used : null;
  const ratio = typeof limit === 'number' ? used / limit : null;
  const status = remaining === null ? undefined : remaining <= 0 ? 'danger' : ratio !== null && ratio >= 0.8 ? 'warning' : undefined;
  const statusText = status === 'danger' ? (remaining === 0 ? '已达上限' : '已超上限') : '接近上限';

  return (
    <>
      <dl className="tenant-config-figures">
        <div><dt>已使用</dt><dd className="ui-num">{formatCount(used)}</dd></div>
        <div><dt>上限</dt><dd className={typeof limit === 'number' ? 'ui-num' : undefined}>
          {typeof limit === 'number' ? formatCount(limit) : limit === null ? '不限' : '按平台默认'}
        </dd></div>
      </dl>
      {remaining !== null && ratio !== null && (
        <div className="tenant-config-meter" data-status={status}>
          <div className="tenant-config-meter-caption">
            <span>{remaining < 0 ? `超出 ${formatCount(-remaining)}` : `剩余 ${formatCount(remaining)}`}</span>
            {status && <span className="tenant-config-status">{statusText}</span>}
          </div>
          <Progress
            aria-label={`${label}限额使用率`}
            percent={Math.min(100, Math.floor(ratio * 100))}
            showInfo={false}
            size={['100%', 4]}
            strokeColor={status ? `var(--canon-${status})` : 'var(--canon-info)'}
            trailColor="var(--canon-fill)"
          />
        </div>
      )}
    </>
  );
}

function TenantDomainGroup({ tenant, editing }: { tenant: PlatformTenantDetail; editing: boolean }) {
  return (
    <PropertyGroup title="邮箱域名" section="domains" className="tenant-properties-stacked">
      {editing ? <TenantDomainField /> : (
        <div className="tenant-detail-group-body">
          {tenant.domains?.length ? (
            <Space wrap>
              {tenant.domains.map((item) => <Tag key={item.id} icon={<LinkOutlined />} color={item.isPrimary ? 'blue' : 'default'}>{item.domain}</Tag>)}
            </Space>
          ) : <p className="tenant-config-muted tenant-domain-empty">未绑定。成员可通过租户专属入口登录。</p>}
        </div>
      )}
    </PropertyGroup>
  );
}

function TenantNameField() {
  return (
    <Form.Item label="租户名称" name="name" rules={[{ required: true, whitespace: true, message: '请输入租户名称' }]}>
      <Input maxLength={200} placeholder="例如华东精密制造" />
    </Form.Item>
  );
}

function TenantDomainField() {
  return (
    <Form.Item label="邮箱域名" name="domains" extra="选填。配置后可按邮箱域名识别租户，多个域名用换行或逗号分隔。">
      <Input.TextArea rows={2} placeholder="example.com" />
    </Form.Item>
  );
}

function TenantProfileFields() {
  return (
    <>
      <Form.Item label="品牌名" name="config_brandName">
        <Input placeholder="ManuFoundry" />
      </Form.Item>
      <Form.Item label="默认语言" name="config_defaultLanguage">
        <Select options={tenantLanguages} placeholder="选择默认语言" />
      </Form.Item>
    </>
  );
}

function TenantCreateForm({
  form,
  onFinish,
  onValuesChange,
}: {
  form: FormInstance<TenantFormValues>;
  onFinish: (values: TenantFormValues) => void;
  onValuesChange: (changes: Partial<TenantFormValues>) => void;
}) {
  return (
    <Form
      form={form}
      layout="vertical"
      onFinish={onFinish}
      onValuesChange={onValuesChange}
      scrollToFirstError={{ focus: true, block: 'nearest' }}
    >
      <section aria-labelledby="tenant-create-workspace">
        <h3 className="tenant-create-section-title" id="tenant-create-workspace">工作区信息</h3>
        <div className="tenant-create-workspace-fields">
          <TenantNameField />
          <Form.Item
            label="租户标识"
            name="slug"
            extra="用于专属登录地址，创建前可修改。"
            rules={[
              { required: true, message: '请输入租户标识' },
              { pattern: /^[a-z0-9]+(?:-[a-z0-9]+)*$/, message: '请使用小写字母、数字或单个连字符分隔' },
            ]}
          >
            <Input maxLength={100} placeholder="east-manufacturing" />
          </Form.Item>
        </div>
      </section>
      <section className="tenant-create-invitation" aria-labelledby="tenant-create-invitation">
        <div>
          <h3 className="tenant-create-section-title" id="tenant-create-invitation"><MailOutlined /> 管理员邀请</h3>
          <p id="tenant-create-invitation-description">首位管理员收到邮件后，自行设置密码并激活账号。</p>
        </div>
        <Form.Item
          label="首位管理员邮箱"
          name="admin_email"
          rules={[
            { required: true, whitespace: true, message: '请输入首位管理员邮箱' },
            { type: 'email', transform: (value) => value?.trim(), message: '请输入有效邮箱' },
          ]}
        >
          <Input type="email" autoComplete="off" placeholder="admin@example.com" aria-describedby="tenant-create-invitation-description" />
        </Form.Item>
      </section>
      <Collapse className="tenant-create-advanced" items={[{
        key: 'advanced',
        label: <span className="tenant-create-advanced-label">高级设置 <span>域名、品牌与语言</span></span>,
        forceRender: true,
        children: <><TenantDomainField /><div className="tenant-create-options"><TenantProfileFields /></div></>,
      }]} />
    </Form>
  );
}
