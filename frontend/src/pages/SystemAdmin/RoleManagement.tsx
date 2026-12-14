import { PropertyGroup, PropertyInspectorHeader } from '@/components/PropertyInspector';
import InspectorTabs from '@/components/PropertyInspector/InspectorTabs';
import { isPlatformAdmin, useAuthStore } from '@/stores/authStore';
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { canKeepPreviousResult } from '@/utils/refresh';
import RefreshButton from '@/components/RefreshButton';
import ShortFormDrawer from '@/components/ShortFormDrawer';
import { useListMemory } from '@/hooks/useListMemory';
import { useIdentityEditor, useInspectorFocus } from './useIdentityEditor';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import {
  Button,
  Empty,
  Form,
  Input,
  Pagination,
  Popconfirm,
  Select,
  Skeleton,
  Space,
  Switch,
  Tag,
  Typography,
  message,
} from 'antd';
import { CloseOutlined, DeleteOutlined, EditOutlined, PlusOutlined, SaveOutlined, SafetyCertificateOutlined } from '@/components/Icon/ant';
import {
  adminCreateRole,
  adminDeleteRole,
  adminListUsers,
  adminListRoleTemplates,
  adminListRoles,
  adminSetPermissions,
  adminUpdateRole,
  adminUpdateUser,
  getAISettings,
  updateAISettings,
} from '@/services/api';
import { IdentityDirectory, IdentityDirectoryName } from './IdentityDirectory';
import type { IdentityDirectoryColumn } from './IdentityDirectory';
import { IdentityInspectorValues } from './IdentityInspectorValues';

interface RoleItem {
  id: number;
  name: string;
  label: string;
  description?: string;
}

type RoleFormValues = Pick<RoleItem, 'label' | 'description'> & { template?: string; name?: string };

interface UserItem {
  id: number;
  username: string;
  display_name?: string;
  email?: string;
  is_active: boolean;
  is_admin?: boolean;
  roles?: Array<{ id: number; name: string; label: string }>;
}

const aiCapabilityOptions = [
  { label: '页面问答', value: 'qa' },
  { label: '知识检索', value: 'rag' },
  { label: '业务查询', value: 'business_query' },
  { label: '报告摘要', value: 'report' },
  { label: '生成草稿', value: 'draft' },
  { label: '确认后保存草稿', value: 'save_draft' },
  { label: '发起流程', value: 'workflow' },
  { label: '配置辅助', value: 'config' },
];

const aiDomainOptions = [
  { label: '生产', value: 'production' },
  { label: '质量', value: 'quality' },
  { label: '设备维护', value: 'maintenance' },
  { label: '供应链', value: 'supply-chain' },
  { label: '工作流', value: 'workflow' },
  { label: '低代码', value: 'low-code' },
];

const aiAgentModeOptions = [
  { label: '只读', value: 'readonly' },
  { label: '草稿模式', value: 'draft' },
  { label: '确认后保存或执行', value: 'save_after_confirm' },
  { label: '关闭', value: 'off' },
];

// Existing roles can store either value for the same confirmation mode.
const legacyAIAgentModeOptions = aiAgentModeOptions.map((option) => (
  option.value === 'save_after_confirm' ? { ...option, value: 'confirm' } : option
));

export default function RoleManagement({ active }: { active: boolean }) {
  const [roles, setRoles] = useState<RoleItem[]>([]);
  const [users, setUsers] = useState<UserItem[]>([]);
  const [templates, setTemplates] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [listFailed, setListFailed] = useState(false);
  const [bindingOpen, setBindingOpen] = useState(false);
  const [bindingRole, setBindingRole] = useState<RoleItem | null>(null);
  const [bindingUserIds, setBindingUserIds] = useState<number[]>([]);
  const [bindingSaving, setBindingSaving] = useState(false);
  const [roleOpen, setRoleOpen] = useState(false);
  const [policyTarget, setPolicyTarget] = useState<RoleItem | null>(null);
  const editingPolicy = policyTarget !== null;
  const [policySaving, setPolicySaving] = useState(false);
  const [roleInfo, setRoleInfo] = useState<RoleItem | null>(null);
  const [roleInfoSaving, setRoleInfoSaving] = useState(false);
  const [selectedRoleId, setSelectedRoleId] = useListMemory<number | null>('roles-selection', null);
  const [query, setQuery] = useListMemory('roles-query', '');
  const [rolePage, setRolePage] = useListMemory('roles-page', 1);
  const [rolePageSize, setRolePageSize] = useListMemory('roles-size', 100);
  const roleListScroll = useRef<HTMLDivElement>(null);
  const latestRequest = useRef(0);
  const [roleForm] = Form.useForm<RoleFormValues>();
  const editor = useIdentityEditor({
    tab: 'roles', open: roleOpen || bindingOpen || editingPolicy,
    busy: roleInfoSaving || bindingSaving || policySaving,
    onDiscard: () => {
      setRoleOpen(false);
      setBindingOpen(false);
      setPolicyTarget(null);
    },
  });

  const fetchRoles = useCallback(async (showLoading = true) => {
    const request = ++latestRequest.current;
    if (showLoading) setLoading(true);
    try {
      const [rolesRes, templatesRes, usersRes] = await Promise.all([adminListRoles(), adminListRoleTemplates(), adminListUsers()]);
      if (request !== latestRequest.current) return;
      setRoles(rolesRes.data?.data || []);
      setTemplates(templatesRes.data?.data || []);
      setUsers(usersRes.data?.data || []);
      setListFailed(false);
      return true;
    } catch (error) {
      if (request === latestRequest.current) {
        setListFailed(true);
        if (!canKeepPreviousResult(error)) {
          setPolicyTarget(null);
          setRoles([]);
          setTemplates([]);
          setUsers([]);
        }
        message.error('加载角色管理数据失败');
      }
    } finally {
      if (request === latestRequest.current) setLoading(false);
    }
  }, []);

  useRequestEffect(() => {
    if (active) void fetchRoles(false);
    return () => { latestRequest.current += 1; };
  }, [active, fetchRoles]);

  const openRoleInfo = (role: RoleItem | null) => {
    editor.capture(role ? { label: role.label, description: role.description } : {});
    setRoleInfo(role);
    setRoleOpen(true);
  };

  const saveRoleInfo = async (values: RoleFormValues) => {
    if (roleInfoSaving) return;
    if (roleInfo && !editor.dirty) {
      setRoleOpen(false);
      return;
    }
    setRoleInfoSaving(true);
    try {
      if (roleInfo) {
        const payload = { label: values.label.trim(), description: values.description?.trim() || null };
        await adminUpdateRole(roleInfo.id, payload);
        setRoles(rows => rows.map(row => row.id === roleInfo.id
          ? { ...row, ...payload, description: payload.description ?? undefined } : row));
        editor.markUpdated(roleInfo.id);
        message.success('角色信息已保存');
      } else {
        const template = templates.find((item) => item.key === values.template);
        const response = await adminCreateRole(values);
        const id = response.data?.id;
        if (template?.permissions?.length && id) {
          try {
            await adminSetPermissions({ role_id: id, permissions: template.permissions });
          } catch {
            message.warning('角色已创建，但模板权限未能应用，请核对角色权限。');
            setRoleOpen(false);
            void fetchRoles(false);
            return;
          }
        }
        editor.markUpdated(id);
        message.success('角色已创建');
      }
      setRoleOpen(false);
      void fetchRoles(false);
    } catch {
      message.error(roleInfo ? '保存角色信息失败' : '创建角色失败');
    } finally {
      setRoleInfoSaving(false);
    }
  };

  const searchTerm = query.trim().toLowerCase();
  const filteredRoles = useMemo(() => {
    if (!searchTerm) return roles;
    return roles.filter((role) => [role.label, role.name, role.description]
      .some((value) => value?.toLowerCase().includes(searchTerm)));
  }, [roles, searchTerm]);

  const currentPage = Math.min(rolePage, Math.max(1, Math.ceil(filteredRoles.length / rolePageSize)));
  const pageStart = (currentPage - 1) * rolePageSize;
  const pagedRoles = filteredRoles.slice(pageStart, pageStart + rolePageSize);
  const selectedRole = policyTarget ?? pagedRoles.find(role => role.id === selectedRoleId) ?? pagedRoles[0] ?? null;

  const getBoundUsers = useCallback(
    (role: RoleItem) => users.filter((user) => user.roles?.some((item) => item.id === role.id || item.name === role.name)),
    [users],
  );

  const roleColumns: IdentityDirectoryColumn<RoleItem>[] = [
    {
      key: 'role',
      label: '角色',
      render: (role) => <IdentityDirectoryName name={role.label || role.name} code={role.name} icon={<SafetyCertificateOutlined />} />,
    },
    {
      key: 'description',
      label: '描述',
      render: (role) => <span className="identity-record-truncate" title={role.description}>{role.description || '—'}</span>,
    },
    {
      key: 'users',
      label: '绑定用户',
      render: (role) => {
        const boundUsers = getBoundUsers(role);
        if (!boundUsers.length) return <span>未绑定</span>;
        return (
          <span className="management-tag-line">
            {boundUsers.slice(0, 2).map((user) => {
              const name = user.display_name || user.username;
              return <Tag key={user.id} color={user.is_admin ? 'red' : 'green'} title={name}>{name}</Tag>;
            })}
            {boundUsers.length > 2 && <Tag className="identity-record-more">+{boundUsers.length - 2}</Tag>}
          </span>
        );
      },
    },
  ];

  const deleteRole = async (role: RoleItem) => {
    await adminDeleteRole(role.id);
    message.success('角色已删除');
    fetchRoles();
  };

  const openUserBinding = (role: RoleItem) => {
    const boundIds = users
      .filter((user) => user.roles?.some((item) => item.id === role.id || item.name === role.name))
      .map((user) => user.id);
    editor.capture({ ids: [...boundIds].sort() });
    setBindingRole(role);
    setBindingUserIds(boundIds);
    setBindingOpen(true);
  };

  const saveUserBinding = async () => {
    if (!bindingRole || bindingSaving) return;
    if (!editor.dirty) {
      setBindingOpen(false);
      return;
    }
    setBindingSaving(true);
    try {
      const selectedIds = new Set(bindingUserIds);
      await Promise.all(users.map((user) => {
        const currentRoleIds = new Set((user.roles || []).map((role) => role.id));
        const mustKeepAdminRole = bindingRole.name === 'admin' && user.username === 'admin';
        if (selectedIds.has(user.id) || mustKeepAdminRole) {
          currentRoleIds.add(bindingRole.id);
        } else {
          currentRoleIds.delete(bindingRole.id);
        }
        return adminUpdateUser(user.id, { role_ids: Array.from(currentRoleIds) });
      }));
      message.success('角色用户绑定已更新');
      setBindingOpen(false);
      await fetchRoles(false);
      editor.markUpdated(bindingRole.id);
    } catch {
      message.error('更新角色用户绑定失败');
    } finally {
      setBindingSaving(false);
    }
  };

  return (
    <div className="role-management-console">
      <div className="role-management-toolbar identity-directory-toolbar">
        <Input.Search
          className="identity-directory-search"
          aria-label="搜索角色"
          placeholder="搜索角色名称、编码或描述"
          allowClear
          value={query}
          disabled={editingPolicy}
          onChange={(event) => {
            setQuery(event.target.value);
            setRolePage(1);
            roleListScroll.current?.scrollTo({ top: 0 });
          }}
        />
        <Space>
          <RefreshButton aria-label="刷新角色列表" iconOnly busy={loading} disabled={editingPolicy} onRefresh={() => fetchRoles()} />
          <Button type="primary" icon={<PlusOutlined />} disabled={editingPolicy} onClick={() => openRoleInfo(null)}>新建角色</Button>
        </Space>
      </div>

      <div className="role-management-workbench">
        <IdentityDirectory
          label="角色列表"
          className="role-list-panel"
          columns={roleColumns}
          records={pagedRoles}
          selectedId={selectedRole?.id}
          updatedId={editor.updatedId}
          loading={loading}
          emptyText={listFailed ? '读取角色列表失败，请刷新重试' : searchTerm ? '未找到匹配的角色' : '暂无角色'}
          scrollRef={roleListScroll}
          onSelect={id => {
            if (id === selectedRole?.id) return;
            editor.requestDiscard(() => {
              setPolicyTarget(null);
              setSelectedRoleId(id);
            }, '切换角色后，本次填写的内容将丢失。');
          }}
          footer={(
            <Pagination
              current={currentPage}
              pageSize={rolePageSize}
              total={filteredRoles.length}
              size="small"
              showSizeChanger
              pageSizeOptions={[20, 50, 100, 200]}
              onChange={(page, pageSize) => editor.requestDiscard(() => {
                setPolicyTarget(null);
                setRolePage(page);
                setRolePageSize(pageSize);
                roleListScroll.current?.scrollTo({ top: 0 });
              })}
            />
          )}
        />

        <RolePreviewPanel
          role={selectedRole}
          editor={editor}
          editingPolicy={editingPolicy}
          setEditingPolicy={editing => {
            if (editing && selectedRole) setSelectedRoleId(selectedRole.id);
            setPolicyTarget(editing ? selectedRole : null);
          }}
          policySaving={policySaving}
          setPolicySaving={setPolicySaving}
          users={users}
          onEditDetails={openRoleInfo}
          onBindUsers={openUserBinding}
          onDelete={deleteRole}
        />
      </div>

      {/* Both drawers defer local closings and route changes to the same directory guard. */}
      {editor.discardDialog}
      <ShortFormDrawer title={roleInfo ? '编辑角色信息' : '新建角色'} open={active && roleOpen}
        busy={roleInfoSaving} dirty={false} guardNavigation={false} onClose={editor.requestClose}
        afterClose={() => setRoleInfo(null)} onSubmit={() => roleForm.submit()}>
        <Form form={roleForm} layout="vertical" clearOnDestroy disabled={roleInfoSaving}
          initialValues={roleInfo ? { label: roleInfo.label, description: roleInfo.description } : {}}
          onValuesChange={(_, values) => editor.track(values)} onFinish={saveRoleInfo}>
          {roleInfo ? (
            <Form.Item label="角色编码"><Input value={roleInfo.name} readOnly /></Form.Item>
          ) : (
            <>
              <Form.Item name="template" label="角色模板">
                <Select allowClear options={templates.map(item => ({ label: `${item.label} / ${item.key}`, value: item.key }))}
                  onChange={key => {
                    const template = templates.find(item => item.key === key);
                    if (template) {
                      roleForm.setFieldsValue({ name: template.key, label: template.label, description: template.description });
                      editor.track(roleForm.getFieldsValue());
                    }
                  }} />
              </Form.Item>
              <Form.Item name="name" label="角色编码" rules={[{ required: true }]}>
                <Input autoFocus placeholder="business_admin" />
              </Form.Item>
            </>
          )}
          <Form.Item name="label" label="显示名称" rules={[{ required: true, whitespace: true }]}>
            <Input autoFocus={Boolean(roleInfo)} maxLength={200} placeholder="业务管理员" />
          </Form.Item>
          <Form.Item name="description" label="描述"><Input.TextArea rows={3} /></Form.Item>
        </Form>
      </ShortFormDrawer>

      <ShortFormDrawer title={`绑定用户 - ${bindingRole?.label || ''}`} open={active && bindingOpen}
        onSubmit={saveUserBinding} onClose={editor.requestClose} busy={bindingSaving}
        dirty={false} guardNavigation={false} afterClose={() => setBindingRole(null)}>
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Typography.Text type="secondary">
            选择需要绑定到该角色的用户，保存后会同步更新用户的角色集合。
          </Typography.Text>
          <Select
            mode="multiple"
            value={bindingUserIds}
            autoFocus
            aria-label="绑定用户"
            disabled={bindingSaving}
            onChange={ids => {
              setBindingUserIds(ids);
              editor.track({ ids: [...ids].sort() });
            }}
            style={{ width: '100%' }}
            optionFilterProp="label"
            options={users.map((user) => ({
              label: `${user.display_name || user.username} / ${user.username}`,
              value: user.id,
              disabled: bindingRole?.name === 'admin' && user.username === 'admin',
            }))}
          />
        </Space>
      </ShortFormDrawer>
    </div>
  );
}

interface AIRolePolicyValues {
  enabled: boolean;
  agentMode: string;
  capabilities: string[];
  domains: string[];
}

type AIRolePolicy = Partial<AIRolePolicyValues> & { role: string };

function getAIRolePolicyValues(policy?: AIRolePolicy): AIRolePolicyValues {
  return {
    enabled: policy?.enabled ?? true,
    agentMode: policy?.agentMode ?? (policy ? 'confirm' : 'readonly'),
    capabilities: policy?.capabilities ?? [],
    domains: policy?.domains ?? [],
  };
}

// Availability and domain permissions are unordered sets. Re-selecting an option restores the baseline.
function comparablePolicy(values: AIRolePolicyValues) {
  return { ...values, domains: [...values.domains].sort(), capabilities: [...values.capabilities].sort() };
}

async function readRolePolicies(): Promise<AIRolePolicy[]> {
  const response = await getAISettings();
  const settings = response.data?.settings ?? response.data?.data?.settings ?? response.data?.data;
  if (!Array.isArray(settings?.rolePolicies)) throw new Error('角色策略数据不完整');
  return settings.rolePolicies;
}

interface PolicyControls {
  editor: ReturnType<typeof useIdentityEditor>;
  editingPolicy: boolean;
  setEditingPolicy: (editing: boolean) => void;
  policySaving: boolean;
  setPolicySaving: (saving: boolean) => void;
}

function AIRolePolicyPanel({ role, editable, saving, onSaving, onSaved, onReady, editor }: {
  role: RoleItem;
  editable: boolean;
  saving: boolean;
  onSaving: (saving: boolean) => void;
  onSaved: () => void;
  onReady: (policy: AIRolePolicyValues | null) => void;
  editor: PolicyControls['editor'];
}) {
  const [policies, setPolicies] = useState<AIRolePolicy[] | null>(null);
  const [loading, setLoading] = useState(true);
  const latestRequest = useRef(0);
  const configuredPolicy = policies?.find((item) => item.role === role.name);
  const policy = configuredPolicy ? getAIRolePolicyValues(configuredPolicy) : null;
  const modeOptions = policy?.agentMode === 'confirm' ? legacyAIAgentModeOptions : aiAgentModeOptions;

  const loadPolicy = useCallback(async () => {
    const request = ++latestRequest.current;
    setLoading(true);
    try {
      const nextPolicies = await readRolePolicies();
      if (request !== latestRequest.current) return;
      setPolicies(nextPolicies);
      return true;
    } catch {
      if (request === latestRequest.current) setPolicies(null);
    } finally {
      if (request === latestRequest.current) setLoading(false);
    }
  }, []);

  useRequestEffect(() => {
    void loadPolicy();
    return () => { latestRequest.current += 1; };
  }, [loadPolicy]);

  useLayoutEffect(() => {
    onReady(!loading && policies ? getAIRolePolicyValues(configuredPolicy) : null);
    return () => onReady(null);
  }, [loading, policies, configuredPolicy, onReady]);

  const savePolicy = async (values: AIRolePolicyValues) => {
    if (!policies || loading || saving || !editable) return;
    if (configuredPolicy && !editor.dirty) {
      onSaved();
      return;
    }
    onSaving(true);
    try {
      // The API replaces the entire policy list. Merge against current settings, not a long-lived preview.
      const latest = await readRolePolicies();
      const existing = latest.find(item => item.role === role.name);
      const revision = (item?: AIRolePolicy) => item && JSON.stringify(comparablePolicy(getAIRolePolicyValues(item)));
      if (revision(existing) !== revision(configuredPolicy)) {
        message.warning('该角色的策略已更改。请核对本次修改，取消编辑后刷新策略。');
        return;
      }
      const nextPolicy = { ...existing, ...values, role: role.name };
      const nextPolicies = existing
        ? latest.map(item => item.role === role.name ? nextPolicy : item)
        : [...latest, nextPolicy];
      await updateAISettings({ rolePolicies: nextPolicies });
      setPolicies(nextPolicies);
      message.success('AI 角色策略已保存');
      editor.markUpdated(role.id);
      onSaved();
    } catch {
      message.error('AI 角色策略保存失败');
    } finally {
      onSaving(false);
    }
  };

  const renderOptions = (values: string[], options: Array<{ value: string; label: string }>, empty: string) => (
    values.length ? (
      <span className="identity-preview-tags">
        {values.map((value) => <Tag key={value}>{options.find((option) => option.value === value)?.label ?? value}</Tag>)}
      </span>
    ) : empty
  );

  return (
    <PropertyGroup title="角色 AI 策略">
      <p className="role-policy-description">策略按角色编码在平台范围内生效。AI 查询和执行仍遵循用户的业务模块权限。</p>
      {editable && policies && (
        <Form<AIRolePolicyValues>
          id="role-ai-policy"
          name="role-ai-policy"
          initialValues={getAIRolePolicyValues(configuredPolicy)}
          layout="horizontal"
          colon={false}
          size="small"
          onFinish={savePolicy}
          onValuesChange={(_, values) => editor.track(comparablePolicy(values))}
          disabled={loading || saving}
        >
          <Form.Item className={editor.fieldClass('enabled')} name="enabled" label="启用策略" valuePropName="checked">
            <Switch data-edit-entry />
          </Form.Item>
          <Form.Item className={editor.fieldClass('capabilities')} name="capabilities" label="可用能力">
            <Select mode="multiple" options={aiCapabilityOptions} placeholder="选择 AI 能力" />
          </Form.Item>
          <Form.Item className={editor.fieldClass('domains')} name="domains" label="适用业务域" extra="留空时适用于全部业务域。">
            <Select mode="multiple" options={aiDomainOptions} placeholder="全部业务域" />
          </Form.Item>
          <Form.Item className={editor.fieldClass('agentMode')} name="agentMode" label="执行方式" rules={[{ required: true, message: '请选择执行方式' }]}>
            <Select options={modeOptions} />
          </Form.Item>
        </Form>
      )}
      {loading && !policies && (
        <Skeleton className="identity-preview-section-content" paragraph={{ rows: 3 }} title={false} />
      )}
      {!loading && !policies && (
        <div className="identity-preview-section-content" role="status">AI 策略加载失败</div>
      )}
      {!editable && policies && (
        policy ? (
          <IdentityInspectorValues items={[
            { label: '策略状态', value: policy.enabled ? <Tag color="green">已启用</Tag> : <Tag>已停用</Tag> },
            { label: '可用能力', value: renderOptions(policy.capabilities, aiCapabilityOptions, '未授权能力') },
            { label: '适用业务域', value: renderOptions(policy.domains, aiDomainOptions, '全部业务域') },
            { label: '执行方式', value: modeOptions.find(({ value }) => value === policy.agentMode)?.label ?? policy.agentMode },
          ]} />
        ) : (
          <IdentityInspectorValues items={[{ label: '策略状态', value: '未配置' }]} />
        )
      )}
      {!editable && <div className="role-policy-actions">
        {policies ? (
          <RefreshButton size="small" busy={loading} onRefresh={loadPolicy} />
        ) : (
          <Button size="small" onClick={loadPolicy} loading={loading}>重试</Button>
        )}
      </div>}
    </PropertyGroup>
  );
}

function RolePreviewPanel({
  role,
  users,
  onEditDetails,
  onBindUsers,
  onDelete,
  editor,
  editingPolicy,
  setEditingPolicy,
  policySaving,
  setPolicySaving,
}: PolicyControls & {
  role: RoleItem | null;
  users: UserItem[];
  onEditDetails: (role: RoleItem) => void;
  onBindUsers: (role: RoleItem) => void;
  onDelete: (role: RoleItem) => Promise<void>;
}) {
  const [activeTab, setActiveTab] = useState('overview');
  const [policyValues, setPolicyValues] = useState<AIRolePolicyValues | null>(null);
  const panel = useInspectorFocus(role?.id, editingPolicy);
  const canManageGlobalSettings = useAuthStore(state => isPlatformAdmin(state.user));

  if (!role) {
    return (
      <aside className="role-preview-panel identity-preview property-inspector" aria-label="角色详情">
        <Empty className="identity-preview-empty" image={Empty.PRESENTED_IMAGE_SIMPLE} description="选择一个角色查看详情" />
      </aside>
    );
  }

  const boundUsers = users.filter((user) => user.roles?.some((item) => item.id === role.id || item.name === role.name));
  const visibleTab = activeTab === 'users' || (canManageGlobalSettings && activeTab === 'ai-policy')
    ? activeTab
    : 'overview';
  const editCurrentSection = () => {
    switch (visibleTab) {
      case 'users':
        return onBindUsers(role);
      case 'ai-policy':
        if (policyValues) {
          editor.capture(comparablePolicy(policyValues));
          setEditingPolicy(true);
        }
        return;
      default:
        return onEditDetails(role);
    }
  };

  const tabs = [
    {
      key: 'overview',
      label: '详情',
      children: (
        <PropertyGroup title="基本信息">
          <IdentityInspectorValues items={[
            { label: '角色编码', value: <code className="ui-mono">{role.name}</code> },
            { label: '显示名称', value: role.label },
            { label: '描述', value: role.description },
            { label: '系统角色', value: role.name === 'admin' ? '是' : '否' },
          ]} />
        </PropertyGroup>
      ),
    },
    {
      key: 'users',
      label: `用户 (${boundUsers.length})`,
      children: (
        <PropertyGroup title="绑定用户">
          {boundUsers.length ? (
            <div className="role-user-list">
              {boundUsers.map((user) => (
                <div className="role-user-row" key={user.id}>
                  <div>
                    <strong>{user.display_name || user.username}</strong>
                    <small>{user.username} / {user.email || '未配置邮箱'}</small>
                  </div>
                  <span className="identity-preview-tags">
                    {user.is_admin && <Tag color="red">管理员</Tag>}
                    {user.is_active ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>}
                  </span>
                </div>
              ))}
            </div>
          ) : <Empty className="identity-preview-empty" image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无绑定用户" />}
        </PropertyGroup>
      ),
    },
    {
      key: 'ai-policy',
      label: 'AI 策略',
      children: (
        <AIRolePolicyPanel
          key={role.id}
          role={role}
          editable={editingPolicy}
          editor={editor}
          saving={policySaving}
          onSaving={setPolicySaving}
          onReady={setPolicyValues}
          onSaved={() => setEditingPolicy(false)}
        />
      ),
    },
  ];

  return (
    <aside ref={panel} className="role-preview-panel identity-preview property-inspector" aria-label="角色详情" aria-busy={policySaving} data-editing={editingPolicy || undefined}>
      <PropertyInspectorHeader
        className="property-inspector-header-compact"
        title={role.label}
        titleAccessory={(
          <span className="identity-preview-tags">
            <Tag color={role.name === 'admin' ? 'gold' : 'blue'}>{role.name === 'admin' ? '系统角色' : '业务角色'}</Tag>
          </span>
        )}
        actions={editingPolicy ? <>
          <Button key="save" size="small" type="primary" icon={<SaveOutlined />} loading={policySaving} htmlType="submit" form="role-ai-policy">保存</Button>
          <Button size="small" icon={<CloseOutlined />} disabled={policySaving} onClick={editor.requestClose}>取消</Button>
        </> : <>
          <Button
            data-edit-trigger
            size="small"
            icon={<EditOutlined />}
            onClick={editCurrentSection}
            disabled={visibleTab === 'ai-policy' && !policyValues}
          >
            {visibleTab === 'ai-policy' ? '编辑策略' : '编辑'}
          </Button>
          {role.name !== 'admin' && (
            <Popconfirm title="确定删除该角色？" onConfirm={() => onDelete(role)}>
              <Button size="small" danger icon={<DeleteOutlined />}>删除</Button>
            </Popconfirm>
          )}
        </>}
      />

      <InspectorTabs
        className="identity-preview-tabs"
        aria-label="角色详情分类"
        animated={false}
        activeKey={visibleTab}
        onChange={tab => editor.requestDiscard(() => {
          setActiveTab(tab);
          setEditingPolicy(false);
        })}
        items={canManageGlobalSettings ? tabs : tabs.filter(tab => tab.key !== 'ai-policy')}
      />
    </aside>
  );
}
