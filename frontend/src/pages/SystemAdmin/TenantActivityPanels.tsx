import { useId, useState, type ReactNode } from 'react';
import { Alert, Button, Pagination, Popconfirm, Tag } from 'antd';
import { DownOutlined, PlusOutlined, RightOutlined } from '@/components/Icon/ant';
import { PropertyGroup } from '@/components/PropertyInspector';
import type {
  PlatformTenantAuditSummary,
  PlatformTenantDetail,
  PlatformTenantInviteItem,
} from '@/services/api';
import { formatServerDateTime } from '@/utils/dateTime';
import './tenantActivityPanels.css';

const pageSize = 5;

export const inviteStatusLabel: Record<PlatformTenantInviteItem['status'], string> = {
  pending: '待接受',
  accepted: '已接受',
  revoked: '已撤销',
  replaced: '已重发',
  expired: '已过期',
};

const inviteStatusColor: Record<PlatformTenantInviteItem['status'], string> = {
  pending: 'blue',
  accepted: 'green',
  revoked: 'red',
  replaced: 'purple',
  expired: 'default',
};

const auditActionLabels = new Map([
  ['create', '创建'],
  ['update', '更新'],
  ['delete', '删除'],
  ['login_success', '登录成功'],
  ['login_failed', '登录失败'],
  ['logout', '退出登录'],
  ['change_password', '修改密码'],
  ['password_reset_requested', '申请重置密码'],
  ['password_reset_confirmed', '确认重置密码'],
  ['update_user_access', '更新用户权限'],
  ['update_user_security', '更新账号安全设置'],
  ['delete_user', '删除用户'],
  ['create_tenant', '创建租户'],
  ['update_tenant', '更新租户'],
  ['tenant_status_change', '变更租户状态'],
  ['tenant_limits_change', '变更资源限额'],
  ['tenant_domains_change', '变更邮箱域名'],
  ['tenant_export', '导出租户数据'],
  ['create_invite', '创建邀请'],
  ['revoke_invite', '撤销邀请'],
  ['resend_invite', '重发邀请'],
  ['platform_password_reset', '重置密码'],
]);

const auditResourceLabels = new Map([
  ['auth', '账号认证'],
  ['user', '账号'],
  ['tenant', '租户'],
  ['tenant_invite', '租户邀请'],
  ['password_reset_token', '密码重置链接'],
]);

function formatTime(value?: string | null, fallback = '—') {
  return formatServerDateTime(value, fallback);
}

function ActivityList<T extends { id: number }>({ items, label, empty, renderItem }: {
  items: T[];
  label: string;
  empty: string;
  renderItem: (item: T) => ReactNode;
}) {
  const [page, setPage] = useState(1);
  const currentPage = Math.min(page, Math.max(1, Math.ceil(items.length / pageSize)));
  const start = (currentPage - 1) * pageSize;

  if (!items.length) return <p className="tenant-activity-empty">{empty}</p>;

  return (
    <>
      <ul className="tenant-activity-list" aria-label={label}>
        {items.slice(start, start + pageSize).map((item) => (
          <li className="tenant-activity-item" key={item.id}>{renderItem(item)}</li>
        ))}
      </ul>
      {items.length > pageSize && (
        <nav className="tenant-activity-pagination" aria-label={`${label}分页`}>
          <Pagination
            current={currentPage}
            onChange={setPage}
            pageSize={pageSize}
            showSizeChanger={false}
            simple={{ readOnly: true }}
            size="small"
            total={items.length}
          />
        </nav>
      )}
    </>
  );
}

function MemberDetails({ identity, actions, children }: { identity: string; actions?: ReactNode; children: ReactNode }) {
  const [expanded, setExpanded] = useState(false);
  const id = useId();

  return (
    <>
      <div className="tenant-activity-controls">
        <Button
          type="text"
          size="small"
          icon={expanded ? <DownOutlined /> : <RightOutlined />}
          aria-expanded={expanded}
          aria-controls={id}
          aria-label={`${expanded ? '收起详情' : '展开详情'} ${identity}`}
          onClick={() => setExpanded(!expanded)}
        >{expanded ? '收起' : '详情'}</Button>
        {actions && <div className="tenant-activity-actions">{actions}</div>}
      </div>
      <div id={id} hidden={!expanded}>{children}</div>
    </>
  );
}

interface TenantMembersGroupsProps {
  tenant: PlatformTenantDetail;
  onCreate: () => void;
  onRevoke: (id: number) => void;
  onResend: (id: number) => void;
  inviteAction: number | null;
  onReset: (id: number) => void;
}

export function TenantMembersGroups({ tenant, onCreate, onRevoke, onResend, inviteAction, onReset }: TenantMembersGroupsProps) {
  const tenantActive = tenant.status === 'active';

  return (
    <>
      {!tenantActive && (
        <Alert
          className="tenant-activity-alert"
          type="warning"
          showIcon
          message="租户不可用，无法创建或重发邀请，也无法重置密码。"
        />
      )}
      <PropertyGroup key={`invites-${tenant.id}`} title="邀请记录" section="invites">
        <div className="tenant-activity-toolbar">
          <Button
            icon={<PlusOutlined />}
            size="small"
            disabled={!tenantActive || inviteAction !== null}
            onClick={onCreate}
          >创建邀请</Button>
        </div>
        <ActivityList
          items={tenant.recentInvites ?? []}
          label="邀请记录"
          empty="暂无邀请记录"
          renderItem={(invite) => {
            const canRevoke = invite.status === 'pending';
            const canResend = canRevoke || invite.status === 'expired';

            return (
              <>
                <div className="tenant-activity-item-heading">
                  <strong>{invite.email}</strong>
                  <Tag color={inviteStatusColor[invite.status]}>{inviteStatusLabel[invite.status]}</Tag>
                </div>
                <MemberDetails identity={invite.email} actions={canResend && (
                  <>
                    <Button
                      type="text"
                      size="small"
                      aria-label={`重发邀请 ${invite.email}`}
                      disabled={!tenantActive || (inviteAction !== null && inviteAction !== invite.id)}
                      loading={inviteAction === invite.id}
                      onClick={() => onResend(invite.id)}
                    >重发</Button>
                    {canRevoke && (
                      <Popconfirm
                        title="确定撤销该邀请？"
                        onConfirm={() => onRevoke(invite.id)}
                        disabled={inviteAction !== null}
                        okText="撤销邀请"
                        cancelText="取消"
                        okButtonProps={{ danger: true }}
                      >
                        <Button
                          type="text"
                          size="small"
                          danger
                          disabled={inviteAction !== null}
                          aria-label={`撤销邀请 ${invite.email}`}
                        >撤销</Button>
                      </Popconfirm>
                    )}
                  </>
                )}>
                  <dl className="tenant-activity-meta">
                    <div><dt>邀请角色</dt><dd>{invite.role === 'admin' ? '租户管理员' : '普通成员'}</dd></div>
                    <div><dt>邮件状态</dt><dd>
                      {invite.emailDelivered === true && <Tag color="green">已发送</Tag>}
                      {invite.emailDelivered === false && <Tag color="red">发送失败</Tag>}
                      {invite.emailDelivered == null && '—'}
                    </dd></div>
                    <div><dt>创建时间</dt><dd>{formatTime(invite.createdAt)}</dd></div>
                    <div><dt>到期时间</dt><dd>{formatTime(invite.expiresAt)}</dd></div>
                  </dl>
                </MemberDetails>
              </>
            );
          }}
        />
      </PropertyGroup>
      <PropertyGroup key={`users-${tenant.id}`} title="账号与安全" section="users">
        <ActivityList
          items={tenant.users ?? []}
          label="租户账号"
          empty="暂无租户账号"
          renderItem={(user) => {
            const displayName = user.displayName || user.username;

            return (
              <>
                <div className="tenant-activity-item-heading">
                  <strong>{displayName}</strong>
                  <Tag color={user.isActive ? 'green' : 'default'}>{user.isActive ? '启用' : '停用'}</Tag>
                </div>
                {user.email && user.email !== displayName && (
                  <div className="tenant-activity-secondary">{user.email}</div>
                )}
                <MemberDetails identity={displayName} actions={
                  <Button
                    type="text"
                    size="small"
                    disabled={!tenantActive || !user.isActive || !user.email}
                    aria-label={`重置密码 ${user.email || displayName}`}
                    onClick={() => onReset(user.id)}
                  >重置密码</Button>
                }>
                  <dl className="tenant-activity-meta">
                    {!user.email && <div><dt>邮箱</dt><dd>未设置</dd></div>}
                    <div><dt>角色</dt><dd className="tenant-activity-roles">
                      {user.isAdmin && <Tag color="gold">管理员</Tag>}
                      {user.roles?.map((role) => <Tag key={role.id}>{role.label || role.name}</Tag>)}
                      {!user.isAdmin && !user.roles?.length && '—'}
                    </dd></div>
                    <div><dt>最近登录</dt><dd>{formatTime(user.lastLoginAt, '从未登录')}</dd></div>
                  </dl>
                </MemberDetails>
              </>
            );
          }}
        />
      </PropertyGroup>
    </>
  );
}

function formatAuditValues(values: string) {
  try {
    return JSON.stringify(JSON.parse(values), null, 2);
  } catch {
    return values;
  }
}

function AuditItem({ log }: { log: PlatformTenantAuditSummary }) {
  return (
    <>
      <div className="tenant-activity-item-heading">
        <strong>{auditActionLabels.get(log.action) ?? log.action}</strong>
      </div>
      <dl className="tenant-activity-meta">
        <div><dt>资源</dt><dd>
          {auditResourceLabels.get(log.resourceType) ?? log.resourceType}
          {log.resourceId != null && ` #${log.resourceId}`}
        </dd></div>
        <div><dt>时间</dt><dd>{formatTime(log.timestamp)}</dd></div>
      </dl>
      {(log.oldValues || log.newValues) && (
        <details className="tenant-activity-audit-details">
          <summary>查看变更</summary>
          <dl>
            {log.oldValues && <div><dt>原值</dt><dd><pre tabIndex={0}>{formatAuditValues(log.oldValues)}</pre></dd></div>}
            {log.newValues && <div><dt>新值</dt><dd><pre tabIndex={0}>{formatAuditValues(log.newValues)}</pre></dd></div>}
          </dl>
        </details>
      )}
    </>
  );
}

export function TenantAuditGroups({ tenant }: { tenant: PlatformTenantDetail }) {
  return (
    <PropertyGroup key={tenant.id} title="最近审计" section="audit">
      <ActivityList
        items={tenant.recentAuditLogs ?? []}
        label="最近审计记录"
        empty="暂无审计记录"
        renderItem={(log) => <AuditItem log={log} />}
      />
    </PropertyGroup>
  );
}
