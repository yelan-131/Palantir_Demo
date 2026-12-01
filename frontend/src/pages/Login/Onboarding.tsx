import { Alert, Button, Form, Input, Skeleton, Typography } from 'antd';
import { isAxiosError } from 'axios';
import { LockKeyhole, Mail } from 'lucide-react';
import type { ReactNode } from 'react';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { Icon } from '@/components/Icon';
import {
  acceptTenantInvite,
  authLogout,
  changeAuthPassword,
  confirmAuthPasswordReset,
  previewTenantInvite,
  requestAuthPasswordReset,
} from '@/services/api';
import type { TenantInvitePreview } from '@/services/api';
import { useAuthStore } from '@/stores/authStore';
import LoginBrand from './Brand';
import { tenantAuthPath } from './links';
import './style.css';

function responseStatus(error: unknown) {
  return isAxiosError(error) ? error.response?.status : undefined;
}

function passwordError(error: unknown) {
  const detail = isAxiosError<{ detail?: unknown }>(error) ? error.response?.data?.detail : undefined;
  if (typeof detail === 'string') {
    const length = /^Password must be at least (\d+) characters$/.exec(detail)?.[1];
    if (length) return `密码至少需要 ${length} 个字符。`;
    if (detail === 'Password was used recently') return '请使用近期没有用过的密码。';
    if (detail === 'Password must include at least three character classes') {
      return '密码需包含大写字母、小写字母、数字、符号中的至少三种。';
    }
  }
  return '此密码不符合工作空间的密码规则，请更换密码后重试。';
}

function AuthActionLayout({ title, description, children }: {
  title: string;
  description?: string;
  children: ReactNode;
}) {
  return (
    <main className="technology-login technology-login-action">
      <header className="technology-login-intro"><LoginBrand /></header>
      <section className="technology-login-access" aria-labelledby="auth-action-title">
        <div className="technology-login-form">
          <div className="technology-login-form-head">
            <Typography.Title level={1} id="auth-action-title">{title}</Typography.Title>
            {description && <Typography.Text type="secondary">{description}</Typography.Text>}
          </div>
          {children}
        </div>
      </section>
    </main>
  );
}

interface PasswordFields {
  currentPassword?: string;
  password: string;
}

function PasswordForm({ onSubmit, submitText, saving, error, requireCurrentPassword = false, disabled = false }: {
  onSubmit: (values: PasswordFields) => void | Promise<void>;
  submitText: string;
  saving: boolean;
  error: string;
  requireCurrentPassword?: boolean;
  disabled?: boolean;
}) {
  return (
    <Form layout="vertical" requiredMark={false} onFinish={onSubmit} disabled={saving || disabled}>
      {requireCurrentPassword && (
        <Form.Item name="currentPassword" label="当前密码" rules={[{ required: true, message: '请输入当前密码' }]}>
          <Input.Password prefix={<Icon icon={LockKeyhole} />} autoComplete="current-password" placeholder="请输入当前密码" />
        </Form.Item>
      )}
      <Form.Item name="password" label="新密码" rules={[{ required: true, message: '请输入新密码' }]}>
        <Input.Password prefix={<Icon icon={LockKeyhole} />} autoComplete="new-password" placeholder="请输入新密码" />
      </Form.Item>
      <Form.Item
        name="confirm"
        label="确认新密码"
        dependencies={['password']}
        rules={[
          { required: true, message: '请再次输入新密码' },
          ({ getFieldValue }) => ({
            validator(_, value) {
              return !value || getFieldValue('password') === value
                ? Promise.resolve()
                : Promise.reject(new Error('两次输入的密码不一致'));
            },
          }),
        ]}
      >
        <Input.Password prefix={<Icon icon={LockKeyhole} />} autoComplete="new-password" placeholder="请再次输入新密码" />
      </Form.Item>
      {error && <Alert className="technology-login-error" type="error" message={error} showIcon role="alert" />}
      <Button type="primary" htmlType="submit" loading={saving} block>{submitText}</Button>
    </Form>
  );
}

type InvitationState =
  | { status: 'loading' }
  | { status: 'ready'; invite: TenantInvitePreview }
  | InvitationError;

type InvitationError = { status: 'error'; message: string; canRetry?: boolean; tenantSlug?: string };

function inviteFailure(status?: number): InvitationError {
  if (status === 403) return { status: 'error', message: '此工作空间已停用，请联系邀请人。' };
  if (status === 409) return { status: 'error', message: '此邀请无法激活该账号，请联系邀请人确认。' };
  if (status === 400 || status === 404 || status === 422) {
    return { status: 'error', message: '此邀请已失效，请联系邀请人重新发送。' };
  }
  return { status: 'error', message: '暂时无法验证邀请，请稍后重试。', canRetry: true };
}

function InviteActivation({ token }: { token: string }) {
  const [state, setState] = useState<InvitationState>(token ? { status: 'loading' } : inviteFailure(400));
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const login = useAuthStore((store) => store.login);
  const navigate = useNavigate();

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    setState({ status: 'loading' });
    void previewTenantInvite(token, controller.signal)
      .then(({ data }) => setState({ status: 'ready', invite: data.data }))
      .catch((cause) => {
        if (!controller.signal.aborted) setState(inviteFailure(responseStatus(cause)));
      });
    return () => controller.abort();
  }, [attempt, token]);

  const activate = async (password: string) => {
    if (saving || state.status !== 'ready') return;
    setError('');
    setSaving(true);
    try {
      const { data } = await acceptTenantInvite(token, password);
      login(data.token, data.user);
      navigate('/', { replace: true });
    } catch (cause) {
      const status = responseStatus(cause);
      if (status === 422) {
        setError(passwordError(cause));
      } else if (status === 400 || status === 403 || status === 404 || status === 409) {
        setState({ ...inviteFailure(status), tenantSlug: state.invite.tenantSlug });
      } else {
        setError('暂时无法激活账号，请稍后重试。');
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <AuthActionLayout
      title={state.status === 'ready' ? `加入「${state.invite.tenantName}」` : '接受工作空间邀请'}
      description={state.status === 'ready' ? '设置密码后即可进入工作空间。' : undefined}
    >
      {state.status === 'loading' && (
        <div role="status">
          <Typography.Text type="secondary">正在验证邀请…</Typography.Text>
          <div aria-hidden="true"><Skeleton active title={false} paragraph={{ rows: 2 }} /></div>
        </div>
      )}
      {state.status === 'error' && (
        <>
          <Alert type="error" message={state.message} showIcon />
          {state.canRetry ? (
            <Button className="technology-login-return" onClick={() => setAttempt((value) => value + 1)}>重试</Button>
          ) : (
            <Link to={tenantAuthPath('/login', state.tenantSlug)} className="technology-login-return">前往登录</Link>
          )}
        </>
      )}
      {state.status === 'ready' && (
        <>
          <dl>
            <dt>受邀账号</dt>
            <dd>{state.invite.email}</dd>
          </dl>
          <PasswordForm onSubmit={({ password }) => activate(password)} submitText="激活并进入工作空间" saving={saving} error={error} />
        </>
      )}
    </AuthActionLayout>
  );
}

export function InviteAcceptPage() {
  const [searchParams] = useSearchParams();
  const token = searchParams.get('token')?.trim() ?? '';
  return <InviteActivation token={token} key={token} />;
}

function PasswordResetRequest({ tenantSlug }: { tenantSlug?: string }) {
  const [saving, setSaving] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState('');

  const submit = async ({ email }: { email: string }) => {
    if (saving) return;
    setSaving(true);
    setError('');
    try {
      await requestAuthPasswordReset(email.trim(), tenantSlug);
      setSent(true);
    } catch (cause) {
      const status = responseStatus(cause);
      if (status === 404 || status === 409) {
        setError(tenantSlug ? '工作空间链接无效，请联系管理员。' : '无法根据邮箱确认工作空间，请从专属登录链接发起重置。');
      } else if (status === 403) {
        setError('此工作空间暂时不可用，请联系管理员。');
      } else {
        setError('暂时无法发送重置邮件，请稍后重试。');
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <AuthActionLayout title="找回密码" description={tenantSlug ? `工作空间标识 ${tenantSlug}` : '请输入你的工作邮箱。'}>
      {sent ? (
        <Alert type="success" showIcon message="请求已提交" description="如果该邮箱在工作空间有可用账号，你将收到密码重置邮件。" />
      ) : (
        <Form layout="vertical" requiredMark={false} onFinish={submit} disabled={saving}>
          <Form.Item
            name="email"
            label="工作邮箱"
            rules={[{ required: true, type: 'email', message: '请输入有效的邮箱地址' }]}
          >
            <Input prefix={<Icon icon={Mail} />} type="email" autoComplete="email" autoCapitalize="none" spellCheck={false} placeholder="name@company.com" />
          </Form.Item>
          {error && <Alert className="technology-login-error" type="error" message={error} showIcon />}
          <Button type="primary" htmlType="submit" loading={saving} block>发送重置邮件</Button>
        </Form>
      )}
      <Link to={tenantAuthPath('/login', tenantSlug)} className="technology-login-return">返回登录</Link>
    </AuthActionLayout>
  );
}

function PasswordResetConfirmation({ token, tenantSlug }: { token: string; tenantSlug?: string }) {
  const [saving, setSaving] = useState(false);
  const [unavailable, setUnavailable] = useState(token ? '' : '此重置链接已失效，请重新申请。');
  const [error, setError] = useState('');
  const [completed, setCompleted] = useState<{ tenantSlug?: string } | null>(null);

  const submit = async (password: string) => {
    if (saving || unavailable) return;
    setSaving(true);
    setError('');
    try {
      const { data } = await confirmAuthPasswordReset(token, password);
      setCompleted({ tenantSlug: data.data?.tenantSlug || tenantSlug });
    } catch (cause) {
      const status = responseStatus(cause);
      if (status === 400 || status === 404) {
        setUnavailable('此重置链接已失效，请重新申请。');
      } else if (status === 403) {
        setUnavailable('此工作空间暂时不可用，请联系管理员。');
      } else if (status === 422) {
        setError(passwordError(cause));
      } else {
        setError('暂时无法保存新密码，请稍后重试。');
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <AuthActionLayout title="重置密码">
      {completed ? (
        <>
          <Alert type="success" message="密码已更新" showIcon />
          <Link to={tenantAuthPath('/login', completed.tenantSlug)} state={{ reauthenticate: true }} replace className="technology-login-return">使用新密码登录</Link>
        </>
      ) : unavailable ? (
        <>
          <Alert type="error" message={unavailable} showIcon />
          <Link to={tenantAuthPath('/password-reset', tenantSlug)} replace className="technology-login-return">重新申请重置链接</Link>
        </>
      ) : (
        <PasswordForm onSubmit={({ password }) => submit(password)} submitText="保存新密码" saving={saving} error={error} />
      )}
    </AuthActionLayout>
  );
}

export function PasswordResetPage() {
  const [searchParams] = useSearchParams();
  const tenantSlug = searchParams.get('tenant')?.trim().toLowerCase() || undefined;
  const token = searchParams.get('token');
  return token === null
    ? <PasswordResetRequest tenantSlug={tenantSlug} key={tenantSlug} />
    : <PasswordResetConfirmation token={token.trim()} tenantSlug={tenantSlug} key={token} />;
}

export function RequiredPasswordChangePage() {
  const token = useAuthStore((store) => store.token);
  const tenantSlug = useAuthStore((store) => store.user?.tenant_slug);
  const completePasswordChange = useAuthStore((store) => store.completePasswordChange);
  const logout = useAuthStore((store) => store.logout);
  const navigate = useNavigate();
  const [operation, setOperation] = useState<'save' | 'logout'>();
  const [error, setError] = useState('');

  const submit = async ({ currentPassword, password }: PasswordFields) => {
    if (!token || !currentPassword || operation) return;
    setOperation('save');
    setError('');
    try {
      await changeAuthPassword(currentPassword, password);
      completePasswordChange(token);
    } catch (cause) {
      const code = isAxiosError(cause) ? cause.response?.headers['x-error-code'] : undefined;
      if (code === 'AUTH_CURRENT_PASSWORD_INCORRECT') {
        setError('当前密码不正确，请重试。');
      } else if (responseStatus(cause) === 422) {
        setError(passwordError(cause));
      } else {
        setError('暂时无法保存新密码，请稍后重试。');
      }
    } finally {
      setOperation(undefined);
    }
  };

  const exit = async () => {
    if (operation) return;
    setOperation('logout');
    try {
      await authLogout();
    } catch {
      // Clear the local session even when the server cannot be reached.
    } finally {
      logout();
      navigate(tenantAuthPath('/login', tenantSlug), { replace: true });
    }
  };

  return (
    <AuthActionLayout title="更新密码" description="请先修改密码，再进入工作空间。">
      <PasswordForm
        requireCurrentPassword
        onSubmit={submit}
        submitText="保存并进入工作空间"
        saving={operation === 'save'}
        disabled={operation === 'logout'}
        error={error}
      />
      <div className="technology-login-help">
        <Link to={tenantAuthPath('/password-reset', tenantSlug)}>忘记密码</Link>
        <Button type="link" onClick={() => void exit()} loading={operation === 'logout'} disabled={operation === 'save'}>退出登录</Button>
      </div>
    </AuthActionLayout>
  );
}
