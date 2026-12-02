import { useEffect, useRef, useState, type ChangeEvent } from 'react';
import { Avatar, Button } from 'antd';
import { isAxiosError } from 'axios';
import { SafetyCertificateOutlined, UploadOutlined, UserOutlined } from '@/components/Icon/ant';
import { authUpdateAvatar } from '@/services/api';
import { useAuthStore, type UserInfo } from '@/stores/authStore';
import { avatarFileAccept, readAvatarImage } from '@/utils/avatarImage';
import './accountSecurity.css';

function isCurrentSession(token: string) {
  return useAuthStore.getState().token === token && localStorage.getItem('mf_token') === token;
}

function AccountAvatarSettings({ user }: { user: UserInfo }) {
  const token = useAuthStore((state) => state.token);
  const picker = useRef<HTMLInputElement>(null);
  const activity = useRef<AbortController | null>(null);
  const [draft, setDraft] = useState<string | null>();
  const [phase, setPhase] = useState<'reading' | 'saving'>();
  const [feedback, setFeedback] = useState<{ error: boolean; text: string }>();

  useEffect(() => {
    setDraft(undefined);
    setPhase(undefined);
    setFeedback(undefined);
    return () => {
      activity.current?.abort();
      activity.current = null;
    };
  }, [token]);

  const chooseImage = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = '';
    if (!file || !token || !isCurrentSession(token) || activity.current) return;
    const controller = new AbortController();
    activity.current = controller;
    setPhase('reading');
    setFeedback(undefined);
    try {
      const avatar = await readAvatarImage(file);
      if (controller.signal.aborted || !isCurrentSession(token)) return;
      setDraft(avatar);
      setFeedback({ error: false, text: '图片已准备好，保存后生效。' });
    } catch (error) {
      if (controller.signal.aborted || !isCurrentSession(token)) return;
      setFeedback({ error: true, text: error instanceof Error ? error.message : '无法读取图片，请重试。' });
    } finally {
      if (activity.current === controller) {
        activity.current = null;
        setPhase(undefined);
      }
    }
  };

  const saveAvatar = async () => {
    if (draft === undefined || !token || !isCurrentSession(token) || activity.current) return;
    const controller = new AbortController();
    activity.current = controller;
    setPhase('saving');
    setFeedback(undefined);
    try {
      const { data } = await authUpdateAvatar(token, draft, controller.signal);
      if (controller.signal.aborted || !useAuthStore.getState().updateAvatar(token, data.avatar_url)) return;
      setDraft(undefined);
      setFeedback({ error: false, text: data.avatar_url ? '头像已更新。' : '已恢复默认头像。' });
    } catch (error) {
      if (controller.signal.aborted || !isCurrentSession(token)) return;
      const detail: unknown = isAxiosError(error) ? error.response?.data?.detail : undefined;
      setFeedback({ error: true, text: typeof detail === 'string' ? detail : '头像保存失败，请重试。' });
    } finally {
      if (activity.current === controller) {
        activity.current = null;
        setPhase(undefined);
      }
    }
  };

  return (
    <section className="account-avatar-settings" aria-labelledby="account-avatar-title" aria-busy={Boolean(phase)}>
      <Avatar
        className="account-avatar-preview"
        size={52}
        src={(draft !== undefined ? draft : user.avatar_url) ?? undefined}
        alt={draft !== undefined ? '头像预览' : '当前头像'}
        icon={<UserOutlined />}
      />
      <div className="account-avatar-content">
        <h3 id="account-avatar-title">个人头像</h3>
        <div className="account-avatar-actions">
          {draft !== undefined ? (
            <>
              <Button size="small" type="primary" loading={phase === 'saving'} disabled={!token} onClick={() => void saveAvatar()}>保存头像</Button>
              <Button size="small" disabled={Boolean(phase)} onClick={() => {
                setDraft(undefined);
                setFeedback(undefined);
              }}>取消</Button>
            </>
          ) : (
            <>
              <Button
                size="small"
                icon={<UploadOutlined />}
                loading={phase === 'reading'}
                disabled={!token}
                aria-describedby="account-avatar-formats"
                onClick={() => picker.current?.click()}
              >选择图片</Button>
              {user.avatar_url && (
                <Button size="small" type="text" disabled={!token || Boolean(phase)} onClick={() => {
                  setDraft(null);
                  setFeedback({ error: false, text: '已选默认头像，保存后生效。' });
                }}>恢复默认</Button>
              )}
            </>
          )}
        </div>
        <input ref={picker} type="file" accept={avatarFileAccept} hidden onChange={(event) => void chooseImage(event)} />
        <p className="account-avatar-formats" id="account-avatar-formats">支持 PNG、JPG 或 WebP，最大 20 MB。</p>
        <p className={`account-avatar-feedback${feedback?.error ? ' is-error' : ''}`} role="status">{feedback?.text}</p>
      </div>
    </section>
  );
}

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
          {user && <AccountAvatarSettings user={user} />}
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
