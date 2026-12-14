import { useCallback, useState } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { Button, Form, Input, InputNumber, Spin, Switch, message } from 'antd';
import { Network, ShieldCheck } from 'lucide-react';
import { Icon } from '@/components/Icon';
import { StateBlock } from '@/components/StateBlock';
import { adminGetIamSettings, adminUpdateIamSettings } from '@/services/api';
import './identityOverview.css';

interface IamSettingsForm {
  security: {
    password: { min_length: number; require_complexity: boolean; history_count: number };
    login: { lock_threshold: number; lock_minutes: number };
    mfa: { enabled: boolean; require_for_sso: boolean };
  };
  oidc: {
    enabled: boolean;
    issuer: string;
    client_id: string;
    client_secret?: string;
    redirect_uri: string;
    scopes: string;
    subject_claim: string;
    username_claim: string;
    email_claim: string;
    display_name_claim: string;
  };
}

export default function IdentityOverview({ canEditPolicy }: { canEditPolicy: boolean }) {
  const [form] = Form.useForm<IamSettingsForm>();
  const [settings, setSettings] = useState<IamSettingsForm | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [saving, setSaving] = useState(false);

  const applySettings = useCallback((data: IamSettingsForm) => {
    form.setFieldsValue({ ...data, oidc: { ...data.oidc, client_secret: '' } });
    setSettings(data);
  }, [form]);

  const loadSettings = useCallback(async () => {
    setLoadError(false);
    try {
      const response = await adminGetIamSettings();
      const data = response.data?.data;
      if (!data) throw new Error('Missing IAM settings');
      applySettings(data);
    } catch {
      setLoadError(true);
    }
  }, [applySettings]);

  useRequestEffect(() => { void loadSettings(); }, [loadSettings]);

  const saveSettings = async ({ security, oidc: { client_secret, ...oidc } }: IamSettingsForm) => {
    if (!canEditPolicy || saving) return;
    setSaving(true);
    try {
      const response = await adminUpdateIamSettings({
        security,
        oidc: {
          ...oidc,
          ...(client_secret ? { client_secret } : {}),
          require_platform_mfa: security.mfa.require_for_sso,
        },
      });
      applySettings(response.data.data);
      message.success('登录与安全配置已保存');
    } catch {
      message.error('登录与安全配置保存失败');
    } finally {
      setSaving(false);
    }
  };

  const oidc = settings?.oidc;
  const mfaEnabled = settings?.security.mfa.enabled;
  const ssoStatus = oidc?.enabled ? '已启用' : oidc?.issuer && oidc.client_id ? '未启用' : '未配置';

  return (
    <Form
      className="identity-overview"
      form={form}
      layout="vertical"
      disabled={!canEditPolicy || saving}
      onFinish={saveSettings}
    >
      {loadError ? (
        <div className="identity-overview-panel">
          <StateBlock kind="error" title="无法读取登录与安全配置" action={
            <Button disabled={false} onClick={loadSettings}>重试</Button>
          } />
        </div>
      ) : !settings ? (
        <div className="identity-overview-panel identity-overview-loading" role="status">
          <Spin size="small" /> 正在读取登录与安全配置
        </div>
      ) : (
        <>
          <div className="identity-overview-summary">
            <dl>
              <div>
                <dt>登录方式</dt>
                <dd>{oidc?.enabled ? '本地账号 + SSO' : '本地账号'}</dd>
              </div>
              <div>
                <dt>平台 MFA</dt>
                <dd className="identity-overview-status" data-enabled={Boolean(mfaEnabled)}>{mfaEnabled ? '可用' : '未启用'}</dd>
              </div>
              <div>
                <dt>企业 SSO / OIDC</dt>
                <dd className="identity-overview-status" data-enabled={Boolean(oidc?.enabled)}>{ssoStatus}</dd>
              </div>
            </dl>
            <div className="identity-overview-action">
              {canEditPolicy ? (
                <Button type="primary" htmlType="submit" loading={saving}>保存登录与安全配置</Button>
              ) : <span>由平台管理员统一维护</span>}
            </div>
          </div>

          <div className="identity-overview-layout">
            <section className="identity-overview-panel" aria-labelledby="identity-security-title">
              <header>
                <Icon icon={ShieldCheck} />
                <h2 id="identity-security-title">账号安全策略</h2>
              </header>

              <div className="identity-overview-group">
                <h3>密码规则</h3>
                <div className="identity-overview-fields">
                  <Form.Item name={['security', 'password', 'min_length']} label="密码最小长度" rules={[{ required: true }]}>
                    <InputNumber min={6} max={64} />
                  </Form.Item>
                  <Form.Item name={['security', 'password', 'history_count']} label="历史密码防复用">
                    <InputNumber min={0} max={20} />
                  </Form.Item>
                </div>
                <Form.Item className="identity-overview-switch" name={['security', 'password', 'require_complexity']} label="要求复杂密码" valuePropName="checked">
                  <Switch />
                </Form.Item>
              </div>

              <div className="identity-overview-group">
                <h3>登录失败锁定</h3>
                <div className="identity-overview-fields">
                  <Form.Item name={['security', 'login', 'lock_threshold']} label="失败次数上限">
                    <InputNumber min={1} max={20} />
                  </Form.Item>
                  <Form.Item name={['security', 'login', 'lock_minutes']} label="锁定时间（分钟）">
                    <InputNumber min={1} max={1440} />
                  </Form.Item>
                </div>
              </div>

              <div className="identity-overview-group">
                <h3>多因素认证（MFA）</h3>
                <Form.Item className="identity-overview-switch" name={['security', 'mfa', 'enabled']} label="允许平台 MFA" valuePropName="checked">
                  <Switch />
                </Form.Item>
                <Form.Item className="identity-overview-switch" name={['security', 'mfa', 'require_for_sso']} label="SSO 后仍要求平台 MFA" valuePropName="checked">
                  <Switch />
                </Form.Item>
              </div>
            </section>

            <section className="identity-overview-panel" aria-labelledby="identity-oidc-title">
              <header>
                <Icon icon={Network} />
                <h2 id="identity-oidc-title">企业 SSO / OIDC</h2>
              </header>

              <div className="identity-overview-group">
                <Form.Item className="identity-overview-switch" name={['oidc', 'enabled']} label="启用企业 SSO" valuePropName="checked">
                  <Switch />
                </Form.Item>
                <p>使用企业身份提供商登录。账号密码登录仍可使用。</p>
              </div>

              <div className="identity-overview-group">
                <h3>连接参数</h3>
                <div className="identity-overview-fields">
                  <Form.Item className="identity-overview-wide" name={['oidc', 'issuer']} label="Issuer">
                    <Input placeholder="https://sso.example.com/realms/main" />
                  </Form.Item>
                  <Form.Item name={['oidc', 'client_id']} label="Client ID">
                    <Input />
                  </Form.Item>
                  {canEditPolicy && (
                    <Form.Item name={['oidc', 'client_secret']} label="Client Secret">
                      <Input.Password placeholder="留空以保留现有密钥" autoComplete="new-password" />
                    </Form.Item>
                  )}
                  <Form.Item className="identity-overview-wide" name={['oidc', 'redirect_uri']} label="回调地址（Redirect URI）">
                    <Input placeholder="http://localhost:3000/login" />
                  </Form.Item>
                  <Form.Item className="identity-overview-wide" name={['oidc', 'scopes']} label="授权范围（Scopes）">
                    <Input placeholder="openid profile email" />
                  </Form.Item>
                </div>
              </div>

              <div className="identity-overview-group">
                <h3>用户字段映射（Claims）</h3>
                <div className="identity-overview-fields">
                  <Form.Item name={['oidc', 'subject_claim']} label="用户唯一标识">
                    <Input placeholder="sub" />
                  </Form.Item>
                  <Form.Item name={['oidc', 'username_claim']} label="用户名">
                    <Input placeholder="preferred_username" />
                  </Form.Item>
                  <Form.Item name={['oidc', 'email_claim']} label="邮箱">
                    <Input placeholder="email" />
                  </Form.Item>
                  <Form.Item name={['oidc', 'display_name_claim']} label="显示名">
                    <Input placeholder="name" />
                  </Form.Item>
                </div>
              </div>
            </section>
          </div>
        </>
      )}
    </Form>
  );
}
