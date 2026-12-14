import SettingsTabs from '@/components/SettingsTabs';
import { useState } from 'react';
import {
  AuditOutlined,
  BankOutlined,
  SafetyCertificateOutlined,
  TeamOutlined,
  UserSwitchOutlined,
} from '@/components/Icon/ant';
import { isPlatformAdmin, useAuthStore } from '@/stores/authStore';
import IdentityOverview from './IdentityOverview';
import OrganizationManagement from './OrganizationManagement';
import RoleManagement from './RoleManagement';
import TenantManagement from './TenantManagement';
import UserManagement from './UserManagement';
import './identityAccess.css';

interface IdentityAccessManagementProps {
  activeKey?: string;
  onTabChange?: (key: string) => void;
}

export default function IdentityAccessManagement({ activeKey, onTabChange }: IdentityAccessManagementProps) {
  const canManageTenants = useAuthStore(state => isPlatformAdmin(state.user));
  const [localKey, setLocalKey] = useState('overview');
  const requestedKey = activeKey ?? localKey;
  const items = [
    { key: 'overview', label: <span><AuditOutlined /> 访问控制总览</span>, children: <IdentityOverview canEditPolicy={canManageTenants} /> },
    ...(canManageTenants ? [{ key: 'tenants', label: <span><BankOutlined /> 租户管理</span>, children: <TenantManagement active={requestedKey === 'tenants'} /> }] : []),
    { key: 'users', label: <span><TeamOutlined /> 用户管理</span>, children: requestedKey === 'users' && <UserManagement active /> },
    { key: 'roles', label: <span><SafetyCertificateOutlined /> 角色管理</span>, children: requestedKey === 'roles' && <RoleManagement active /> },
    { key: 'orgs', label: <span><UserSwitchOutlined /> 组织管理</span>, children: requestedKey === 'orgs' && <OrganizationManagement active /> },
  ];

  return (
    <div className="identity-access-workspace">
      <SettingsTabs
        className="identity-access-tabs"
        activeKey={items.some(item => item.key === requestedKey) ? requestedKey : 'overview'}
        onChange={(key) => {
          if (activeKey === undefined) setLocalKey(key);
          onTabChange?.(key);
        }}
        items={items}
      />
    </div>
  );
}
