import { SafetyCertificateOutlined, UserOutlined } from '@/components/Icon/ant';
import type { UserInfo } from '@/stores/authStore';
import './accountSecurity.css';

export default function AccountSecurity({ user, applicationName }: {
  user: UserInfo | null;
  applicationName?: string;
}) {
  const roles = user?.roles?.map(({ label, name }) => label || name).join(' / ');
  const accountType = user?.is_admin ? '系统管理员' : '业务用户';

  return (
    <div className="account-security-workspace">
      <div className="account-security-layout">
        <section className="account-security-card" aria-labelledby="account-identity-title">
          <header className="account-security-card-heading">
            <UserOutlined />
            <h2 id="account-identity-title">账号资料</h2>
          </header>
          <dl className="account-security-details">
            <div><dt>登录账号</dt><dd>{user?.username || '—'}</dd></div>
            <div><dt>邮箱</dt><dd>{user?.email || '未设置'}</dd></div>
            <div><dt>账号类型</dt><dd>{user ? accountType : '—'}</dd></div>
            <div><dt>角色</dt><dd>{roles || '—'}</dd></div>
            <div><dt>当前应用</dt><dd>{applicationName || '—'}</dd></div>
          </dl>
        </section>

        <section className="account-security-card" aria-labelledby="account-login-title">
          <header className="account-security-card-heading">
            <SafetyCertificateOutlined />
            <h2 id="account-login-title">登录安全</h2>
          </header>
          <dl className="account-security-details account-login-details">
            <div><dt>登录密码</dt><dd>暂未开放自助修改</dd></div>
            <div><dt>异地登录提醒</dt><dd>暂未开放个人设置</dd></div>
          </dl>
        </section>
      </div>
    </div>
  );
}
