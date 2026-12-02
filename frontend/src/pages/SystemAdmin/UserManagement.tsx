import { PropertyGroup, PropertyInspectorHeader } from '@/components/PropertyInspector';
import InspectorTabs from '@/components/PropertyInspector/InspectorTabs';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Key, ReactNode } from 'react';
import {
  CloseOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  SaveOutlined,
  UploadOutlined,
} from '@/components/Icon/ant';
import {
  Avatar,
  Button,
  Empty,
  Form,
  Input,
  Modal,
  Pagination,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
  Upload,
  message,
} from 'antd';
import type { UploadFile } from 'antd/es/upload/interface';
import {
  adminCreateUser,
  adminDeleteUser,
  adminListOrgUnits,
  adminListRoles,
  adminListUserSessions,
  adminListUsers,
  adminRevokeSession,
  adminUpdateUser,
} from '@/services/api';
import { formatServerDateTime } from '@/utils/dateTime';
import { IdentityInspectorValues } from './IdentityInspectorValues';
import { useVisibleElementWidth } from './useVisibleElementWidth';

interface RoleItem { id: number; name: string; label: string }
interface OrgUnitItem { id: number; name: string; org_type: string }
interface UserItem {
  id: number;
  username: string;
  display_name?: string;
  email?: string;
  avatar_url?: string | null;
  is_active: boolean;
  is_admin: boolean;
  roles: RoleItem[];
  org_units?: Array<{ id: number; name: string; position_title?: string; is_primary?: boolean }>;
  login_failed_count?: number;
  locked_until?: string | null;
  force_password_change?: boolean;
  last_login_at?: string | null;
  last_login_ip?: string | null;
  mfa_enabled?: boolean;
  sso_provider?: string | null;
  sso_subject?: string | null;
}

type ImportRow = Record<string, string>;
type UserDetailMode = 'view' | 'edit' | 'saving';

const csvHeaders = 'username,display_name,email,avatar_url,password,role_names,org_names,is_active';
const visibleTagCount = 2;

function renderCompactTags<T>(
  items: T[] | undefined,
  getKey: (item: T) => Key,
  getLabel: (item: T) => ReactNode,
  getColor: (item: T) => string,
  emptyText = '未分配',
) {
  const safeItems = items || [];
  if (!safeItems.length) return <Typography.Text type="secondary">{emptyText}</Typography.Text>;
  return (
    <span className="management-tag-line">
      {safeItems.slice(0, visibleTagCount).map((item) => (
        <Tag key={getKey(item)} color={getColor(item)}>{getLabel(item)}</Tag>
      ))}
      {safeItems.length > visibleTagCount && <Tag>+{safeItems.length - visibleTagCount}</Tag>}
    </span>
  );
}

function getUserAvatarText(user: UserItem) {
  const source = user.display_name || user.username || '?';
  return source.trim().slice(0, 1).toUpperCase();
}

function normalizeUserPayload(values: any) {
  return {
    ...values,
    role_ids: values.role_ids || [],
    org_unit_ids: values.org_unit_ids || [],
    primary_org_unit_id: values.primary_org_unit_id || values.org_unit_ids?.[0],
  };
}

function getUserFormValues(user: UserItem) {
  const primary = user.org_units?.find((org) => org.is_primary) || user.org_units?.[0];
  return {
    username: user.username,
    display_name: user.display_name,
    email: user.email,
    avatar_url: user.avatar_url,
    is_active: user.is_active,
    is_admin: user.is_admin,
    role_ids: user.roles?.map((role) => role.id) || [],
    org_unit_ids: user.org_units?.map((org) => org.id) || [],
    primary_org_unit_id: primary?.id,
    position_title: primary?.position_title,
  };
}

export default function UserManagement({ active }: { active: boolean }) {
  const [users, setUsers] = useState<UserItem[]>([]);
  const [roles, setRoles] = useState<RoleItem[]>([]);
  const [orgUnits, setOrgUnits] = useState<OrgUnitItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [createOpen, setCreateOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importFiles, setImportFiles] = useState<UploadFile[]>([]);
  const [selectedUserId, setSelectedUserId] = useState<number | null>(null);
  const [detailMode, setDetailMode] = useState<UserDetailMode>('view');
  const [query, setQuery] = useState('');
  const [userPage, setUserPage] = useState(1);
  const [userPageSize, setUserPageSize] = useState(100);
  const latestRequest = useRef(0);
  const listPanel = useRef<HTMLElement>(null);
  const showExtraColumns = useVisibleElementWidth(listPanel) >= 840;
  const [form] = Form.useForm();

  const orgOptions = useMemo(
    () => orgUnits.map((org) => ({ label: `${org.name} / ${org.org_type}`, value: org.id })),
    [orgUnits],
  );

  const fetchData = useCallback(async (showLoading = true) => {
    const request = ++latestRequest.current;
    if (showLoading) setLoading(true);
    try {
      const [uRes, rRes, oRes] = await Promise.all([adminListUsers(), adminListRoles(), adminListOrgUnits()]);
      if (request !== latestRequest.current) return;
      setUsers(uRes.data?.data || []);
      setRoles((rRes.data?.data || []).map((role: any) => ({ id: role.id, name: role.name, label: role.label })));
      setOrgUnits(oRes.data?.data || []);
    } catch {
      if (request === latestRequest.current) message.error('加载用户与权限数据失败');
    } finally {
      if (request === latestRequest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (active) void fetchData(false);
  }, [active, fetchData]);

  const openCreate = () => {
    form.resetFields();
    form.setFieldsValue({ is_active: true, is_admin: false, role_ids: [], org_unit_ids: [] });
    setCreateOpen(true);
  };

  const submitCreateUser = async () => {
    const values = await form.validateFields();
    try {
      await adminCreateUser(normalizeUserPayload(values));
      message.success('用户已创建');
      setCreateOpen(false);
      await fetchData();
    } catch {
      message.error('创建用户失败');
    }
  };

  const saveUserInline = async (record: UserItem, values: any) => {
    const payload = normalizeUserPayload(values);
    const { username, password, ...updates } = payload;
    void username;
    void password;
    try {
      await adminUpdateUser(record.id, updates);
      message.success('用户已更新');
      await fetchData();
      return true;
    } catch {
      message.error('更新用户失败');
      return false;
    }
  };

  const deleteUser = async (record: UserItem) => {
    await adminDeleteUser(record.id);
    message.success('用户已删除');
    await fetchData();
  };

  const importUsers = async () => {
    const file = importFiles[0]?.originFileObj;
    if (!file) {
      message.warning('请选择 CSV 文件');
      return;
    }
    setImporting(true);
    try {
      const text = await file.text();
      const rows = parseCsv(text);
      const roleMap = new Map<string, number>();
      roles.forEach((role) => {
        roleMap.set(role.name, role.id);
        roleMap.set(role.label, role.id);
      });
      const orgMap = new Map<string, number>();
      orgUnits.forEach((org) => orgMap.set(org.name, org.id));
      let success = 0;
      for (const row of rows) {
        if (!row.username) continue;
        const roleIds = splitList(row.role_names).map((name) => roleMap.get(name)).filter((id): id is number => Boolean(id));
        const orgIds = splitList(row.org_names).map((name) => orgMap.get(name)).filter((id): id is number => Boolean(id));
        await adminCreateUser({
          username: row.username,
          display_name: row.display_name || row.username,
          email: row.email,
          avatar_url: row.avatar_url,
          password: row.password || 'ChangeMe123!',
          role_ids: roleIds,
          org_unit_ids: orgIds,
          primary_org_unit_id: orgIds[0],
          is_active: row.is_active !== 'false',
        });
        success += 1;
      }
      message.success(`已导入 ${success} 个用户`);
      setImportOpen(false);
      setImportFiles([]);
      await fetchData();
    } catch {
      message.error('导入用户失败');
    } finally {
      setImporting(false);
    }
  };

  const filteredUsers = useMemo(() => {
    const term = query.trim().toLowerCase();
    return users.filter(user => [user.username, user.display_name, user.email, ...(user.roles || []).map(role => role.label), ...(user.org_units || []).map(org => org.name)].some(value => value?.toLowerCase().includes(term)));
  }, [users, query]);
  const currentPage = Math.min(userPage, Math.max(1, Math.ceil(filteredUsers.length / userPageSize)));
  const pagedUsers = useMemo(() => {
    const start = (currentPage - 1) * userPageSize;
    return filteredUsers.slice(start, start + userPageSize);
  }, [currentPage, filteredUsers, userPageSize]);
  const selectableUsers = detailMode === 'view' ? pagedUsers : users;
  const selectedUser = selectableUsers.find((user) => user.id === selectedUserId) ?? pagedUsers[0] ?? null;
  const previewMode = selectedUser?.id === selectedUserId ? detailMode : 'view';

  const selectUser = (userId: number) => {
    if (detailMode === 'saving') return;
    if (userId === selectedUser?.id) {
      setSelectedUserId(userId);
      return;
    }
    if (previewMode === 'edit') {
      Modal.confirm({
        title: '放弃未保存的修改？',
        content: '切换用户后，本次编辑的内容将不会保存。',
        okText: '放弃修改',
        cancelText: '继续编辑',
        onOk: () => {
          setDetailMode('view');
          setSelectedUserId(userId);
        },
      });
      return;
    }
    setDetailMode('view');
    setSelectedUserId(userId);
  };

  return (
    <div className="user-management-console">
      <div className="identity-directory-toolbar user-management-toolbar">
        <Input.Search className="identity-directory-search user-directory-search" aria-label="搜索用户" placeholder="搜索姓名、账号、邮箱、角色或组织" allowClear value={query} onChange={event => { setQuery(event.target.value); setUserPage(1); }} />
        <Space>
          <Button aria-label="刷新用户列表" title="刷新用户列表" icon={<ReloadOutlined />} loading={loading} onClick={() => void fetchData()} />
          <Button icon={<UploadOutlined />} onClick={() => setImportOpen(true)}>导入</Button>
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>新建用户</Button>
        </Space>
      </div>

      <div className="user-management-workbench">
        <section ref={listPanel} className="identity-directory-list user-list-panel" aria-label="用户列表">
          <Table<UserItem>
            dataSource={pagedUsers}
            rowKey="id"
            loading={loading}
            size="small"
            className="identity-directory-table user-management-table"
            tableLayout="fixed"
            scroll={{ x: 360, y: '100%' }}
            pagination={false}
            rowClassName={(record) => (record.id === selectedUser?.id ? 'user-row-selected' : '')}
            onRow={(record) => ({ onClick: () => selectUser(record.id) })}
            columns={[
              {
                title: '用户',
                width: showExtraColumns ? '20%' : '34%',
                render: (_value, record) => <button type="button" className="identity-directory-item user-directory-person" aria-current={record.id === selectedUser?.id || undefined}>
                  <Avatar className="identity-directory-avatar user-table-avatar" size={32} src={record.avatar_url || undefined}>{getUserAvatarText(record)}</Avatar>
                  <span><strong title={record.display_name || record.username}>{record.display_name || record.username}</strong><small title={record.username}>{record.username}</small></span>
                </button>,
              },
              { title: '邮箱', dataIndex: 'email', width: '22%', ellipsis: true, hidden: !showExtraColumns },
              {
                title: '角色',
                dataIndex: 'roles',
                width: showExtraColumns ? '13%' : '19%',
                render: (items: RoleItem[]) => renderCompactTags(items, (role) => role.id, (role) => role.label, () => 'blue'),
              },
              {
                title: '组织',
                dataIndex: 'org_units',
                width: showExtraColumns ? '13%' : '19%',
                render: (items: UserItem['org_units']) => renderCompactTags(
                  items,
                  (org) => org.id,
                  (org) => org.name,
                  (org) => (org.is_primary ? 'green' : 'default'),
                ),
              },
              {
                title: '安全状态',
                width: showExtraColumns ? '17%' : '28%',
                render: (_value, record) => (
                  <Space size={4} wrap>
                    {record.is_active ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>}
                    {record.is_admin && <Tag color="red">管理员</Tag>}
                    {record.locked_until && <Tag color="red">锁定</Tag>}
                    {record.force_password_change && <Tag color="orange">强制改密</Tag>}
                    {record.mfa_enabled && <Tag color="blue">MFA</Tag>}
                    {record.sso_subject && <Tag color="purple">SSO</Tag>}
                  </Space>
                ),
              },
              {
                title: '最近登录',
                hidden: !showExtraColumns,
                width: '15%',
                ellipsis: true,
                render: (_value, record) => formatServerDateTime(record.last_login_at),
              },
            ]}
          />
          <div className="identity-directory-footer user-management-pagination">
            <Pagination
              current={currentPage}
              pageSize={userPageSize}
              total={filteredUsers.length}
              showSizeChanger
              pageSizeOptions={[20, 50, 100, 200]}
              showTotal={(total) => `共 ${total} 个用户`}
              onChange={(page, pageSize) => {
                setUserPage(page);
                setUserPageSize(pageSize);
              }}
            />
          </div>
        </section>

        <UserPreviewPanel
          key={selectedUser?.id}
          user={selectedUser}
          mode={previewMode}
          onModeChange={(mode) => {
            if (mode === 'edit' && selectedUser) setSelectedUserId(selectedUser.id);
            setDetailMode(mode);
          }}
          roles={roles}
          orgOptions={orgOptions}
          onSave={saveUserInline}
          onDelete={deleteUser}
        />
      </div>

      <Modal title="新建用户" open={active && createOpen} onOk={submitCreateUser} onCancel={() => setCreateOpen(false)} destroyOnClose>
        <Form form={form} layout="vertical">
          <Form.Item label="账号" name="username" rules={[{ required: true }]}>
            <Input placeholder="login_name" />
          </Form.Item>
          <Form.Item label="姓名" name="display_name"><Input /></Form.Item>
          <Form.Item label="邮箱" name="email"><Input /></Form.Item>
          <Form.Item label="头像地址" name="avatar_url"><Input placeholder="https://... 或 /assets/avatar.png" /></Form.Item>
          <Form.Item label="初始密码" name="password" rules={[{ required: true }]}>
            <Input.Password />
          </Form.Item>
          <Form.Item label="角色" name="role_ids"><Select mode="multiple" options={roles.map((role) => ({ label: role.label, value: role.id }))} /></Form.Item>
          <Form.Item label="所属组织" name="org_unit_ids"><Select mode="multiple" options={orgOptions} /></Form.Item>
          <Form.Item label="主组织" name="primary_org_unit_id"><Select allowClear options={orgOptions} /></Form.Item>
          <Form.Item label="岗位" name="position_title"><Input /></Form.Item>
          <Space size={24}>
            <Form.Item label="启用" name="is_active" valuePropName="checked"><Switch /></Form.Item>
            <Form.Item label="超级管理员" name="is_admin" valuePropName="checked"><Switch /></Form.Item>
          </Space>
        </Form>
      </Modal>

      <Modal title="导入用户" open={active && importOpen} onOk={importUsers} onCancel={() => setImportOpen(false)} confirmLoading={importing} okText="开始导入" destroyOnClose>
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Typography.Text type="secondary">
            支持 CSV 文件，表头：{csvHeaders}。角色和组织按名称匹配，多个值用英文分号分隔。
          </Typography.Text>
          <Upload.Dragger accept=".csv,text/csv" beforeUpload={() => false} fileList={importFiles} maxCount={1} onChange={({ fileList }) => setImportFiles(fileList)}>
            <p className="ant-upload-drag-icon"><UploadOutlined /></p>
            <p className="ant-upload-text">点击或拖拽 CSV 到这里</p>
          </Upload.Dragger>
        </Space>
      </Modal>


    </div>
  );
}

function UserPreviewPanel({
  user,
  mode,
  onModeChange,
  roles,
  orgOptions,
  onSave,
  onDelete,
}: {
  user: UserItem | null;
  mode: UserDetailMode;
  onModeChange: (mode: UserDetailMode) => void;
  roles: RoleItem[];
  orgOptions: Array<{ label: string; value: number }>;
  onSave: (record: UserItem, values: any) => Promise<boolean>;
  onDelete: (record: UserItem) => Promise<void>;
}) {
  const [activeTab, setActiveTab] = useState('overview');
  const editing = mode !== 'view';
  const saving = mode === 'saving';
  const [sessions, setSessions] = useState<any[]>([]);
  const [sessionsLoading, setSessionsLoading] = useState(false);
  const [inlineForm] = Form.useForm();

  const userId = user?.id;
  const loadSessions = useCallback(async () => {
    if (userId === undefined) return;
    setSessionsLoading(true);
    try {
      const res = await adminListUserSessions(userId);
      setSessions(res.data?.data || []);
    } catch {
      setSessions([]);
      message.error('加载会话失败');
    } finally {
      setSessionsLoading(false);
    }
  }, [userId]);

  useEffect(() => {
    if (activeTab === 'sessions') loadSessions();
  }, [activeTab, loadSessions]);

  if (!user) {
    return (
      <aside className="user-preview-panel identity-preview property-inspector" aria-label="用户详情">
        <Empty className="identity-preview-empty" image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无用户可显示" />
      </aside>
    );
  }

  const saveEdit = async () => {
    onModeChange('saving');
    try {
      const values = await inlineForm.validateFields();
      const saved = await onSave(user, values);
      onModeChange(saved ? 'view' : 'edit');
    } catch {
      onModeChange('edit');
    }
  };

  const startEdit = () => {
    inlineForm.setFieldsValue(getUserFormValues(user));
    if (activeTab === 'sessions') setActiveTab('overview');
    onModeChange('edit');
  };

  const primaryOrg = user.org_units?.find((org) => org.is_primary) || user.org_units?.[0];
  const loginValues = [
    { label: '最近登录', value: formatServerDateTime(user.last_login_at, '—') },
    { label: '登录 IP', value: user.last_login_ip || null },
  ];
  const securityRisks = [
    user.locked_until ? '账号当前处于锁定状态' : '',
    (user.login_failed_count || 0) > 0 ? `存在 ${user.login_failed_count} 次失败登录` : '',
    user.force_password_change ? '用户下次登录需要修改密码' : '',
    user.is_admin && !user.mfa_enabled ? '管理员账号未启用 MFA' : '',
    !user.last_login_at ? '账号尚无登录记录' : '',
  ].filter(Boolean);

  const tabs = [
    {
      key: 'overview',
      label: '详情',
      forceRender: true,
      children: (
        <>
          <PropertyGroup title="基本信息">
            {editing ? (
              <>
                <IdentityInspectorValues items={[{ label: '账号', value: user.username }]} />
                <Form.Item label="姓名" name="display_name"><Input /></Form.Item>
                <Form.Item label="邮箱" name="email"><Input /></Form.Item>
                <Form.Item label="头像地址" name="avatar_url"><Input placeholder="https://... 或 /assets/avatar.png" /></Form.Item>
                <IdentityInspectorValues items={loginValues} />
              </>
            ) : (
              <IdentityInspectorValues items={[
                { label: '账号', value: user.username },
                { label: '姓名', value: user.display_name || null },
                { label: '邮箱', value: user.email || null },
                { label: '头像地址', value: user.avatar_url || null },
                ...loginValues,
              ]} />
            )}
          </PropertyGroup>
          <PropertyGroup title="角色">
            {editing ? (
              <Form.Item label="已分配角色" name="role_ids">
                <Select mode="multiple" options={roles.map((role) => ({ label: role.label, value: role.id }))} />
              </Form.Item>
            ) : (
              <IdentityInspectorValues items={[{
                label: '已分配角色',
                value: user.roles?.length
                  ? <span className="identity-preview-tags">{user.roles.map((role) => <Tag key={role.id}>{role.label}</Tag>)}</span>
                  : '未分配',
              }]} />
            )}
          </PropertyGroup>
          <PropertyGroup title="组织">
            {editing ? (
              <>
                <Form.Item label="所属组织" name="org_unit_ids">
                  <Select mode="multiple" options={orgOptions} />
                </Form.Item>
                <Form.Item label="主组织" name="primary_org_unit_id">
                  <Select allowClear options={orgOptions} />
                </Form.Item>
                <Form.Item label="岗位" name="position_title"><Input /></Form.Item>
              </>
            ) : (
              <IdentityInspectorValues items={[
                {
                  label: '所属组织',
                  value: user.org_units?.length
                    ? <span className="identity-preview-tags">{user.org_units.map((org) => <Tag key={org.id}>{org.name}</Tag>)}</span>
                    : '未分配',
                },
                { label: '主组织', value: primaryOrg?.name },
                { label: '岗位', value: primaryOrg?.position_title || null },
              ]} />
            )}
          </PropertyGroup>
        </>
      ),
    },
    {
      key: 'security',
      label: '安全',
      forceRender: true,
      children: (
        <>
          <PropertyGroup title="账号状态">
            {editing ? (
              <>
                <Form.Item label="启用" name="is_active" valuePropName="checked"><Switch /></Form.Item>
                <Form.Item label="超级管理员" name="is_admin" valuePropName="checked"><Switch disabled={saving || user.username === 'admin'} /></Form.Item>
              </>
            ) : (
              <IdentityInspectorValues items={[
                { label: '登录状态', value: user.is_active ? <Tag color="green">账号可登录</Tag> : <Tag>账号已停用</Tag> },
                { label: '用户类型', value: user.is_admin ? <Tag color="red">管理员</Tag> : '普通用户' },
              ]} />
            )}
            <IdentityInspectorValues items={[{
              label: '锁定状态',
              value: user.locked_until ? <Tag color="red">已锁定</Tag> : '未锁定',
            }]} />
          </PropertyGroup>
          <PropertyGroup title="登录与密码">
            <IdentityInspectorValues items={[
              ...loginValues,
              { label: '失败登录次数', value: user.login_failed_count || 0 },
              { label: '锁定至', value: user.locked_until ? formatServerDateTime(user.locked_until) : null },
              { label: '强制改密', value: user.force_password_change ? '是' : '否' },
            ]} />
          </PropertyGroup>
          <PropertyGroup title="身份验证">
            <IdentityInspectorValues items={[
              { label: 'MFA', value: user.mfa_enabled ? '已启用' : '未启用' },
              { label: 'SSO Provider', value: user.sso_provider || null },
              { label: 'SSO Subject', value: user.sso_subject || null },
            ]} />
          </PropertyGroup>
          <PropertyGroup title="风险摘要">
            <div className="identity-preview-tags identity-preview-section-content">
              {securityRisks.length ? (
                securityRisks.map((item) => <Tag key={item} color="orange">{item}</Tag>)
              ) : (
                <Tag color="green">暂无明显风险</Tag>
              )}
            </div>
          </PropertyGroup>
        </>
      ),
    },
    {
      key: 'sessions',
      label: '会话',
      children: (
        <PropertyGroup title="会话记录">
          <Table
            dataSource={sessions}
            rowKey="session_id"
            size="small"
            loading={sessionsLoading}
            pagination={false}
            columns={[
              { title: '方式', dataIndex: 'login_method', width: 80 },
              { title: 'IP', dataIndex: 'ip_address', width: 120 },
              { title: '过期时间', dataIndex: 'expires_at', width: 150, render: (value: string | null) => formatServerDateTime(value) },
              { title: '撤销时间', dataIndex: 'revoked_at', width: 150, render: (value: string | null) => formatServerDateTime(value) },
              {
                title: '操作',
                width: 80,
                render: (_value, record: any) => (
                  <Button
                    size="small"
                    disabled={Boolean(record.revoked_at)}
                    onClick={async () => {
                      await adminRevokeSession(record.session_id);
                      await loadSessions();
                    }}
                  >
                    撤销
                  </Button>
                ),
              },
            ]}
            scroll={{ x: 620 }}
          />
        </PropertyGroup>
      ),
    },
  ];

  return (
    <aside className="user-preview-panel identity-preview property-inspector" aria-label="用户详情" aria-busy={saving}>
      <PropertyInspectorHeader
        className="property-inspector-header-compact"
        title={user.display_name || user.username}
        titleAccessory={(
          <span className="identity-preview-tags">
            {user.is_active ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>}
            {user.is_admin && <Tag color="red">管理员</Tag>}
          </span>
        )}
        actions={editing ? (
          <>
            <Button size="small" type="primary" icon={<SaveOutlined />} loading={saving} onClick={saveEdit}>保存</Button>
            <Button size="small" icon={<CloseOutlined />} disabled={saving} onClick={() => onModeChange('view')}>取消</Button>
          </>
        ) : (
          <>
            <Button size="small" icon={<EditOutlined />} onClick={startEdit}>编辑</Button>
            {user.username !== 'admin' && (
              <Popconfirm title="确定删除该用户？" onConfirm={() => onDelete(user)}>
                <Button size="small" danger icon={<DeleteOutlined />}>删除</Button>
              </Popconfirm>
            )}
          </>
        )}
      />
      <Form name="user-properties" form={inlineForm} layout="horizontal" colon={false} size="small" component={false} disabled={saving}>
        <InspectorTabs className="identity-preview-tabs" aria-label="用户详情分类" animated={false} activeKey={activeTab} onChange={setActiveTab} items={tabs} />
      </Form>
    </aside>
  );
}

function splitList(value?: string) {
  return (value || '').split(/[;；]/).map((item) => item.trim()).filter(Boolean);
}

function parseCsv(text: string): ImportRow[] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index];
    const next = text[index + 1];
    if (char === '"' && quoted && next === '"') {
      cell += '"';
      index += 1;
    } else if (char === '"') {
      quoted = !quoted;
    } else if (char === ',' && !quoted) {
      row.push(cell);
      cell = '';
    } else if ((char === '\n' || char === '\r') && !quoted) {
      if (char === '\r' && next === '\n') index += 1;
      row.push(cell);
      if (row.some((value) => value.trim())) rows.push(row);
      row = [];
      cell = '';
    } else {
      cell += char;
    }
  }
  row.push(cell);
  if (row.some((value) => value.trim())) rows.push(row);
  const [headers = [], ...records] = rows;
  return records.map((record) => Object.fromEntries(headers.map((header, index) => [header.trim(), record[index]?.trim() || ''])));
}
