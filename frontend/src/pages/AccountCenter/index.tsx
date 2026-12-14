import ShortFormDrawer from '@/components/ShortFormDrawer';
import { useEditorExit } from '@/hooks/useEditorExit';
import { useListMemory } from '@/hooks/useListMemory';
import { useFormChanges } from '@/hooks/useDiscardChanges';
import EffectiveHarnessPreview from './EffectiveHarnessPreview';
import AccountSecurity from './AccountSecurity';
import { SkillDetails, ToolDetails, registryRisks } from './RegistryDetails';
import SkillInstructions from './SkillInstructions';
import useAISettingsNotification from './useAISettingsNotification';
import SettingsTabs from '@/components/SettingsTabs';
import { useSearchParams } from 'react-router-dom';
import { ServiceCatalogPanel, PurposeModelsPanel, NativeCompactionPanel, type TestTarget } from './AIConfigurationPanels';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import {
  ApiOutlined,
  AppstoreOutlined,
  BellOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  FileSearchOutlined,
  NodeIndexOutlined,
  RobotOutlined,
  RightOutlined,
  SafetyCertificateOutlined,
  SearchOutlined,
  UserOutlined,
} from '@/components/Icon/ant';
import {
  Alert,
  AutoComplete,
  Avatar,
  Button,
  Card,
  Descriptions,
  Divider,
  Drawer,
  Empty,
  Form,
  type FormInstance,
  type FormProps,
  Input,
  Modal,
  Progress,
  Radio,
  Row,
  Segmented,
  Select,
  Space,
  Switch,
  Tag,
  Table,
  Tabs,
  Typography,
  Col,
  Collapse,
  message,
} from 'antd';
import cytoscape from 'cytoscape';
import dagre from 'cytoscape-dagre';
import { isPlatformAdmin, useAuthStore } from '../../stores/authStore';
import WorkspacePreferences from './WorkspacePreferences';
import { useShellPreferences } from '../../hooks/useShellPreferences';
import {
  adminListUsers,
  closeAgentConversation,
  deleteAIMemory,
  discoverAIServiceModels,
  type AIModelDiscoveryConnection,
  getAIAgentRegistry,
  parseAIRegistrySkill,
  type SkillMarkdown,
  getClosedLoopConfig,
  getAISettings,
  previewAISettings,
  listAgentConversations,
  listAIMemories,
  listAuditDetails,
  listAuditLogs,
  seedAIAgentRegistry,
  testSavedAISettings,
  updateAIAgentRegistry,
  updateAISettings,
} from '../../services/api';
import { formatServerDateTime, parseServerDate } from '../../utils/dateTime';
import './ai-settings.css';
import './account.css';
import '../../components/AiChatWidget/aiPanels.css';
import AISettingsWorkspace, { AISettingsSaveActions } from './AISettingsWorkspace';
import { getSkillDisplayTitle, getToolHelp, toolAvailability, toolEffects } from './aiRegistryHelp';

cytoscape.use(dagre);

interface CurrentApplication {
  name?: string;
}

interface AccountCenterProps {
  currentApplication?: CurrentApplication | null;
}

const { Title, Text } = Typography;
const AI_SETTINGS_STORAGE_KEY = 'mf_ai_assistant_settings';
const GLM_AI_DEFAULTS = {
  provider: 'glm',
  baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
  chatModel: 'glm-5.1',
  reasoningModel: 'glm-5.1',
  embeddingModel: 'embedding-3',
  visionModel: 'glm-4v-plus',
};
const GLM_CODING_PLAN_DEFAULTS = {
  ...GLM_AI_DEFAULTS,
  baseUrl: 'https://open.bigmodel.cn/api/coding/paas/v4',
  chatModel: 'GLM-5.1',
  reasoningModel: 'GLM-5.1',
};
const DEEPSEEK_AI_DEFAULTS = {
  provider: 'deepseek',
  baseUrl: 'https://api.deepseek.com',
  chatModel: 'deepseek-flash',
  reasoningModel: 'deepseek-v4-pro',
};

interface AuditLogRecord {
  id: number;
  tenant_id?: number | null;
  user_id?: number | null;
  action: string;
  resource_type: string;
  resource_id?: number | null;
  old_values?: string | null;
  new_values?: string | null;
  timestamp?: string | null;
  category?: string;
  risk?: 'normal' | 'high';
  has_details?: boolean;
  form_id?: number | null;
  form_name?: string | null;
  ip_address?: string | null;
  operation_source?: string | null;
  ai_run_id?: string | null;
}

function normalizeAISettings(settings: Record<string, any>): Record<string, any> {
  // Presets fill a draft explicitly. Saving never rewrites a custom model ID
  // or a user-provided gateway URL based on its spelling.
  const normalized: Record<string, any> = { ...settings, provider: settings.provider || 'glm' };
  delete normalized.domains;
  return normalized;
}

function normalizeLocalAISettings(settings: Record<string, any>) {
  const localSettings = normalizeAISettings(settings);
  delete localSettings.apiKey;
  delete localSettings.api_key;
  delete localSettings.modelServices;
  delete localSettings.modelAssignments;
  delete localSettings.agentRegistry;
  return localSettings;
}

function readLocalAISettings() {
  const rawSettings = localStorage.getItem(AI_SETTINGS_STORAGE_KEY);
  if (!rawSettings) return {};

  try {
    const parsedSettings = JSON.parse(rawSettings);
    const settings = parsedSettings && typeof parsedSettings === 'object' && !Array.isArray(parsedSettings)
      ? parsedSettings
      : {};
    const localSettings = normalizeLocalAISettings(settings);
    if ('apiKey' in settings || 'agentRegistry' in settings) {
      localStorage.setItem(AI_SETTINGS_STORAGE_KEY, JSON.stringify(localSettings));
    }
    return localSettings;
  } catch {
    return {};
  }
}

function saveLocalAISettings(settings: Record<string, unknown>) {
  localStorage.setItem(AI_SETTINGS_STORAGE_KEY, JSON.stringify(normalizeLocalAISettings(settings)));
}

export default function AccountCenter({ currentApplication }: AccountCenterProps) {
  const user = useAuthStore((s) => s.user);
  const [accountParams, setAccountParams] = useSearchParams();
  const accountTab = accountParams.get('tab') === 'preferences' || (!accountParams.has('tab') && accountParams.get('section') === 'preferences') ? 'preferences' : 'account';
  const roleLabel = user?.is_admin ? '系统管理员' : user?.roles?.[0]?.label || '业务用户';
  const accountName = user?.display_name || user?.username || '当前账号';
  const accountContact = user?.email || user?.username;

  return (
    <div className="account-center-page account-settings-unified">
      <div className="account-center-head">
        <Space size={16} align="center">
          <Avatar size={32} src={user?.avatar_url ?? undefined} icon={<UserOutlined />} style={{ backgroundColor: 'var(--mf-primary)' }} />
          <div>
            <Title level={3} title={accountName}>{accountName}</Title>
            {accountContact && accountContact !== accountName && <Text type="secondary" title={accountContact}>{accountContact}</Text>}
          </div>
        </Space>
        <Tag title={roleLabel} color={user?.is_admin ? 'gold' : 'blue'}>{roleLabel}</Tag>
      </div>

      <div className="account-center-tabs">
        <SettingsTabs
          className="account-settings-tabs"
          key={`${user?.tenant_id ?? 'default'}:${user?.id ?? 'anonymous'}`}
          activeKey={accountTab}
          onChange={tab => { const next = new URLSearchParams(accountParams); next.delete('section'); next.set('tab', tab); setAccountParams(next); }}
          items={[
            { key: 'account', label: '身份与安全', forceRender: true, children: <AccountSecurity user={user} applicationName={currentApplication?.name} /> },
            { key: 'preferences', label: '工作偏好', forceRender: true, children: <WorkspacePreferences /> },
          ]}
        />
      </div>
    </div>
  );
}

function PersonalAIPanel() {
  const [memories, setMemories] = useState<any[]>([]);
  const [conversations, setConversations] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);

  const refresh = async () => {
    setLoading(true);
    try {
      const [memoryResponse, conversationResponse] = await Promise.all([
        listAIMemories({ include_candidates: true, limit: 50 }),
        listAgentConversations({ include_closed: true, limit: 50 }),
      ]);
      setMemories(memoryResponse.data?.data || []);
      setConversations(conversationResponse.data?.data || []);
    } catch {
      message.warning('AI 记忆或历史暂时不可用');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refresh();
  }, []);

  return (
    <div className="account-center-grid two-columns">
      <Card title="我的 AI 记忆" className="account-panel-card">
        <Table
          size="small"
          loading={loading}
          rowKey="memory_id"
          dataSource={memories}
          pagination={{ pageSize: 6 }}
          columns={[
            { title: '类型', dataIndex: 'memory_type', width: 110, render: (value) => <Tag>{value || 'summary'}</Tag> },
            { title: '摘要', dataIndex: 'summary', ellipsis: true },
            { title: '状态', dataIndex: 'status', width: 90 },
            {
              title: '操作',
              width: 82,
              render: (_, record: any) => (
                <Button
                  size="small"
                  danger
                  icon={<DeleteOutlined />}
                  onClick={async () => {
                    await deleteAIMemory(record.memory_id);
                    message.success('AI 记忆已删除');
                    void refresh();
                  }}
                />
              ),
            },
          ]}
        />
      </Card>
      <Card title="我的 AI 历史窗口" className="account-panel-card">
        <Table
          size="small"
          loading={loading}
          rowKey="conversation_id"
          dataSource={conversations}
          pagination={{ pageSize: 6 }}
          columns={[
            { title: '标题', dataIndex: 'title', ellipsis: true },
            { title: '页面', dataIndex: 'page', width: 150, ellipsis: true },
            { title: '状态', dataIndex: 'status', width: 80 },
            {
              title: '操作',
              width: 82,
              render: (_, record: any) => (
                <Button
                  size="small"
                  danger
                  disabled={record.status === 'closed'}
                  onClick={async () => {
                    await closeAgentConversation(record.conversation_id);
                    message.success('AI 窗口已关闭');
                    void refresh();
                  }}
                >
                  关闭
                </Button>
              ),
            },
          ]}
        />
      </Card>
    </div>
  );
}

function AIPlatformPanel() {
  const [form] = Form.useForm();

  return (
    <div className="account-center-grid three-columns">
      <Card size="small" title="基础模型配置" className="account-panel-card">
        <Form
          form={form}
          layout="vertical"
          initialValues={{
            defaultModel: 'gpt-4o',
            fallbackModel: 'gpt-4o-mini',
            temperature: 'balanced',
            streaming: true,
            tools: ['query', 'report'],
            auditEnabled: true,
            retentionDays: 90,
          }}
        >
          <Form.Item name="defaultModel" label="默认模型">
            <Select
              options={[
                { label: 'GPT-4o', value: 'gpt-4o' },
                { label: 'GPT-4o mini', value: 'gpt-4o-mini' },
                { label: '企业私有模型（预留）', value: 'private-model', disabled: true },
              ]}
            />
          </Form.Item>
          <Form.Item name="fallbackModel" label="备用模型">
            <Select
              options={[
                { label: 'GPT-4o mini', value: 'gpt-4o-mini' },
                { label: 'GPT-4o', value: 'gpt-4o' },
              ]}
            />
          </Form.Item>
          <Form.Item name="temperature" label="回答风格">
            <Radio.Group>
              <Radio value="strict">严谨</Radio>
              <Radio value="balanced">均衡</Radio>
              <Radio value="creative">发散</Radio>
            </Radio.Group>
          </Form.Item>
          <Form.Item name="streaming" label="流式输出" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Card>

      <Card size="small" title="知识与工具权限" className="account-panel-card">
        <Form form={form} layout="vertical">
          <Form.Item name="tools" label="允许调用的工具">
            <Select
              mode="multiple"
              options={[
                { label: '数据查询', value: 'query' },
                { label: '生成报表', value: 'report' },
                { label: '触发流程', value: 'workflow' },
                { label: '修改配置（高风险）', value: 'config' },
              ]}
            />
          </Form.Item>
          <Form.Item name="highRiskConfirm" label="高风险操作二次确认" valuePropName="checked">
            <Switch defaultChecked />
          </Form.Item>
        </Form>
      </Card>

      <Card size="small" title="安全与审计策略" className="account-panel-card">
        <Form form={form} layout="vertical">
          <Form.Item name="auditEnabled" label="保存对话与工具调用日志" valuePropName="checked">
            <Switch />
          </Form.Item>
          <Form.Item name="retentionDays" label="对话保留天数">
            <Select
              options={[
                { label: '30 天', value: 30 },
                { label: '90 天', value: 90 },
                { label: '180 天', value: 180 },
              ]}
            />
          </Form.Item>
          <Button
            type="primary"
            icon={<RobotOutlined />}
            onClick={() => {
              saveLocalAISettings(form.getFieldsValue());
              message.success('AI 与平台设置已保存');
            }}
          >
            保存 AI 设置
          </Button>
        </Form>
      </Card>
    </div>
  );
}

export function AIPlatformPanelV2() {
  const user = useAuthStore(state => state.user);
  const canManageGlobalSettings = isPlatformAdmin(user);
  return <AISettingsPanel key={`${user?.tenant_id}:${user?.id}:${canManageGlobalSettings}`} canManageGlobalSettings={canManageGlobalSettings} />;
}

// Own one Ant form per edit session. Ant refreshes callback refs on every render,
// so using a ref callback to initialize the form would reset edits as users type.
function RegistryForm({ controller, capture, track, ...props }: Pick<FormProps, 'disabled' | 'onFinish' | 'initialValues' | 'onValuesChange'> & {
  children: React.ReactNode;
  controller: React.Ref<FormInstance>;
  capture: (values: object) => void;
  track: (values: object) => void;
}) {
  const [form] = Form.useForm();
  useLayoutEffect(() => capture(form.getFieldsValue(true)), [form, capture]);
  return <Form {...props} ref={controller} form={form} layout="vertical" scrollToFirstError={{ focus: true, block: 'nearest' }}
    onValuesChange={(changed, values) => {
      props.onValuesChange?.(changed, values);
      track(form.getFieldsValue(true));
    }} />;
}

function AISettingsPanel({ canManageGlobalSettings }: { canManageGlobalSettings: boolean }) {
  const { notify, contextHolder: aiNoticeHolder } = useAISettingsNotification();
  const [form] = Form.useForm();
  const [permissionRuleForm] = Form.useForm();
  const [validationRuleForm] = Form.useForm();
  const skillForm = useRef<FormInstance>(null);
  const toolForm = useRef<FormInstance>(null);
  const [permissionRuleEditor, setPermissionRuleEditor] = useState<{ open: boolean; index: number | null }>({ open: false, index: null });
  const [validationRuleEditor, setValidationRuleEditor] = useState<{ open: boolean; index: number | null }>({ open: false, index: null });
  const [skillEditor, setSkillEditor] = useState<{ open: boolean; index: number | null; readOnly?: boolean; imported?: SkillMarkdown }>({ open: false, index: null });
  const [importingSkill, setImportingSkill] = useState(false);
  const skillFileInput = useRef<HTMLInputElement>(null);
  const [toolEditor, setToolEditor] = useState<{ open: boolean; index: number | null; readOnly?: boolean }>({ open: false, index: null });
  const [registrySaving, setRegistrySaving] = useState(false);
  const [registrySelection, setRegistrySelection] = useState<Partial<Record<'skills' | 'tools', string>>>({});
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [registryLoaded, setRegistryLoaded] = useState(false);
  const [registryLoadError, setRegistryLoadError] = useState('');
  const [aiParams, setAIParams] = useSearchParams();
  const requestedSection = aiParams.get('tab');
  const activeSettingsSection = canManageGlobalSettings
    ? requestedSection === 'models' || requestedSection === 'agent-registry' || requestedSection === 'safety' ? requestedSection : 'connection'
    : 'agent-registry';
  useEffect(() => {
    if (!canManageGlobalSettings && requestedSection && requestedSection !== 'agent-registry') {
      const next = new URLSearchParams(aiParams);
      next.set('tab', 'agent-registry');
      setAIParams(next, { replace: true });
    }
  }, [aiParams, canManageGlobalSettings, requestedSection, setAIParams]);
  const setActiveSettingsSection = (section: string) => setAIParams(previous => {
    const next = new URLSearchParams(previous);
    next.set('tab', section);
    return next;
  });
  const [persistedSettings, setPersistedSettings] = useState<Record<string, any> | null>(null);
  const [loadError, setLoadError] = useState('');
  const [runtimeStatus, setRuntimeStatus] = useState<Record<string, any>>({});
  const [connectionResult, setConnectionResult] = useState<{ ok: boolean; message: string } | null>(null);
  const savedSettings = useMemo(() => {
    if (!canManageGlobalSettings) return {};
    try {
      return readLocalAISettings();
    } catch {
      return {};
    }
  }, [canManageGlobalSettings]);

  const defaultSettings = useMemo(() => ({
    aiEnabled: true,
    ...GLM_AI_DEFAULTS,
    apiKey: '',
    organization: '',
    project: '',
    temperature: 'strict',
    maxTokens: 2048,
    timeoutSeconds: 30,
    retryCount: 2,
    streaming: true,
    qaEnabled: true,
    assistEnabled: true,
    proactiveEnabled: false,
    agentMode: 'draft',
    tools: ['query', 'report', 'draft'],
    highRiskConfirm: true,
    sensitiveMasking: true,
    forbiddenActions: ['auto_order', 'delete_data', 'change_permission'],
    guestAccess: 'disabled',
    rolePolicies: [
      { role: 'admin', enabled: true, capabilities: ['qa', 'rag', 'business_query', 'report', 'draft', 'save_draft', 'workflow', 'config'], domains: ['production', 'quality', 'maintenance', 'supply-chain', 'workflow', 'low-code'], agentMode: 'save_after_confirm' },
      { role: 'production_manager', enabled: true, capabilities: ['qa', 'rag', 'business_query', 'report', 'draft', 'save_draft', 'workflow'], domains: ['production', 'maintenance', 'workflow'], agentMode: 'save_after_confirm' },
      { role: 'quality_engineer', enabled: true, capabilities: ['qa', 'rag', 'business_query', 'report', 'draft', 'save_draft'], domains: ['quality'], agentMode: 'save_after_confirm' },
      { role: 'maintenance_manager', enabled: true, capabilities: ['qa', 'rag', 'business_query', 'report', 'draft', 'save_draft'], domains: ['maintenance'], agentMode: 'save_after_confirm' },
      { role: 'supply_chain_manager', enabled: true, capabilities: ['qa', 'rag', 'business_query', 'report', 'draft', 'save_draft'], domains: ['supply-chain'], agentMode: 'save_after_confirm' },
      { role: 'viewer', enabled: true, capabilities: ['qa', 'rag', 'report'], domains: ['production', 'quality', 'maintenance', 'supply-chain'], agentMode: 'readonly' },
    ],
    riskPolicy: { low: 'allow', medium: 'confirm', high: 'confirm_and_audit', critical: 'blocked' },
    ragEnabled: false,
    knowledgeScopes: ['project_docs', 'sop'],
    topK: 5,
    similarityThreshold: '0.72',
    auditEnabled: true,
    recordToolCalls: true,
    retentionDays: 90,
    dailyLimit: 1000,
    userDailyLimit: 100,
    harnessPolicy: { reasoning_effort: null, initialize_timeout_seconds: 30, request_timeout_seconds: null, streamIdleTimeoutMs: null, contextWindow: null, compaction: { enabled: true, thresholdRatio: 0.8, retainRatio: 0.16 } },
    contextPolicy: { recentMessageLimit: 10, maxContextTokens: 32768, showContextSources: true },
    ragPolicy: { enabled: true, topK: 5, maxEvidenceChars: 1200, similarityThreshold: 0.15 },
    memoryPolicy: {
      enabled: false,
      recallLimit: 5,
      allowedTypes: ['summary', 'fact', 'preference', 'task_state', 'decision'],
      defaultVisibility: 'private',
      retentionDays: 90,
    },
    compactionPolicy: {
      enabled: true,
      triggerMessageCount: 20,
      triggerTokenCount: 12000,
      compactOnClose: true,
      summaryDetail: 'standard',
    },
    safetyPolicy: {
      sensitiveMasking: true,
      blockSecretMemory: true,
      highRiskConfirm: true,
      agentLoopMode: 'harness',
      toolTimeoutSeconds: 30,
      enabledHooks: ['enforce_permissions', 'validate_before_confirmation', 'validate_before_tool', 'validate_after_tool', 'audit_tool_use'],
      permissionRules: [],
      validationRules: [],
    },
    agentRegistry: {
      skills: [],
      tools: [],
      handlerKeys: [],
      source: undefined,
    },
  }), []);

  useRequestEffect(() => {
    let cancelled = false;

    const loadBackendSettings = async () => {
      try {
        const response = await getAISettings();
        const backendSettings = response.data?.settings || response.data?.data?.settings || response.data?.data;
        if (cancelled) return;
        if (backendSettings && typeof backendSettings === 'object' && !Array.isArray(backendSettings)) {
          const mergedSettings = normalizeAISettings({ ...defaultSettings, ...savedSettings, ...backendSettings });
          delete mergedSettings.agentRegistry;
          form.setFieldsValue(mergedSettings);
          saveLocalAISettings(mergedSettings);
          setRuntimeStatus(response.data?.runtime || {});
          setPersistedSettings(mergedSettings);
          setLoaded(true);
          setDirty(false);
        } else {
          setLoadError('后端返回的 AI 设置格式有误，请刷新后重试。');
        }
      } catch {
        if (!cancelled) {
          setLoadError('后端设置加载失败。当前显示本地草稿，请刷新后重试；尚未确认这些配置生效。');
        }
      }
    };

    const loadRegistry = async () => {
      try {
        const response = await getAIAgentRegistry();
        const registry = response.data?.data;
        if (cancelled) return;
        if (!registry) throw new Error('注册表响应为空');
        form.setFieldsValue({ agentRegistry: {
          skills: Object.values(registry.skills || {}),
          tools: Object.values(registry.tools || {}),
          handlerKeys: registry.handlerKeys || [],
          source: registry.source,
        } });
        setRegistryLoaded(true);
      } catch {
        if (!cancelled) setRegistryLoadError('技能和工具加载失败，请刷新后重试。');
      }
    };

    if (canManageGlobalSettings) void loadBackendSettings();
    void loadRegistry();

    return () => {
      cancelled = true;
    };
  }, [canManageGlobalSettings, defaultSettings, form, savedSettings]);

  const saveLocalSettings = (values: Record<string, unknown>) => {
    saveLocalAISettings(values);
  };

  const aiRoleOptions = [
    { label: '管理员', value: 'admin' },
    { label: '生产经理', value: 'production_manager' },
    { label: '质量工程师', value: 'quality_engineer' },
    { label: '维护经理', value: 'maintenance_manager' },
    { label: '供应链经理', value: 'supply_chain_manager' },
    { label: '操作员', value: 'operator' },
    { label: '只读用户', value: 'viewer' },
  ];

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
  const hookOptions = [
    { label: '权限检查（始终执行）', value: 'enforce_permissions', disabled: true },
    { label: '确认前校验', value: 'validate_before_confirmation' },
    { label: '执行前校验', value: 'validate_before_tool' },
    { label: '执行后校验', value: 'validate_after_tool' },
    { label: '记录工具审计', value: 'audit_tool_use' },
  ];
  const validationPhaseOptions = [
    { label: '确认前', value: 'pre_confirmation' },
    { label: '执行前', value: 'pre_tool' },
    { label: '执行后', value: 'post_tool' },
  ];
  const validationRuleTypeOptions = [
    { label: '字段必填', value: 'field_required' },
    { label: '字段等于', value: 'field_equals' },
    { label: '数值下限', value: 'min_number' },
    { label: '数值上限', value: 'max_number' },
    { label: '结果非空', value: 'non_empty_result' },
  ];
  const watchedSettings = Form.useWatch([], { form, preserve: true }) || {};
  const rolePolicies = watchedSettings.rolePolicies || defaultSettings.rolePolicies;
  const safetyPolicy = watchedSettings.safetyPolicy || defaultSettings.safetyPolicy;
  const permissionRules = Array.isArray(safetyPolicy.permissionRules) ? safetyPolicy.permissionRules : [];
  const validationRules = Array.isArray(safetyPolicy.validationRules) ? safetyPolicy.validationRules : [];
  const agentRegistry = watchedSettings.agentRegistry || defaultSettings.agentRegistry;
  const registrySkills = Array.isArray(agentRegistry.skills) ? agentRegistry.skills : [];
  const registryTools = Array.isArray(agentRegistry.tools) ? agentRegistry.tools : [];
  const registryHandlerKeys: string[] = Array.isArray(agentRegistry.handlerKeys) ? agentRegistry.handlerKeys : [];
  const toolsByName = new Map<string, any>(registryTools.map((tool: any) => [tool.name, tool]));
  const registryToolOptions: { label: string; value: string }[] = registryTools.map((tool: any) => ({
    label: `${getToolHelp(tool.name)?.title || tool.title || tool.name} · ${tool.name}`, value: tool.name,
  }));
  const registryHandlerOptions = (registryHandlerKeys.length ? registryHandlerKeys : ['not_implemented'])
    .map((handler: string) => ({ label: handler, value: handler }));

  const updateSafetyRules = (key: 'permissionRules' | 'validationRules', rules: any[]) => {
    form.setFieldsValue({ safetyPolicy: { ...(form.getFieldValue('safetyPolicy') || {}), [key]: rules } });
    setDirty(true);
  };

  const parseJsonField = (value: string | undefined, fallback: Record<string, unknown> = {}) => {
    if (!value || !value.trim()) return fallback;
    try {
      return JSON.parse(value);
    } catch {
      throw new Error('Invalid JSON');
    }
  };

  const persistAgentRegistry = async (nextRegistry: Record<string, any>, successTitle = '注册表已更新') => {
    setRegistrySaving(true);
    try {
      const response = await updateAIAgentRegistry({ skills: nextRegistry.skills, tools: nextRegistry.tools });
      const data = response.data?.data;
      const activated = {
        skills: Object.values(data?.skills || {}),
        tools: Object.values(data?.tools || {}),
        handlerKeys: data?.handlerKeys || nextRegistry.handlerKeys || [],
        source: data?.source || 'database',
      };
      form.setFieldsValue({ agentRegistry: activated });
      notify('success', successTitle);
      return true;
    } catch (error: any) {
      notify('error', '注册表更新失败', errorText(error));
      return false;
    } finally {
      setRegistrySaving(false);
    }
  };

  const changeRegistryItem = async (kind: 'skills' | 'tools', name: string, action: 'toggle' | 'delete') => {
    if (registrySaving) return;
    const rows = kind === 'skills' ? registrySkills : registryTools;
    const item = rows.find((row: any) => row.name === name);
    if (!item) return;
    if (action === 'delete' && item.enabled !== false) {
      notify('warning', '暂不能删除', '请先成功停用此项，再删除');
      return;
    }
    const next = action === 'delete' ? rows.filter((row: any) => row.name !== name) : rows.map((row: any) => row.name === name ? { ...row, enabled: row.enabled === false } : row);
    const saved = await persistAgentRegistry({ ...agentRegistry, skills: registrySkills, tools: registryTools, [kind]: next }, `${action === 'delete' ? '已删除' : item.enabled === false ? '已启用' : '已停用'} ${name}`);
    if (saved && action === 'delete') {
      setRegistrySelection(previous => previous[kind] === name ? { ...previous, [kind]: undefined } : previous);
    }
  };

  const seedAgentRegistry = async () => {
    setRegistrySaving(true);
    try {
      const response = await seedAIAgentRegistry();
      const data = response.data?.data;
      const activated = {
        skills: Object.values(data?.skills || {}),
        tools: Object.values(data?.tools || {}),
        handlerKeys: data?.handlerKeys || [],
        source: data?.source || 'database',
      };
      form.setFieldsValue({ agentRegistry: activated });
      notify('success', '默认技能与工具已导入');
    } catch (error: any) {
      notify('error', '导入失败', errorText(error));
    } finally {
      setRegistrySaving(false);
    }
  };

  const openSkillEditor = (index: number | null, readOnly = false) => setSkillEditor({ open: true, index, readOnly });
  const importSkill = async (file: File) => {
    if (file.size > 400_000) {
      notify('error', '导入失败', 'SKILL.md 文件过大');
      return;
    }
    setImportingSkill(true);
    try {
      const markdown = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
      const { data: { data: imported } } = await parseAIRegistrySkill(markdown);
      setSkillEditor({ open: true, index: null, imported });
    } catch (error) {
      notify('error', '导入失败', error instanceof TypeError ? '请使用 UTF-8 编码的 SKILL.md 文件' : errorText(error));
    } finally {
      setImportingSkill(false);
    }
  };
  const selectedSkill = skillEditor.index === null ? undefined : registrySkills[skillEditor.index];
  const { dirty: skillDirty, capture: captureSkill, track: trackSkill } = useFormChanges();
  const { dirty: toolDirty, capture: captureTool, track: trackTool } = useFormChanges();
  const permissionRuleChanges = useFormChanges();
  const validationRuleChanges = useFormChanges();
  const closeRegistry = () => {
    if (permissionRuleEditor.open) setPermissionRuleEditor({ open: false, index: null });
    if (validationRuleEditor.open) setValidationRuleEditor({ open: false, index: null });
    if (skillEditor.open) setSkillEditor({ open: false, index: null });
    if (toolEditor.open) setToolEditor({ open: false, index: null });
  };
  // Only one editor can be open. Share the navigation blocker across dialogs and drawers.
  const registryGuard = useEditorExit({
    open: permissionRuleEditor.open || validationRuleEditor.open ||
      (skillEditor.open && !skillEditor.readOnly) || (toolEditor.open && !toolEditor.readOnly),
    dirty: permissionRuleEditor.open ? permissionRuleChanges.dirty : validationRuleEditor.open ? validationRuleChanges.dirty :
      skillEditor.open ? skillDirty : toolDirty, busy: registrySaving,
    changesRecord: search => new URLSearchParams(search).get('tab') !== requestedSection,
    onDiscard: closeRegistry, onLeave: closeRegistry,
  });
  const saveSkill: FormProps['onFinish'] = async ({ instructions, version_bump, ...values }) => {
    if (registrySaving || registryGuard.confirming || !skillForm.current) return;
    const next = [...registrySkills];
    const item = {
      ...(selectedSkill ? {} : { capability_level: 'assisted', confirmation_policy: 'confirm_token' }),
      ...skillEditor.imported,
      ...selectedSkill, ...values, enabled: values.enabled !== false,
      title: values.title?.trim() || values.name,
      ...(typeof instructions === 'string' ? { instructions } : {}),
      ...(selectedSkill && version_bump === 'major' ? { version_bump } : {}),
    };
    if (skillEditor.index === null) next.push(item);
    else next[skillEditor.index] = item;
    if (await persistAgentRegistry({ ...agentRegistry, skills: next, tools: registryTools })) setSkillEditor({ open: false, index: null });
  };

  const openToolEditor = (index: number | null, readOnly = false) => setToolEditor({ open: true, index, readOnly });
  const selectedTool = toolEditor.index === null ? undefined : registryTools[toolEditor.index];
  const isCanvasTool = Boolean(selectedTool?.handler_key?.startsWith('ui.component_page.'));
  const hasPlatformInputSchema = isCanvasTool || /^(pages|applications|menus)\./.test(selectedTool?.handler_key || '');

  const saveTool: FormProps['onFinish'] = async (values) => {
    if (registrySaving || registryGuard.confirming || !toolForm.current) return;
    let inputSchema: Record<string, unknown>;
    let outputSchema: Record<string, unknown>;
    try {
      inputSchema = parseJsonField(values.input_schema_json);
      outputSchema = parseJsonField(values.output_schema_json);
    } catch {
      notify('error', '配置格式有误', '输入和输出 Schema 必须是有效的 JSON');
      return;
    }
    const { input_schema_json, output_schema_json, version_bump, ...rest } = values;
    void input_schema_json;
    void output_schema_json;
    const next = [...registryTools];
    const item = {
      ...selectedTool,
      ...rest,
      enabled: rest.enabled !== false,
      input_schema: inputSchema,
      output_schema: outputSchema,
      ...(selectedTool && version_bump === 'major' ? { version_bump } : {}),
    };
    if (toolEditor.index === null) next.push(item);
    else next[toolEditor.index] = item;
    if (await persistAgentRegistry({ ...agentRegistry, skills: registrySkills, tools: next })) setToolEditor({ open: false, index: null });
  };

  const openPermissionRuleEditor = (index: number | null) => {
    permissionRuleForm.resetFields();
    permissionRuleForm.setFieldsValue(index === null ? { action: 'ask', tool: '*', riskThreshold: 'high' } : permissionRules[index]);
    permissionRuleChanges.capture(permissionRuleForm.getFieldsValue(true));
    setPermissionRuleEditor({ open: true, index });
  };

  const savePermissionRule = (values: Record<string, unknown>) => {
    const next = [...permissionRules];
    if (permissionRuleEditor.index === null) next.push(values);
    else next[permissionRuleEditor.index] = values;
    updateSafetyRules('permissionRules', next);
    setPermissionRuleEditor({ open: false, index: null });
  };

  const openValidationRuleEditor = (index: number | null) => {
    validationRuleForm.resetFields();
    validationRuleForm.setFieldsValue(index === null ? { phase: 'pre_tool', tool: '*', severity: 'warning', ruleType: 'field_required' } : validationRules[index]);
    validationRuleChanges.capture(validationRuleForm.getFieldsValue(true));
    setValidationRuleEditor({ open: true, index });
  };

  const saveValidationRule = (values: Record<string, unknown>) => {
    const next = [...validationRules];
    if (validationRuleEditor.index === null) next.push(values);
    else next[validationRuleEditor.index] = values;
    updateSafetyRules('validationRules', next);
    setValidationRuleEditor({ open: false, index: null });
  };

  const applyProviderPreset = (provider: string) => {
    setDirty(true);
    setConnectionResult(null);
    const preset = provider === 'glm' ? GLM_AI_DEFAULTS : provider === 'deepseek' ? DEEPSEEK_AI_DEFAULTS : { provider, baseUrl: provider === 'openai' ? 'https://api.openai.com/v1' : '', chatModel: '', reasoningModel: '' };
    const nextSettings = { ...form.getFieldsValue(true), ...preset, apiKey: '', organization: '', project: '', visionModel: provider === 'glm' ? GLM_AI_DEFAULTS.visionModel : 'disabled' };
    form.setFieldsValue(nextSettings);
    saveLocalSettings(nextSettings);
  };

  const applyGlmPreset = (preset: 'api' | 'coding') => {
    const target = preset === 'coding' ? GLM_CODING_PLAN_DEFAULTS : GLM_AI_DEFAULTS;
    if (form.getFieldValue('provider') === 'glm' && form.getFieldValue('baseUrl') === target.baseUrl) return;
    setDirty(true);
    setConnectionResult(null);
    const nextSettings = {
      ...form.getFieldsValue(true),
      ...(preset === 'coding' ? GLM_CODING_PLAN_DEFAULTS : GLM_AI_DEFAULTS),
      apiKey: '',
    };
    form.setFieldsValue(nextSettings);
    saveLocalSettings(nextSettings);
  };

  const collectSettings = async () => {
    try {
      await form.validateFields();
    } catch (error: any) {
      const field = error?.errorFields?.[0]?.name?.[0];
      if (['provider', 'baseUrl', 'apiKey', 'modelServices'].includes(field)) setActiveSettingsSection('connection');
      else if (['chatModel', 'reasoningModel', 'visionModel', 'modelAssignments'].includes(field)) setActiveSettingsSection('models');
      throw error;
    }
    const values = normalizeAISettings(form.getFieldsValue(true));
    delete values.agentRegistry;
    // Canonical policies replace the legacy duplicate fields.
    ['ragEnabled', 'topK', 'similarityThreshold', 'highRiskConfirm', 'sensitiveMasking', 'tools', 'knowledgeScopes', 'dailyLimit', 'userDailyLimit', 'retentionDays', 'proactiveEnabled', 'streaming', 'temperature', 'embeddingModel'].forEach(key => delete values[key]);
    return values;
  };
  const errorText = (error: any) => {
    const fieldError = error?.errorFields?.[0]?.errors?.[0];
    if (fieldError) return fieldError;
    const detail = error?.response?.data?.detail;
    return typeof detail === 'string' ? detail : detail?.message || error?.message || '请检查配置后重试';
  };
  const handleSaveToBackend = async () => {
    if (!canManageGlobalSettings) return;
    setSaving(true);
    try {
      const values = await collectSettings();
      const response = await updateAISettings(values);
      const persisted = response.data?.data;
      form.setFieldsValue(persisted);
      setPersistedSettings({ ...form.getFieldsValue(true), ...persisted });
      saveLocalSettings(persisted);
      setRuntimeStatus(response.data?.runtime || {});
      setDirty(false);
      if ((response.data?.runtime?.issues || []).length) notify('warning', '配置已保存', '模型接入尚未就绪，请检查配置并测试连接');
      else notify('success', '配置已保存', '后续请求使用新配置，可通过连接测试验证模型服务');
    } catch (error) {
      notify('error', '配置未保存', errorText(error));
    } finally { setSaving(false); }
  };
  const handleTestConnection = async (target?: TestTarget) => {
    if (!canManageGlobalSettings) return;
    setTesting(true);
    setConnectionResult(null);
    try {
      const values = await collectSettings();
      const response = await testSavedAISettings({ ...values, _testTarget: target });
      setConnectionResult({ ok: Boolean(response.data?.ok), message: response.data?.message || '连接测试结束' });
    } catch (error) {
      setConnectionResult({ ok: false, message: errorText(error) });
    } finally { setTesting(false); }
  };

  const handleQueryModels = async (serviceId: string) => {
    if (!canManageGlobalSettings) throw new Error('需要平台管理员权限');
    const services: AIModelDiscoveryConnection[] = form.getFieldValue('modelServices') || [];
    const service = services.find(item => item.id === serviceId);
    if (!service?.baseUrl?.trim()) throw new Error('请先填写当前服务的地址');

    const { id, provider, baseUrl, apiKey, organization, project, timeoutSeconds } = service;
    try {
      const response = await discoverAIServiceModels({ id, provider, baseUrl, apiKey, organization, project, timeoutSeconds });
      return response.data.data.models;
    } catch (error) {
      throw new Error(errorText(error));
    }
  };

  const resetDraft = () => {
    if (!persistedSettings) return;
    form.setFieldsValue({ ...persistedSettings, agentRegistry: form.getFieldValue('agentRegistry') });
    saveLocalSettings(persistedSettings);
    setDirty(false);
    setConnectionResult(null);
  };
  const saveActions = <AISettingsSaveActions loaded={loaded} dirty={dirty} saving={saving} testing={testing} loadError={loadError} onSave={handleSaveToBackend} onReset={resetDraft} />;
  const openRegistryDetail = (kind: 'skills' | 'tools', name: string) => {
    const rows = kind === 'skills' ? registrySkills : registryTools;
    const index = rows.findIndex((row: RegistryTableRecord) => row.name === name);
    if (index < 0) return;
    setRegistrySelection(previous => ({ ...previous, [kind]: name }));
    const openEditor = kind === 'skills' ? openSkillEditor : openToolEditor;
    openEditor(index, true);
  };
  const registryRow = (kind: 'skills' | 'tools', name: string) => ({
    tabIndex: 0,
    'aria-selected': registrySelection[kind] === name,
    onClick: () => openRegistryDetail(kind, name),
    onKeyDown: (event: React.KeyboardEvent<HTMLTableRowElement>) => {
      if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return;
      event.preventDefault();
      openRegistryDetail(kind, name);
    },
  });
  const registryActions = (kind: 'skills' | 'tools') => {
    const rows = kind === 'skills' ? registrySkills : registryTools;
    const openEditor = kind === 'skills' ? openSkillEditor : openToolEditor;
    const label = kind === 'skills' ? '技能' : '工具';
    const index = rows.findIndex((row: any) => row.name === registrySelection[kind]);
    const item = rows[index];
    const disabled = registrySaving || !item;
    const selectionHint = item ? undefined : `请先选择${label}`;

    return (
      <Space size={6} wrap>
        {kind === 'skills' && <>
          <Button size="small" loading={registrySaving} disabled={importingSkill} onClick={seedAgentRegistry}>导入默认注册表</Button>
          <Button size="small" loading={importingSkill} disabled={registrySaving} onClick={() => skillFileInput.current?.click()}>
            导入 SKILL.md
          </Button>
          <input ref={skillFileInput} type="file" accept=".md,.markdown" hidden onChange={event => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = '';
            if (file) void importSkill(file);
          }} />
        </>}
        <Button size="small" disabled={disabled} title={selectionHint} onClick={() => openEditor(index)}>编辑</Button>
        <Button size="small" disabled={disabled} title={selectionHint} onClick={() => changeRegistryItem(kind, item.name, 'toggle')}>
          {item?.enabled === false ? '启用' : '停用'}
        </Button>
        <Button
          size="small"
          danger
          disabled={disabled || item?.enabled !== false}
          title={selectionHint ?? (item?.enabled !== false ? '请先成功停用后再删除' : undefined)}
          onClick={() => changeRegistryItem(kind, item.name, 'delete')}
        >
          删除
        </Button>
        <Button size="small" type="primary" loading={registrySaving} disabled={kind === 'skills' && importingSkill} onClick={() => openEditor(null)}>添加{label}</Button>
      </Space>
    );
  };

  type RegistryRecordInfo = {
    created_by?: string; created_by_name?: string; created_at?: string;
    updated_by?: string; updated_by_name?: string; updated_at?: string;
    release_version?: string;
  };
  type RegistryTableRecord = RegistryRecordInfo & { name: string; title?: string; enabled?: boolean; handler_key?: string };
  const registryActor = (value?: string, name?: string) => {
    if (value === 'admin') return '超级管理员（admin）';
    return name || (value && (/^\d+$/.test(value) ? `未知用户（ID ${value}）` : value)) || '未记录';
  };
  const registryVersionColumn = {
    title: '版本号', dataIndex: 'release_version', width: 84, render: (value?: string) => value || '—',
  };
  const registryAuditColumns = [
    { title: '创建人', dataIndex: 'created_by', width: 128, ellipsis: true, render: (value: string, record: RegistryTableRecord) => registryActor(value, record.created_by_name) },
    { title: '创建时间', dataIndex: 'created_at', width: 150, render: (value?: string) => formatServerDateTime(value, '—') },
    { title: '更新人', dataIndex: 'updated_by', width: 128, ellipsis: true, render: (value: string, record: RegistryTableRecord) => registryActor(value, record.updated_by_name) },
    { title: '更新时间', dataIndex: 'updated_at', width: 150, render: (value?: string) => formatServerDateTime(value, '—') },
  ];
  const registryRecordInfo = (record: RegistryRecordInfo) => (
    <section className="ai-registry-dialog-section">
      <h4>记录信息</h4>
      <Descriptions size="small" column={{ xs: 1, sm: 2 }} items={[
        { key: 'version', label: '版本号', children: record.release_version || '—' },
        { key: 'creator', label: '创建人', children: registryActor(record.created_by, record.created_by_name) },
        { key: 'created', label: '创建时间', children: formatServerDateTime(record.created_at, '—') },
        { key: 'updater', label: '更新人', children: registryActor(record.updated_by, record.updated_by_name) },
        { key: 'updated', label: '更新时间', children: formatServerDateTime(record.updated_at, '—') },
      ]} />
    </section>
  );
  const registryVersionEditor = (record?: RegistryRecordInfo) => (
    <Row gutter={16}>
      <Col xs={24} sm={8}>
        <Form.Item label={record ? '当前版本' : '初始版本'}>
          <Typography.Text>{record ? record.release_version || '—' : '1.0'}</Typography.Text>
        </Form.Item>
      </Col>
      {record && <Col xs={24} sm={16}>
        <Form.Item name="version_bump" label="更新幅度" initialValue="patch"
          extra="实际修改保存后升版。大更新将第二位置零。">
          <Select options={[
            { value: 'patch', label: '小更新（第二位加 1）' },
            { value: 'major', label: '大更新（第一位加 1）' },
          ]} />
        </Form.Item>
      </Col>}
    </Row>
  );
  const advancedSections = [
    {
      key: 'agent-registry',
      label: '技能与工具注册表',
      children: (
        <div className="ai-registry-workspace">{registryLoadError && <Alert type="error" showIcon message={registryLoadError} />}<SettingsTabs className="ai-registry-tabs" defaultActiveKey="skills" items={[{ key: 'skills', label: `技能 (${registrySkills.length})`, children: <Card className="ai-registry-card" title="技能注册表" extra={registryActions('skills')}>
          <Table
            size="small"
            pagination={false}
            scroll={{ x: 900, y: '100%' }}
            rowKey={(record: any) => record.name || record.title}
            dataSource={registrySkills}
            rowClassName="ai-registry-row"
            onRow={record => registryRow('skills', record.name)}
            columns={[
              { title: '序号', key: 'row-number', width: 56, align: 'center', render: (_, __, index) => index + 1 },
              { title: '状态', dataIndex: 'enabled', width: 88, render: (value) => <Tag color={value === false ? 'default' : 'green'}>{value === false ? '已停用' : '已启用'}</Tag> },
              {
                title: '名称', dataIndex: 'name', ellipsis: true,
                render: (name, record) => (
                  <button type="button" className="ai-registry-link" title={name} aria-haspopup="dialog" onClick={event => {
                    event.stopPropagation();
                    openRegistryDetail('skills', name);
                  }}>{getSkillDisplayTitle(name, record.title)}</button>
                ),
              },
              registryVersionColumn,
              ...registryAuditColumns,
            ]}
            locale={{ emptyText: '尚未注册技能' }}
          />
          </Card> }, { key: 'tools', label: `工具 (${registryTools.length})`, children: <Card className="ai-registry-card" title="工具注册表" extra={registryActions('tools')}>
          <Table
            size="small"
            pagination={false}
            scroll={{ x: 1150, y: '100%' }}
            rowKey={(record: any) => record.name || record.title}
            dataSource={registryTools}
            rowClassName="ai-registry-row"
            onRow={record => registryRow('tools', record.name)}
            columns={[
              { title: '序号', key: 'row-number', width: 56, align: 'center', render: (_, __, index) => index + 1 },
              { title: '状态', width: 88, render: (_, tool) => <Tag color={toolAvailability(tool) === '已接入' ? 'green' : 'default'}>{toolAvailability(tool)}</Tag> },
              {
                title: '名称', dataIndex: 'name', ellipsis: true,
                render: (name, record) => (
                  <button type="button" className="ai-registry-link" title={name} aria-haspopup="dialog" onClick={event => {
                    event.stopPropagation();
                    openRegistryDetail('tools', name);
                  }}>{getToolHelp(name)?.title || record.title || name}</button>
                ),
              },
              { title: '处理器', dataIndex: 'handler_key', ellipsis: true },
              { title: '操作类型', dataIndex: 'side_effect', width: 130, render: value => toolEffects[value] || value || '—' },
              registryVersionColumn,
              ...registryAuditColumns,
            ]}
            locale={{ emptyText: '尚未注册工具' }}
          />
          </Card> }]} />
        </div>
      ),
    },
  ];
  const settingsSections = [
    { key: 'connection', children: <ServiceCatalogPanel form={form} values={watchedSettings} active={activeSettingsSection === 'connection'} onChange={() => { setDirty(true); setConnectionResult(null); }} onTest={handleTestConnection} queryModels={handleQueryModels} testing={testing} /> },
    { key: 'models', children: <PurposeModelsPanel values={watchedSettings} onTest={handleTestConnection} testing={testing} /> },
    ...advancedSections.filter(section => section.key === 'agent-registry'),
    {
      key: 'safety',
      children: <div className="ai-settings-safety">
        <div className="ai-safety-grid">
          <div className="ai-safety-column">
            <Card title="执行策略" className="settings-section ai-safety-card">
              <div className="ai-safety-fields">
                <Form.Item name="agentMode" label="Agent 执行模式">
                  <Select options={[
                    { value: 'off', label: '关闭' },
                    { value: 'readonly', label: '只读查询' },
                    { value: 'draft', label: '仅生成草稿' },
                    { value: 'confirm', label: '确认后执行' },
                  ]} />
                </Form.Item>
                <Form.Item name={['safetyPolicy', 'toolTimeoutSeconds']} label="工具超时 · 秒">
                  <Input type="number" min={1} max={180} />
                </Form.Item>
              </div>
            </Card>
            <NativeCompactionPanel />
          </div>
          <div className="ai-safety-column">
            <Card title="安全护栏" className="settings-section ai-safety-card">
              <div className="ai-safety-rows">
                <div className="ai-safety-row">
                  <span>数据访问</span>
                  <span className="ai-safety-rule">按当前用户的权限访问</span>
                </div>
                <div className="ai-safety-row">
                  <span>写入平台数据</span>
                  <span className="ai-safety-rule">执行前必须确认</span>
                </div>
              </div>
              <Form.Item name="forbiddenActions" label="禁止动作" extra="保存后，后端会拦截这里选中的操作类别或工具。">
                <Select mode="multiple" placeholder="选择要禁止的操作或工具" options={[
                  { label: '操作类别', options: [
                    { label: '自动下单', value: 'auto_order' },
                    { label: '删除数据', value: 'delete_data' },
                    { label: '修改权限', value: 'change_permission' },
                    { label: '所有配置写入', value: 'publish_config' },
                  ] },
                  { label: '注册工具', options: registryToolOptions },
                ]} />
              </Form.Item>
              <div className="ai-safety-rows">
                <label className="ai-safety-row">
                  <span>AI 上下文脱敏</span>
                  <Form.Item name={['safetyPolicy', 'sensitiveMasking']} valuePropName="checked" noStyle>
                    <Switch aria-label="AI 上下文脱敏" />
                  </Form.Item>
                </label>
              </div>
              <p className="ai-safety-note">遮盖发送给模型的上下文和工具结果中的常见密钥与令牌。</p>
            </Card>
            <Card title="审计记录" className="settings-section ai-safety-card">
              <div className="ai-safety-rows">
                <label className="ai-safety-row">
                  <span>记录 AI 审计事件</span>
                  <Form.Item name="auditEnabled" valuePropName="checked" noStyle>
                    <Switch aria-label="记录 AI 审计事件" />
                  </Form.Item>
                </label>
                <label className="ai-safety-row">
                  <span>记录工具调用</span>
                  <Form.Item name="recordToolCalls" valuePropName="checked" noStyle>
                    <Switch aria-label="记录工具调用" />
                  </Form.Item>
                </label>
              </div>
              <p className="ai-safety-note">在「审计与日志」查看执行记录。</p>
            </Card>
          </div>
        </div>
        <Collapse className="ai-safety-advanced" items={[{
          key: 'advanced-rules',
          label: '高级规则',
          children: <>
            <div className="ai-safety-fields">
              <Form.Item name={['safetyPolicy', 'enabledHooks']} label="平台工具校验与审计" className="ai-policy-compact-item">
                <Select mode="multiple" options={hookOptions} />
              </Form.Item>
            </div>
            <div className="ai-policy-rule-head">
              <Text strong>工具权限规则</Text>
              <Button size="small" onClick={() => openPermissionRuleEditor(null)}>添加规则</Button>
            </div>
            <Table
              size="small"
              pagination={false}
              scroll={{ x: 560 }}
              rowKey={(_, index) => `permission-${index}`}
              dataSource={permissionRules}
              columns={[
                { title: '策略', dataIndex: 'action', width: 90, render: (value) => <Tag color={value === 'deny' ? 'red' : value === 'ask' ? 'gold' : 'green'}>{String(value || 'ask')}</Tag> },
                { title: '工具', dataIndex: 'tool', ellipsis: true },
                { title: '角色', dataIndex: 'role', ellipsis: true },
                { title: '风险', dataIndex: 'riskThreshold', width: 90 },
                {
                  title: '',
                  width: 120,
                  render: (_, __, index) => (
                    <Space size={4}>
                      <Button size="small" onClick={() => openPermissionRuleEditor(index)}>编辑</Button>
                      <Button size="small" danger onClick={() => updateSafetyRules('permissionRules', permissionRules.filter((_: any, itemIndex: number) => itemIndex !== index))}>删除</Button>
                    </Space>
                  ),
                },
              ]}
              locale={{ emptyText: '尚未设置额外权限规则' }}
            />
            <div className="ai-policy-rule-head">
              <Text strong>工具校验规则</Text>
              <Button size="small" onClick={() => openValidationRuleEditor(null)}>添加规则</Button>
            </div>
            <Table
              size="small"
              pagination={false}
              scroll={{ x: 560 }}
              rowKey={(_, index) => `validation-${index}`}
              dataSource={validationRules}
              columns={[
                { title: '阶段', dataIndex: 'phase', width: 130 },
                { title: '工具', dataIndex: 'tool', ellipsis: true },
                { title: '级别', dataIndex: 'severity', width: 90, render: (value) => <Tag color={value === 'error' ? 'red' : 'gold'}>{String(value || 'warning')}</Tag> },
                { title: '规则', dataIndex: 'ruleType', width: 140 },
                {
                  title: '',
                  width: 120,
                  render: (_, __, index) => (
                    <Space size={4}>
                      <Button size="small" onClick={() => openValidationRuleEditor(index)}>编辑</Button>
                      <Button size="small" danger onClick={() => updateSafetyRules('validationRules', validationRules.filter((_: any, itemIndex: number) => itemIndex !== index))}>删除</Button>
                    </Space>
                  ),
                },
              ]}
              locale={{ emptyText: '尚未设置额外校验规则' }}
            />
          </>,
        }]} />
      </div>,
    },
  ];
  const onDraftChange = (changed: Record<string, any>, values: Record<string, any>) => {
    if (changed.modelServices && persistedSettings?.modelServices) {
      const services = values.modelServices || [];
      let cleared = false;
      const next = services.map((service: any) => {
        const previous = persistedSettings.modelServices.find((item: any) => item.id === service.id);
        if (service.apiKey === '********' && previous && previous.baseUrl !== service.baseUrl) { cleared = true; return { ...service, apiKey: '' }; }
        return service;
      });
      if (cleared) form.setFieldsValue({ modelServices: next });
    }
    setDirty(true);
    setConnectionResult(null);
  };

  return (
    <div className={`account-admin-section ai-settings-page${activeSettingsSection === 'agent-registry' ? ' ai-settings-registry-active' : ''}`}>
      {aiNoticeHolder}
      <Form form={form} layout="vertical" initialValues={{ ...defaultSettings, ...savedSettings }} className="ai-platform-form" onValuesChange={onDraftChange}>
        <AISettingsWorkspace canManageGlobalSettings={canManageGlobalSettings} registryLoaded={registryLoaded} effectivePreview={<EffectiveHarnessPreview onError={description => notify('error', '参数预览失败', description)} values={watchedSettings} onPreview={async () => (await previewAISettings(await collectSettings())).data} />} sections={settingsSections} active={activeSettingsSection} onSelect={setActiveSettingsSection} loaded={loaded} saving={saving} testing={testing} loadError={loadError} sdkVersion={runtimeStatus.sdkVersion} connectionResult={connectionResult} saveActions={activeSettingsSection !== 'agent-registry' || dirty ? saveActions : null} />
      </Form>
      {registryGuard.discardDialog}
      <ShortFormDrawer
        title={permissionRuleEditor.index === null ? '添加工具权限规则' : '编辑工具权限规则'}
        guardNavigation={false} open={permissionRuleEditor.open}
        onSubmit={() => permissionRuleForm.submit()} dirty={false} submitText="应用"
        onClose={registryGuard.requestClose}
      >
        <Form form={permissionRuleForm} layout="vertical" onFinish={savePermissionRule}
          onValuesChange={() => permissionRuleChanges.track(permissionRuleForm.getFieldsValue(true))}>
          <Form.Item name="action" label="处理策略" rules={[{ required: true }]}>
            <Select options={[{ label: '允许', value: 'allow' }, { label: '请求确认', value: 'ask' }, { label: '禁止', value: 'deny' }]} />
          </Form.Item>
          <Form.Item name="tool" label="工具匹配表达式" rules={[{ required: true }]}>
            <Input placeholder="forms.*" />
          </Form.Item>
          <Form.Item name="role" label="角色匹配表达式">
            <Input placeholder="admin / viewer / *" />
          </Form.Item>
          <Form.Item name="riskThreshold" label="风险阈值">
            <Select allowClear options={[{ label: '低', value: 'low' }, { label: '中', value: 'medium' }, { label: '高', value: 'high' }, { label: '严重', value: 'critical' }]} />
          </Form.Item>
          <Form.Item name="reason" label="说明">
            <Input />
          </Form.Item>
        </Form>
      </ShortFormDrawer>
      <ShortFormDrawer
        title={validationRuleEditor.index === null ? '添加校验规则' : '编辑校验规则'}
        guardNavigation={false} open={validationRuleEditor.open}
        onSubmit={() => validationRuleForm.submit()} dirty={false} submitText="应用"
        onClose={registryGuard.requestClose}
      >
        <Form form={validationRuleForm} layout="vertical" onFinish={saveValidationRule}
          onValuesChange={() => validationRuleChanges.track(validationRuleForm.getFieldsValue(true))}>
          <Form.Item name="phase" label="校验阶段" rules={[{ required: true }]}>
            <Select options={validationPhaseOptions} />
          </Form.Item>
          <Form.Item name="tool" label="工具匹配表达式" rules={[{ required: true }]}>
            <Input placeholder="forms.create_form_definition" />
          </Form.Item>
          <Form.Item name="severity" label="校验级别" rules={[{ required: true }]}>
            <Select options={[{ label: '警告', value: 'warning' }, { label: '错误', value: 'error' }]} />
          </Form.Item>
          <Form.Item name="ruleType" label="规则类型" rules={[{ required: true }]}>
            <Select options={validationRuleTypeOptions} />
          </Form.Item>
          <Form.Item name="field" label="字段路径">
            <Input placeholder="form.name" />
          </Form.Item>
          <Form.Item name="value" label="值 / 阈值">
            <Input />
          </Form.Item>
          <Form.Item name="message" label="提示信息">
            <Input />
          </Form.Item>
        </Form>
      </ShortFormDrawer>
      <Modal
        title={skillEditor.readOnly && selectedSkill ? (
          <div className="ai-registry-detail-title">
            <span>{getSkillDisplayTitle(selectedSkill.name, selectedSkill.title)}</span>
            <span className="ai-registry-status" data-active={selectedSkill.enabled !== false}>
              {selectedSkill.enabled === false ? '已停用' : '已启用'}
            </span>
          </div>
        ) : skillEditor.imported ? '导入技能' : skillEditor.index === null ? '添加技能' : '编辑技能'}
        open={skillEditor.open}
        onOk={() => skillForm.current?.submit()}
        confirmLoading={registrySaving}
        keyboard={!registrySaving && !registryGuard.confirming}
        maskClosable={!registrySaving && !registryGuard.confirming}
        cancelButtonProps={{ disabled: registrySaving }}
        onCancel={registryGuard.requestClose}
        destroyOnHidden
        width={800}
        centered
        className={`ai-registry-dialog ai-skill-dialog${skillEditor.readOnly ? ' ai-registry-detail' : ''}`}
        okText="保存技能"
        footer={skillEditor.readOnly ? (
          <Space>
            <Button onClick={() => setSkillEditor({ open: false, index: null })}>关闭</Button>
            <Button type="primary" disabled={registrySaving || saving || testing || !loaded} onClick={() => setSkillEditor(previous => ({ ...previous, readOnly: false }))}>编辑技能</Button>
          </Space>
        ) : undefined}
      >
        {skillEditor.open && (skillEditor.readOnly ? selectedSkill && (
          <SkillDetails key={selectedSkill.name} skill={selectedSkill} tools={toolsByName}
            capabilities={aiCapabilityOptions} domains={aiDomainOptions} recordInfo={registryRecordInfo(selectedSkill)} />
        ) : (
          <RegistryForm controller={skillForm} capture={captureSkill} track={trackSkill} disabled={registrySaving} onFinish={saveSkill}
            initialValues={selectedSkill ?? {
              description: '', ...skillEditor.imported,
              enabled: false, risk_level: 'medium', allowed_tools: [], default_tool: null,
            }}
            onValuesChange={({ allowed_tools }, values) => {
              if (allowed_tools && values.default_tool && !allowed_tools.includes(values.default_tool)) {
                skillForm.current?.setFieldValue('default_tool', null);
              }
            }}
          >
            <div className="ai-skill-document">
              <section className="ai-skill-frontmatter" aria-labelledby="ai-skill-metadata">
                <div className="ai-skill-steps-heading">
                  <h3 id="ai-skill-metadata">技能元数据</h3>
                </div>
                <Form.Item name="name" label={<code>name</code>} rules={[
                  { required: true, whitespace: true, message: '请输入技能名称' },
                  {
                    validator: (_, value) => !value || value === selectedSkill?.name || /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(value) && value.length <= 64
                      ? Promise.resolve()
                      : Promise.reject(new Error('使用 1–64 个小写字母、数字或单连字符')),
                  },
                  {
                    validator: (_, value) => value === selectedSkill?.name || !registrySkills.some((skill: any) => skill.name === value)
                      ? Promise.resolve()
                      : Promise.reject(new Error('已有同名技能，请使用其他名称')),
                  },
                ]}>
                  <Input placeholder="analyze-form-records" disabled={Boolean(selectedSkill)} />
                </Form.Item>
                {registryVersionEditor(selectedSkill)}
                <Form.Item name="description" label={<code>description</code>} rules={[
                  { required: true, whitespace: true, message: '请说明技能的用途和适用场景' },
                  { max: 1024, message: '技能描述最多 1024 个字符' },
                ]}>
                  <Input.TextArea autoFocus={Boolean(selectedSkill)} autoSize={{ minRows: 2, maxRows: 6 }} placeholder="说明技能能做什么，以及何时使用" />
                </Form.Item>
              </section>
              <section className="ai-skill-steps" aria-labelledby="ai-skill-steps">
                <div className="ai-skill-steps-heading">
                  <h3 id="ai-skill-steps">技能正文</h3>
                  <span>Markdown</span>
                </div>
                <Form.Item name="instructions" noStyle>
                  <SkillInstructions key={selectedSkill?.name ?? ''} name={selectedSkill?.name} />
                </Form.Item>
              </section>
              <details className="ai-skill-advanced">
                <summary>平台配置</summary>
                <section className="ai-registry-dialog-section">
                  <Form.Item name="title" label="显示名称" extra="用于技能列表和详情标题，可填写中文。">
                    <Input placeholder="留空时使用技能名称" />
                  </Form.Item>
                </section>
                <section className="ai-registry-dialog-section" aria-labelledby="ai-skill-tools">
                  <h3 id="ai-skill-tools">平台工具映射（可选）</h3>
                  <Form.Item name="allowed_tools" label="依赖工具" extra="用于技能启用校验。实际调用仍按平台权限和执行策略检查。">
                    <Select mode="multiple" showSearch options={registryToolOptions} />
                  </Form.Item>
                  <Form.Item noStyle dependencies={['allowed_tools']}>
                    {({ getFieldValue }) => {
                      const allowed: string[] = getFieldValue('allowed_tools') ?? [];
                      const current = getFieldValue('default_tool');
                      const options = registryToolOptions.filter(option => allowed.includes(option.value) || option.value === current);
                      return (
                        <Form.Item name="default_tool" label="默认工具" extra="动作未指定工具时使用。">
                          <Select allowClear showSearch options={options} />
                        </Form.Item>
                      );
                    }}
                  </Form.Item>
                </section>
                <section className="ai-registry-dialog-section">
                  <h4>平台执行策略</h4>
                  <Row gutter={12}>
                    <Col xs={24} sm={12}>
                      <Form.Item name="risk_level" label="风险等级">
                        <Select options={registryRisks} />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={12}>
                      <Form.Item name="permission_capability" label="所需能力">
                        <Select allowClear options={aiCapabilityOptions} />
                      </Form.Item>
                    </Col>
                  </Row>
                  <Row gutter={12}>
                    <Col xs={24} sm={12}>
                      <Form.Item name="domain" label="业务域">
                        <Select allowClear options={aiDomainOptions} />
                      </Form.Item>
                    </Col>
                    <Col xs={24} sm={12}>
                      <Form.Item name="enabled" label="启用" valuePropName="checked" getValueProps={value => ({ checked: value !== false })}>
                        <Switch />
                      </Form.Item>
                    </Col>
                  </Row>
                  <p>工具调用按平台权限和执行规则检查，写入操作需确认。</p>
                </section>
                {selectedSkill && registryRecordInfo(selectedSkill)}
              </details>
            </div>
          </RegistryForm>
        ))}
      </Modal>
      <Modal
        title={toolEditor.readOnly && selectedTool ? (
          <div className="ai-registry-detail-title">
            <span>{getToolHelp(selectedTool.name)?.title || selectedTool.title || selectedTool.name}</span>
            <span className="ai-registry-status" data-active={toolAvailability(selectedTool) === '已接入'}>
              {toolAvailability(selectedTool)}
            </span>
          </div>
        ) : toolEditor.index === null ? '添加工具' : '编辑工具'}
        open={toolEditor.open}
        onOk={() => toolForm.current?.submit()}
        confirmLoading={registrySaving}
        keyboard={!registrySaving && !registryGuard.confirming}
        maskClosable={!registrySaving && !registryGuard.confirming}
        cancelButtonProps={{ disabled: registrySaving }}
        onCancel={registryGuard.requestClose}
        destroyOnHidden
        width={760}
        centered
        className={`ai-registry-dialog${toolEditor.readOnly ? ' ai-registry-detail' : ''}`}
        okText="保存工具"
        footer={toolEditor.readOnly ? (
          <Space>
            <Button onClick={() => setToolEditor({ open: false, index: null })}>关闭</Button>
            <Button type="primary" disabled={registrySaving || saving || testing || !loaded} onClick={() => setToolEditor(previous => ({ ...previous, readOnly: false }))}>编辑工具</Button>
          </Space>
        ) : undefined}
      >
        {toolEditor.open && (toolEditor.readOnly ? selectedTool && (
          <ToolDetails key={selectedTool.name} tool={selectedTool}
            capabilities={aiCapabilityOptions} recordInfo={registryRecordInfo(selectedTool)} />
        ) : (
          <RegistryForm controller={toolForm} capture={captureTool} track={trackTool} disabled={registrySaving} onFinish={saveTool}
            initialValues={{
            handler_key: 'not_implemented', side_effect: 'read', risk_level: 'low',
            permission_check: 'qa', dry_run_supported: true, audit_required: false,
            ...selectedTool,
            enabled: selectedTool ? selectedTool.enabled !== false : false,
            input_schema_json: JSON.stringify(selectedTool?.input_schema ?? {}, null, 2),
            output_schema_json: JSON.stringify(selectedTool?.output_schema ?? {}, null, 2),
          }}>
            <section className="ai-registry-dialog-section" aria-labelledby="ai-tool-metadata">
              <h3 id="ai-tool-metadata">工具定义</h3>
              <Row gutter={16}>
                <Col xs={24} sm={12}>
                  <Form.Item name="name" label="工具标识" rules={[{ required: true }]}>
                    <Input readOnly={isCanvasTool} placeholder="forms.query_records" />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="title" label="显示名称" rules={[{ required: true }]}>
                    <Input autoFocus={Boolean(selectedTool)} />
                  </Form.Item>
                </Col>
              </Row>
              {registryVersionEditor(selectedTool)}
              <Form.Item name="description" label="描述">
                <Input.TextArea autoSize={{ minRows: 3, maxRows: 8 }} />
              </Form.Item>
            </section>
            <section className="ai-registry-dialog-section" aria-labelledby="ai-tool-policy">
              <h3 id="ai-tool-policy">平台执行策略</h3>
              <Row gutter={12}>
                <Col xs={24} sm={12}>
                  <Form.Item name="handler_key" label="业务处理器" rules={[{ required: true }]}>
                    <Select disabled={isCanvasTool} showSearch options={registryHandlerOptions.filter(option => isCanvasTool || !option.value.startsWith('ui.component_page.'))} />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="side_effect" label="操作类型">
                    <Select disabled={isCanvasTool} options={[
                      { label: '读取', value: 'read' },
                      { label: '草稿写入', value: 'draft_write' },
                      { label: '记录修改', value: 'record_write' },
                      { label: '配置写入', value: 'configuration_write' },
                      { label: '流程操作', value: 'workflow_action' },
                      { label: '外部写入', value: 'external_write' },
                    ]} />
                  </Form.Item>
                </Col>
              </Row>
              <Row gutter={12}>
                <Col xs={24} sm={12}>
                  <Form.Item name="risk_level" label="风险等级">
                    <Select options={registryRisks} />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="permission_check" label="所需能力">
                    <Select disabled={isCanvasTool} allowClear options={aiCapabilityOptions} />
                  </Form.Item>
                </Col>
              </Row>
              <Row gutter={12}>
                <Col xs={24} sm={12}>
                  <Form.Item name="dry_run_supported" label="支持预演" valuePropName="checked">
                    <Switch />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="audit_required" label="必须审计" valuePropName="checked">
                    <Switch />
                  </Form.Item>
                </Col>
              </Row>
              <Form.Item name="enabled" label="启用" valuePropName="checked" getValueProps={value => ({ checked: value !== false })}>
                <Switch />
              </Form.Item>
            </section>
            <section className="ai-registry-dialog-section" aria-labelledby="ai-tool-schema">
              <h3 id="ai-tool-schema">输入与输出</h3>
              <Form.Item name="input_schema_json" label={<span>输入结构 <code>inputSchema</code></span>}>
                <Input.TextArea readOnly={hasPlatformInputSchema} rows={6} />
              </Form.Item>
              <Form.Item name="output_schema_json" label={<span>输出结构 <code>outputSchema</code></span>}>
                <Input.TextArea rows={6} />
              </Form.Item>
            </section>
            {selectedTool && registryRecordInfo(selectedTool)}
          </RegistryForm>
        ))}
      </Modal>
    </div>
  );
}

type ClosedLoopNode = {
  id: string;
  name: string;
  type: string;
  domain: string;
  status: 'published' | 'draft' | 'review';
  riskLevel: 'low' | 'medium' | 'high' | 'critical';
  module: string;
  roles: string[];
  fields: string[];
  actions: string[];
  description: string;
};

type ClosedLoopEdge = {
  id: string;
  source: string;
  target: string;
  type: string;
  label: string;
  condition: string;
  status: 'published' | 'draft' | 'review';
  riskLevel: 'low' | 'medium' | 'high' | 'critical';
  evidence: string;
  frontendVisible: boolean;
};

const CLOSED_LOOP_TEXT = {
  all: '\u5168\u90e8',
  dataRelationView: '\u6570\u636e\u5173\u7cfb\u89c6\u56fe',
  hierarchyView: '\u5c42\u7ea7\u89c6\u56fe',
  permissionView: '\u6743\u9650\u89c6\u56fe',
  actionFlowView: '\u52a8\u4f5c\u6d41\u89c6\u56fe',
  loadFailed: '\u95ed\u73af\u914d\u7f6e\u6570\u636e\u52a0\u8f7d\u5931\u8d25',
  centerTitle: '\u95ed\u73af\u914d\u7f6e\u4e2d\u5fc3',
  centerDescription: '\u524d\u7aef\u4ec5\u6e32\u67d3\u540e\u7aef\u4ece\u6570\u636e\u5e93\u6574\u7406\u51fa\u7684\u5bf9\u8c61\u3001\u5173\u7cfb\u548c\u6cbb\u7406\u7b56\u7565\u3002',
  refresh: '\u5237\u65b0',
  fitCanvas: '\u9002\u914d\u753b\u5e03',
  businessObjects: '\u4e1a\u52a1\u5bf9\u8c61',
  frontendRelations: '\u524d\u7aef\u5173\u7cfb',
  actionEntries: '\u52a8\u4f5c\u5165\u53e3',
  roleCoverage: '\u89d2\u8272\u8986\u76d6',
  highRiskItems: '\u9ad8\u98ce\u9669\u9879',
  policies: '\u6cbb\u7406\u7b56\u7565',
  dbObjects: '\u6570\u636e\u5e93\u5bf9\u8c61',
  noObjects: '\u6570\u636e\u5e93\u6682\u65e0\u95ed\u73af\u5bf9\u8c61',
  readingDb: '\u6b63\u5728\u8bfb\u53d6\u6570\u636e\u5e93...',
  noFilteredData: '\u5f53\u524d\u7b5b\u9009\u6761\u4ef6\u4e0b\u6682\u65e0\u6570\u636e',
  relationDetail: '\u5173\u7cfb\u8be6\u60c5',
  objectDetail: '\u5bf9\u8c61\u8be6\u60c5',
  chooseOne: '\u8bf7\u9009\u62e9\u4e00\u4e2a\u5bf9\u8c61\u6216\u5173\u7cfb',
  governanceView: '\u6cbb\u7406\u89c6\u56fe',
  relations: '\u5173\u7cfb',
  frontendVisible: '\u524d\u7aef\u53ef\u89c1',
  domain: '\u4e1a\u52a1\u57df',
  module: '\u627f\u8f7d\u6a21\u5757',
  visibleRoles: '\u53ef\u89c1\u89d2\u8272',
  keyFields: '\u5173\u952e\u5b57\u6bb5',
  noFields: '\u65e0\u5b57\u6bb5',
  actions: '\u5173\u8054\u52a8\u4f5c',
  noActions: '\u65e0\u52a8\u4f5c',
  sourceObject: '\u6e90\u5bf9\u8c61',
  targetObject: '\u76ee\u6807\u5bf9\u8c61',
  condition: '\u89e6\u53d1\u6761\u4ef6',
  evidence: '\u8bc1\u636e',
  yes: '\u662f',
  backendOnly: '\u4ec5\u540e\u7aef\u6cbb\u7406',
  noRelations: '\u6570\u636e\u5e93\u6682\u65e0\u5173\u7cfb\u6570\u636e',
  relation: '\u5173\u7cfb',
  type: '\u7c7b\u578b',
  risk: '\u98ce\u9669',
  publish: '\u53d1\u5e03',
  frontendGraph: '\u524d\u7aef\u56fe\u8c31',
  visible: '\u53ef\u89c1',
  backstage: '\u540e\u53f0',
  noPolicies: '\u6570\u636e\u5e93\u6682\u65e0\u6cbb\u7406\u7b56\u7565',
  policy: '\u7b56\u7565',
  scope: '\u8303\u56f4',
  guard: '\u7ea6\u675f',
  coverage: '\u8986\u76d6\u7387',
};

const ALL_OPTION = CLOSED_LOOP_TEXT.all;
const riskOptions = [ALL_OPTION, 'low', 'medium', 'high', 'critical'];
const statusOptions = [ALL_OPTION, 'published', 'review', 'draft'];

const closedLoopTypeColors: Record<string, string> = {
  Form: '#1677ff',
  Application: '#2f5f73',
  RolePolicy: '#7353ba',
  KnowledgeObject: '#2f7d5b',
  default: '#8c8c8c',
};

const riskColor: Record<string, string> = {
  low: 'green',
  medium: 'gold',
  high: 'volcano',
  critical: 'red',
};

type ClosedLoopPolicy = { key: string; policy: string; scope: string; guard: string; coverage: number };

type ClosedLoopSelection = { kind: 'node'; data: ClosedLoopNode } | { kind: 'edge'; data: ClosedLoopEdge } | null;

function uniqueOptions(values: Array<string | undefined>) {
  return [ALL_OPTION, ...Array.from(new Set(values.filter((value): value is string => Boolean(value))))];
}

function ClosedLoopConfigCenter() {
  const [nodes, setNodes] = useState<ClosedLoopNode[]>([]);
  const [edges, setEdges] = useState<ClosedLoopEdge[]>([]);
  const [policies, setPolicies] = useState<ClosedLoopPolicy[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedDomain, setSelectedDomain] = useState(ALL_OPTION);
  const [selectedRole, setSelectedRole] = useState(ALL_OPTION);
  const [selectedRisk, setSelectedRisk] = useState(ALL_OPTION);
  const [selectedStatus, setSelectedStatus] = useState(ALL_OPTION);
  const [layoutMode, setLayoutMode] = useState(CLOSED_LOOP_TEXT.dataRelationView);
  const [selected, setSelected] = useState<ClosedLoopSelection>(null);
  const cyContainerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<cytoscape.Core | null>(null);

  const loadClosedLoopConfig = async () => {
    setLoading(true);
    try {
      const response = await getClosedLoopConfig();
      const payload = response.data?.data ?? {};
      const nextNodes = Array.isArray(payload.nodes) ? payload.nodes as ClosedLoopNode[] : [];
      const nextEdges = Array.isArray(payload.edges) ? payload.edges as ClosedLoopEdge[] : [];
      const nextPolicies = Array.isArray(payload.policies) ? payload.policies as ClosedLoopPolicy[] : [];
      setNodes(nextNodes);
      setEdges(nextEdges);
      setPolicies(nextPolicies);
      setSelected((prev) => {
        if (prev?.kind === 'node' && nextNodes.some((node) => node.id === prev.data.id)) return prev;
        if (prev?.kind === 'edge' && nextEdges.some((edge) => edge.id === prev.data.id)) return prev;
        return nextNodes[0] ? { kind: 'node', data: nextNodes[0] } : null;
      });
    } catch (error: any) {
      setNodes([]);
      setEdges([]);
      setPolicies([]);
      setSelected(null);
      message.warning(error?.response?.data?.detail ?? CLOSED_LOOP_TEXT.loadFailed);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadClosedLoopConfig();
  }, []);

  const domainOptions = useMemo(() => uniqueOptions(nodes.map((node) => node.domain)), [nodes]);
  const roleOptions = useMemo(() => uniqueOptions(nodes.flatMap((node) => node.roles || [])), [nodes]);
  const filteredNodes = useMemo(() => nodes.filter((node) => {
    const domainMatched = selectedDomain === ALL_OPTION || node.domain === selectedDomain;
    const roleMatched = selectedRole === ALL_OPTION || (node.roles || []).includes(selectedRole);
    const riskMatched = selectedRisk === ALL_OPTION || node.riskLevel === selectedRisk;
    const statusMatched = selectedStatus === ALL_OPTION || node.status === selectedStatus;
    return domainMatched && roleMatched && riskMatched && statusMatched;
  }), [nodes, selectedDomain, selectedRisk, selectedRole, selectedStatus]);

  const filteredNodeIds = useMemo(() => new Set(filteredNodes.map((node) => node.id)), [filteredNodes]);
  const filteredEdges = useMemo(() => edges.filter((edge) => filteredNodeIds.has(edge.source) && filteredNodeIds.has(edge.target)), [edges, filteredNodeIds]);

  useEffect(() => {
    if (!cyContainerRef.current) return;

    const elements: cytoscape.ElementDefinition[] = [
      ...filteredNodes.map((node) => ({
        group: 'nodes' as const,
        data: {
          id: node.id,
          label: node.name,
          shortLabel: node.type,
          color: closedLoopTypeColors[node.type] || closedLoopTypeColors.default,
          riskLevel: node.riskLevel,
        },
      })),
      ...filteredEdges.map((edge) => ({
        group: 'edges' as const,
        data: {
          id: edge.id,
          source: edge.source,
          target: edge.target,
          label: edge.label,
          edgeType: edge.type,
          riskLevel: edge.riskLevel,
        },
      })),
    ];

    if (cyRef.current) {
      cyRef.current.destroy();
      cyRef.current = null;
    }

    if (!elements.length) return;

    const cy = cytoscape({
      container: cyContainerRef.current,
      elements,
      style: [
        { selector: 'node', style: { 'background-color': 'data(color)', label: 'data(label)', color: '#172026', 'font-size': 11, 'font-weight': 700, 'text-valign': 'bottom', 'text-halign': 'center', 'text-margin-y': 8, 'text-wrap': 'wrap', 'text-max-width': '112px', width: 58, height: 58, 'border-width': 4, 'border-color': '#fff', 'overlay-opacity': 0 } },
        { selector: 'node:selected', style: { 'border-color': '#172026', 'border-width': 5 } },
        { selector: 'edge', style: { width: 2, 'line-color': '#b9c5ce', 'target-arrow-color': '#b9c5ce', 'target-arrow-shape': 'triangle', 'curve-style': 'bezier', label: 'data(label)', 'font-size': 10, color: '#52616b', 'text-background-color': '#fff', 'text-background-opacity': 0.9, 'text-background-padding': '3px', 'text-rotation': 'autorotate' } },
        { selector: 'edge:selected', style: { width: 4, 'line-color': '#2f5f73', 'target-arrow-color': '#2f5f73' } },
      ] as any,
      layout: getClosedLoopLayout(layoutMode),
      minZoom: 0.35,
      maxZoom: 2.2,
      wheelSensitivity: 0.25,
    });

    cy.on('tap', 'node', (event) => {
      const node = nodes.find((item) => item.id === event.target.id());
      if (node) setSelected({ kind: 'node', data: node });
    });

    cy.on('tap', 'edge', (event) => {
      const edge = edges.find((item) => item.id === event.target.id());
      if (edge) setSelected({ kind: 'edge', data: edge });
    });

    cyRef.current = cy;
    return () => {
      cy.destroy();
      cyRef.current = null;
    };
  }, [edges, filteredEdges, filteredNodes, layoutMode, nodes]);

  const metrics = [
    { label: CLOSED_LOOP_TEXT.businessObjects, value: nodes.filter((node) => !['RolePolicy'].includes(node.type)).length },
    { label: CLOSED_LOOP_TEXT.frontendRelations, value: edges.filter((edge) => edge.frontendVisible).length },
    { label: CLOSED_LOOP_TEXT.actionEntries, value: nodes.reduce((sum, node) => sum + (node.actions || []).length, 0) },
    { label: CLOSED_LOOP_TEXT.roleCoverage, value: new Set(nodes.flatMap((node) => node.roles || [])).size },
    { label: CLOSED_LOOP_TEXT.highRiskItems, value: edges.filter((edge) => ['high', 'critical'].includes(edge.riskLevel)).length },
    { label: CLOSED_LOOP_TEXT.policies, value: policies.length },
  ];

  return (
    <div className="closed-loop-config-center">
      <section className="closed-loop-hero">
        <div>
          <Typography.Text className="closed-loop-kicker">Database-backed operations ontology</Typography.Text>
          <Typography.Title level={4}>{CLOSED_LOOP_TEXT.centerTitle}</Typography.Title>
          <Typography.Text type="secondary">{CLOSED_LOOP_TEXT.centerDescription}</Typography.Text>
        </div>
        <Space wrap>
          <Button onClick={loadClosedLoopConfig} loading={loading}>{CLOSED_LOOP_TEXT.refresh}</Button>
          <Button icon={<NodeIndexOutlined />} onClick={() => cyRef.current?.fit(undefined, 32)}>{CLOSED_LOOP_TEXT.fitCanvas}</Button>
        </Space>
      </section>

      <Row gutter={[12, 12]} className="closed-loop-metrics">
        {metrics.map((metric) => (
          <Col xs={12} md={8} xl={4} key={metric.label}>
            <Card size="small" loading={loading}>
              <Typography.Text type="secondary">{metric.label}</Typography.Text>
              <Typography.Title level={3}>{metric.value}</Typography.Title>
            </Card>
          </Col>
        ))}
      </Row>

      <div className="closed-loop-workbench">
        <aside className="closed-loop-left">
          <Typography.Text strong>{CLOSED_LOOP_TEXT.dbObjects}</Typography.Text>
          {nodes.length ? nodes.map((node) => (
            <button className="closed-loop-domain-item" key={node.id} type="button" onClick={() => setSelected({ kind: 'node', data: node })}>
              <span>{node.name}</span>
              <small>{node.type} / {node.module}</small>
            </button>
          )) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={CLOSED_LOOP_TEXT.noObjects} />}
        </aside>

        <main className="closed-loop-canvas-panel">
          <div className="closed-loop-toolbar">
            <Space wrap>
              <Select value={selectedDomain} options={domainOptions.map((value) => ({ value, label: value }))} onChange={setSelectedDomain} style={{ width: 130 }} />
              <Select value={selectedRole} options={roleOptions.map((value) => ({ value, label: value }))} onChange={setSelectedRole} style={{ width: 150 }} />
              <Select value={selectedRisk} options={riskOptions.map((value) => ({ value, label: value }))} onChange={setSelectedRisk} style={{ width: 130 }} />
              <Select value={selectedStatus} options={statusOptions.map((value) => ({ value, label: value }))} onChange={setSelectedStatus} style={{ width: 140 }} />
            </Space>
            <Segmented value={layoutMode} onChange={(value) => setLayoutMode(String(value))} options={[CLOSED_LOOP_TEXT.dataRelationView, CLOSED_LOOP_TEXT.hierarchyView, CLOSED_LOOP_TEXT.permissionView, CLOSED_LOOP_TEXT.actionFlowView]} />
          </div>
          <div className="closed-loop-canvas" ref={cyContainerRef}>
            {!filteredNodes.length && <Empty description={loading ? CLOSED_LOOP_TEXT.readingDb : CLOSED_LOOP_TEXT.noFilteredData} />}
          </div>
        </main>

        <aside className="closed-loop-right">
          <Typography.Text strong>{selected?.kind === 'edge' ? CLOSED_LOOP_TEXT.relationDetail : CLOSED_LOOP_TEXT.objectDetail}</Typography.Text>
          <Divider />
          {selected?.kind === 'node'
            ? <ClosedLoopNodeDetail node={selected.data} />
            : selected?.kind === 'edge'
              ? <ClosedLoopEdgeDetail edge={selected.data} nodes={nodes} />
              : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={CLOSED_LOOP_TEXT.chooseOne} />}
        </aside>
      </div>

      <Card className="closed-loop-governance" title={CLOSED_LOOP_TEXT.governanceView} loading={loading}>
        <Tabs
          items={[
            { key: 'relations', label: CLOSED_LOOP_TEXT.relations, children: <ClosedLoopEdgeTable data={edges} /> },
            { key: 'frontend', label: CLOSED_LOOP_TEXT.frontendVisible, children: <ClosedLoopEdgeTable data={edges.filter((edge) => edge.frontendVisible)} /> },
            { key: 'policy', label: CLOSED_LOOP_TEXT.policies, children: <ClosedLoopPolicyTable policies={policies} /> },
          ]}
        />
      </Card>
    </div>
  );
}

function getClosedLoopLayout(layoutMode: string): cytoscape.LayoutOptions {
  if (layoutMode === CLOSED_LOOP_TEXT.dataRelationView) return { name: 'dagre', rankDir: 'LR', spacingFactor: 1.15, fit: true, padding: 36 } as cytoscape.LayoutOptions;
  if (layoutMode === CLOSED_LOOP_TEXT.permissionView) return { name: 'concentric', fit: true, padding: 42, minNodeSpacing: 42 } as cytoscape.LayoutOptions;
  if (layoutMode === CLOSED_LOOP_TEXT.actionFlowView) return { name: 'breadthfirst', directed: true, fit: true, padding: 42, spacingFactor: 1.1 } as cytoscape.LayoutOptions;
  return { name: 'dagre', rankDir: 'TB', spacingFactor: 1.08, fit: true, padding: 36 } as cytoscape.LayoutOptions;
}

function ClosedLoopNodeDetail({ node }: { node: ClosedLoopNode }) {
  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Space wrap>
        <Tag color="blue">{node.type}</Tag>
        <Tag color={riskColor[node.riskLevel] || 'default'}>{node.riskLevel}</Tag>
        <Tag color={node.status === 'published' ? 'green' : 'gold'}>{node.status}</Tag>
      </Space>
      <Typography.Title level={5}>{node.name}</Typography.Title>
      <Typography.Paragraph type="secondary">{node.description}</Typography.Paragraph>
      <Descriptions size="small" column={1} bordered>
        <Descriptions.Item label={CLOSED_LOOP_TEXT.domain}>{node.domain}</Descriptions.Item>
        <Descriptions.Item label={CLOSED_LOOP_TEXT.module}>{node.module}</Descriptions.Item>
        <Descriptions.Item label={CLOSED_LOOP_TEXT.visibleRoles}>{node.roles.join(' / ') || '-'}</Descriptions.Item>
      </Descriptions>
      <div>
        <Typography.Text type="secondary">{CLOSED_LOOP_TEXT.keyFields}</Typography.Text>
        <div className="closed-loop-tag-cloud">{node.fields.length ? node.fields.map((field) => <Tag key={field}>{field}</Tag>) : <Tag>{CLOSED_LOOP_TEXT.noFields}</Tag>}</div>
      </div>
      <div>
        <Typography.Text type="secondary">{CLOSED_LOOP_TEXT.actions}</Typography.Text>
        <div className="closed-loop-tag-cloud">{node.actions.length ? node.actions.map((action) => <Tag color="processing" key={action}>{action}</Tag>) : <Tag>{CLOSED_LOOP_TEXT.noActions}</Tag>}</div>
      </div>
    </Space>
  );
}

function ClosedLoopEdgeDetail({ edge, nodes }: { edge: ClosedLoopEdge; nodes: ClosedLoopNode[] }) {
  const source = nodes.find((node) => node.id === edge.source);
  const target = nodes.find((node) => node.id === edge.target);

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Space wrap>
        <Tag color="purple">{edge.type}</Tag>
        <Tag color={riskColor[edge.riskLevel] || 'default'}>{edge.riskLevel}</Tag>
        <Tag color={edge.status === 'published' ? 'green' : 'gold'}>{edge.status}</Tag>
      </Space>
      <Typography.Title level={5}>{edge.label}</Typography.Title>
      <Descriptions size="small" column={1} bordered>
        <Descriptions.Item label={CLOSED_LOOP_TEXT.sourceObject}>{source?.name ?? edge.source}</Descriptions.Item>
        <Descriptions.Item label={CLOSED_LOOP_TEXT.targetObject}>{target?.name ?? edge.target}</Descriptions.Item>
        <Descriptions.Item label={CLOSED_LOOP_TEXT.condition}>{edge.condition}</Descriptions.Item>
        <Descriptions.Item label={CLOSED_LOOP_TEXT.evidence}>{edge.evidence}</Descriptions.Item>
        <Descriptions.Item label={CLOSED_LOOP_TEXT.frontendVisible}>{edge.frontendVisible ? CLOSED_LOOP_TEXT.yes : CLOSED_LOOP_TEXT.backendOnly}</Descriptions.Item>
      </Descriptions>
    </Space>
  );
}

function ClosedLoopEdgeTable({ data }: { data: ClosedLoopEdge[] }) {
  return (
    <Table
      size="small"
      rowKey="id"
      dataSource={data}
      pagination={false}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={CLOSED_LOOP_TEXT.noRelations} /> }}
      columns={[
        { title: CLOSED_LOOP_TEXT.relation, dataIndex: 'label', width: 130 },
        { title: CLOSED_LOOP_TEXT.type, dataIndex: 'type', width: 130, render: (value) => <Tag color="purple">{value}</Tag> },
        { title: CLOSED_LOOP_TEXT.condition, dataIndex: 'condition', ellipsis: true },
        { title: CLOSED_LOOP_TEXT.risk, dataIndex: 'riskLevel', width: 100, render: (value) => <Tag color={riskColor[value] || 'default'}>{value}</Tag> },
        { title: CLOSED_LOOP_TEXT.publish, dataIndex: 'status', width: 100, render: (value) => <Tag color={value === 'published' ? 'green' : 'gold'}>{value}</Tag> },
        { title: CLOSED_LOOP_TEXT.frontendGraph, dataIndex: 'frontendVisible', width: 110, render: (value) => <Tag color={value ? 'success' : 'default'}>{value ? CLOSED_LOOP_TEXT.visible : CLOSED_LOOP_TEXT.backstage}</Tag> },
      ]}
    />
  );
}

function ClosedLoopPolicyTable({ policies }: { policies: ClosedLoopPolicy[] }) {
  return (
    <Table
      size="small"
      rowKey="key"
      dataSource={policies}
      pagination={false}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={CLOSED_LOOP_TEXT.noPolicies} /> }}
      columns={[
        { title: CLOSED_LOOP_TEXT.policy, dataIndex: 'policy', width: 170 },
        { title: CLOSED_LOOP_TEXT.scope, dataIndex: 'scope', ellipsis: true },
        { title: CLOSED_LOOP_TEXT.guard, dataIndex: 'guard', ellipsis: true },
        { title: CLOSED_LOOP_TEXT.coverage, dataIndex: 'coverage', width: 150, render: (value) => <Progress size="small" percent={value} /> },
      ]}
    />
  );
}

const aiQueryAuditActionLabels: Record<string, string> = {
  ai_query_succeeded: 'AI 查询成功',
  ai_query_denied: 'AI 查询被拦截',
};

const aiQueryAuditStageLabels: Record<string, string> = {
  ai_policy: 'AI 角色策略',
  form_data: '表单数据权限',
  tool_policy: '工具权限',
  tool_result: '工具查询结果',
};

const auditCategoryLabels: Record<string, string> = {
  auth: '登录与账号安全',
  access: '权限管理',
  configuration: '配置变更',
  business: '业务操作',
  data: '数据流转',
  ai: 'AI 操作',
  other: '其他事件',
  high: '高风险动作',
};

const auditSourceLabels: Record<string, string> = {
  human: '人工',
  ai: 'AI',
  system: '系统',
  import: '批量导入',
  sync: '数据同步',
};

const emptyAuditFilters = { category: 'all', resource_type: 'all', action: 'all', operation_source: 'all', keyword: '' };

export function AuditPanel() {
  const [logs, setLogs] = useState<AuditLogRecord[]>([]);
  const [usersById, setUsersById] = useState<Record<number, string>>({});
  const directory = useRef<Promise<Record<number, string>>>();
  const [summary, setSummary] = useState<{ category_counts?: Record<string, number>; risk_counts?: Record<string, number> }>({});
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState<false | [number, number, typeof emptyAuditFilters]>(false);
  const [page, setPage] = useListMemory('audit-page', 1);
  const [pageSize, setPageSize] = useListMemory('audit-size', 100);
  const [total, setTotal] = useState(0);
  const [appliedFilters, setAppliedFilters] = useListMemory('audit-filters', emptyAuditFilters);
  const [filters, setFilters] = useState(appliedFilters);
  const [selectedId, setSelectedId] = useListMemory<AuditLogRecord['id'] | null>('audit-selection', null);
  const auditTable = useRef<HTMLDivElement>(null);
  const lastQuery = useRef(JSON.stringify([appliedFilters, page, pageSize]));
  useLayoutEffect(() => {
    const key = JSON.stringify([appliedFilters, page, pageSize]);
    if (key === lastQuery.current) return;
    lastQuery.current = key;
    const scroller = auditTable.current?.querySelector('.ant-table-body');
    if (scroller) scroller.scrollTop = 0;
    setSelectedId(null);
  }, [appliedFilters, page, pageSize, setSelectedId]);
  const [detail, setDetail] = useState<{ record: AuditLogRecord; open: boolean } | null>(null);
  const requestId = useRef(0);
  const auditContinuation = useRef<{ filters: string; page: number; cursor: string }>();

  // The directory is independent of log filters and pages. Retry a failed lookup on the next query.
  const loadDirectory = () => {
    directory.current ??= adminListUsers().then(({ data }) => {
      const rows = Array.isArray(data) ? data : data?.data ?? [];
      return Object.fromEntries(rows.map((item: any) => [
        item.id, item.display_name || item.username || `用户 ${item.id}`,
      ]));
    }).catch(() => {
      directory.current = undefined;
      return {};
    });
    return directory.current;
  };

  const fetchAuditLogs = async (
    nextPage = page,
    nextPageSize = pageSize,
    nextFilters = appliedFilters,
  ) => {
    const currentRequest = ++requestId.current;
    setLoading(true);
    setLoadFailed(false);
    try {
      const params: Record<string, unknown> = {
        page: nextPage,
        page_size: nextPageSize,
        group_batches: true,
      };
      if (nextFilters.category === 'high') params.risk = 'high';
      else if (nextFilters.category !== 'all') params.category = nextFilters.category;
      if (nextFilters.resource_type !== 'all') params.resource_type = nextFilters.resource_type;
      if (nextFilters.action !== 'all') params.action = nextFilters.action;
      if (nextFilters.operation_source !== 'all') params.operation_source = nextFilters.operation_source;
      if (nextFilters.keyword.trim()) params.keyword = nextFilters.keyword.trim();

      // Only reuse the current position on a sequential read of the same result set.
      const filterKey = JSON.stringify([nextFilters, nextPageSize]);
      const previous = auditContinuation.current;
      const sequential = previous?.filters === filterKey && nextPage === previous.page + 1;
      const [auditResp, users] = await Promise.all([
        sequential
          ? listAuditLogs({ ...params, cursor: previous.cursor, include_summary: false })
          : listAuditLogs(params),
        loadDirectory(),
      ]);
      if (currentRequest !== requestId.current) return;
      const payload = auditResp.data ?? {};
      setAppliedFilters(nextFilters);
      setLogs(payload.data ?? []);
      auditContinuation.current = payload.next_cursor
        ? { filters: filterKey, page: payload.page ?? nextPage, cursor: payload.next_cursor }
        : undefined;
      if (!sequential || payload.total != null) setTotal(payload.total ?? 0);
      if (!sequential || payload.summary != null) setSummary(payload.summary ?? {});
      setPage(payload.page ?? nextPage);
      setPageSize(payload.page_size ?? nextPageSize);

      setUsersById(users);
    } catch {
      // Retry the request that failed, even if the user typed something else since.
      if (currentRequest === requestId.current) setLoadFailed([nextPage, nextPageSize, nextFilters]);
    } finally {
      if (currentRequest === requestId.current) setLoading(false);
    }
  };

  useRequestEffect(() => {
    void fetchAuditLogs(page, pageSize);
    return () => { requestId.current += 1; };
  }, []);

  const loginCount = summary.category_counts?.auth ?? 0;
  const highRiskCount = summary.risk_counts?.high ?? 0;
  const configCount = summary.category_counts?.configuration ?? 0;

  const applyFilters = (nextFilters = filters) => {
    fetchAuditLogs(1, pageSize, nextFilters);
  };

  const resetFilters = () => {
    setFilters(emptyAuditFilters);
    applyFilters(emptyAuditFilters);
  };

  const updateAuditFilter = (key: keyof typeof filters, value: string) => {
    const nextFilters = { ...filters, [key]: value };
    setFilters(nextFilters);
    applyFilters(nextFilters);
  };

  const eventRows = logs.map((record) => ({ ...record, ...describeAuditEvent(record, usersById) }));

  return (
    <div className="account-admin-section audit-page">
      <div className="audit-summary-grid">
        <Card className="account-panel-card audit-summary-card">
          <Text type="secondary">审计事件</Text>
          <Title level={3}>{total}</Title>
        </Card>
        <Card className="account-panel-card audit-summary-card">
          <Text type="secondary">登录与账号安全</Text>
          <Title level={3}>{loginCount}</Title>
        </Card>
        <Card className="account-panel-card audit-summary-card">
          <Text type="secondary">配置变更</Text>
          <Title level={3}>{configCount}</Title>
        </Card>
        <Card className="account-panel-card audit-summary-card">
          <Text type="secondary">高风险动作</Text>
          <Title level={3}>{highRiskCount}</Title>
        </Card>
      </div>

      <Card className="account-panel-card audit-console-card">
        <div className="audit-toolbar">
          <Input
            allowClear
            className="audit-search"
            aria-label="搜索审计事件"
            prefix={<SearchOutlined />}
            placeholder="搜索事件、对象或 AI 运行编号"
            value={filters.keyword}
            onChange={(event) => setFilters((prev) => ({ ...prev, keyword: event.target.value }))}
            onPressEnter={() => applyFilters()}
          />
          <Select
            aria-label="事件分类"
            className="audit-category-filter"
            value={filters.category}
            onChange={(value) => updateAuditFilter('category', value)}
            options={[
              { label: '全部事件', value: 'all' },
              ...Object.entries(auditCategoryLabels).map(([value, label]) => ({ label, value })),
            ]}
          />
          <Select
            aria-label="资源"
            value={filters.resource_type}
            onChange={(value) => updateAuditFilter('resource_type', value)}
            options={[
              { label: '全部资源', value: 'all' },
              { label: '登录认证', value: 'auth' },
              { label: '应用', value: 'application' },
              { label: '应用绑定', value: 'application_binding' },
              { label: '菜单', value: 'platform_menu_node' },
              { label: '应用表单', value: 'platform_form' },
              { label: '表单', value: 'form' },
              { label: '表单记录', value: 'physical_record' },
              { label: '动态记录', value: 'dynamic_record' },
              { label: '角色', value: 'role' },
              { label: '角色权限', value: 'role_permission' },
              { label: '本体对象', value: 'ontology_object' },
              { label: '本体关系', value: 'ontology_relation' },
              { label: '图谱同步', value: 'graph' },
              { label: 'AI 助手', value: 'ai_assistant' },
              { label: 'AI 设置', value: 'ai_settings' },
              { label: '流程实例', value: 'workflow_instance' },
              { label: '报表', value: 'report' },
              { label: '知识资产', value: 'knowledge_asset' },
              { label: '知识查询', value: 'knowledge' },
              { label: '组件页面', value: 'component_page' },
              { label: '流程定义', value: 'workflow_def' },
              { label: '流程绑定', value: 'workflow_binding' },
              { label: '维修工单', value: 'maintenance_order' },
              { label: '物料批次', value: 'material_batch' },
              { label: '供应商', value: 'supplier' },
              { label: '用户', value: 'user' },
              { label: '组织', value: 'org_unit' },
              { label: '通知', value: 'notification' },
              { label: '审计归档', value: 'audit' },
            ]}
          />
          <Select
            aria-label="操作来源"
            value={filters.operation_source}
            onChange={(value) => updateAuditFilter('operation_source', value)}
            options={[
              { label: '全部来源', value: 'all' },
              ...Object.entries(auditSourceLabels).map(([value, label]) => ({ label, value })),
              { label: '未记录来源', value: 'unrecorded' },
            ]}
          />
          <Select
            aria-label="动作"
            value={filters.action}
            onChange={(value) => updateAuditFilter('action', value)}
            options={[
              { label: '全部动作', value: 'all' },
              ...Object.entries(auditActionLabels).map(([value, label]) => ({ label, value })),
            ]}
          />
          <Space className="audit-toolbar-actions">
            <Button onClick={resetFilters}>重置</Button>
            <Button type="primary" onClick={() => applyFilters()}>查询</Button>
          </Space>
        </div>
        {loadFailed && <Alert type="error" showIcon message="审计日志加载失败"
          action={<Button size="small" onClick={() => fetchAuditLogs(...loadFailed)}>重试</Button>} />}

        <div className="audit-events" ref={auditTable}>
          <Table
            className="audit-event-table"
            rowClassName={event => event.id === selectedId ? 'ant-table-row-selected' : ''}
            size="small"
            rowKey="id"
            tableLayout="fixed"
            scroll={{ x: 1000, y: '100%' }}
            loading={loading && (eventRows.length ? { delay: 150 } : true)}
            dataSource={eventRows}
            locale={{ emptyText: loading ? '正在读取审计日志…' : loadFailed ? '暂时无法显示审计日志' : '没有符合条件的审计事件' }}
            pagination={{
              current: page,
              pageSize,
              total,
              showSizeChanger: true,
              showLessItems: true,
              showTotal: (count) => `共 ${count} 条`,
              onChange: (nextPage, nextPageSize) => fetchAuditLogs(nextPage, nextPageSize),
            }}
            columns={[
              {
                title: '序号',
                key: 'sequence',
                width: 56,
                align: 'center',
                className: 'audit-event-sequence',
                render: (_, _event, index) => (page - 1) * pageSize + index + 1,
              },
              {
                title: '事件',
                key: 'event',
                width: 180,
                render: (_, event) => (
                  <div className="audit-event-heading">
                    <Text strong className="audit-event-title" title={event.title}>{event.title}</Text>
                    {event.risk === 'high' && <Tag color="error" className="audit-event-risk">高风险</Tag>}
                  </div>
                ),
              },
              { title: '操作者', dataIndex: 'actor', width: 144, ellipsis: true },
              {
                title: '内容',
                dataIndex: 'context',
                className: 'audit-event-content',
                ellipsis: true,
                render: (value: string) => value || '—',
              },
              { title: '来源', dataIndex: 'operation_source', width: 88, render: auditSourceLabel },
              {
                title: '操作 IP',
                dataIndex: 'ip_address',
                width: 156,
                className: 'audit-event-ip',
                ellipsis: true,
                render: (value?: string | null) => value || '—',
              },
              {
                title: '发生时间',
                dataIndex: 'timestamp',
                width: 176,
                render: (value) => <AuditTimestamp value={value} />,
              },
              {
                title: <span className="audit-sr-only">操作</span>,
                key: 'detail',
                width: 84,
                align: 'right',
                render: (_, event) => (
                  <Button
                    type="text"
                    size="small"
                    className="audit-event-open"
                    icon={<RightOutlined />}
                    iconPosition="end"
                    aria-label={`查看${event.title}详情${event.context ? `，${event.context}` : ''}`}
                    onClick={() => {
                      setSelectedId(event.id);
                      setDetail({ record: event, open: true });
                    }}
                  >
                    详情
                  </Button>
                ),
              },
            ]}
          />
        </div>
      </Card>
      <Drawer
        rootClassName="audit-event-drawer"
        title="事件详情"
        width="min(560px, 100vw)"
        open={detail?.open ?? false}
        onClose={() => setDetail((current) => current && { ...current, open: false })}
        destroyOnHidden
      >
        {detail && <AuditEventDetails key={detail.record.id} record={detail.record} usersById={usersById} />}
      </Drawer>
    </div>
  );
}

function AuditTimestamp({ value }: { value?: string | null }) {
  const date = parseServerDate(value);
  if (!date) return <Text type="secondary">时间未知</Text>;
  return (
    <time className="audit-timestamp" dateTime={date.toISOString()}>
      <span>{date.toLocaleDateString('zh-CN')}</span>
      <span>{date.toLocaleTimeString('zh-CN', { hour12: false })}</span>
    </time>
  );
}

function AuditEventDetails({ record, usersById }: { record: AuditLogRecord; usersById: Record<number, string> }) {
  const { title, actor, context } = describeAuditEvent(record, usersById);
  return (
    <div className="audit-event-details">
      <div className="audit-event-overview">
        <div className="audit-event-heading">
          <Title level={4}>{title}</Title>
          {record.risk === 'high' && <Tag color="error" className="audit-event-risk">高风险</Tag>}
        </div>
        {context && <Text type="secondary">{context}</Text>}
      </div>
      <Descriptions
        size="small"
        column={1}
        colon={false}
        items={[
          { key: 'actor', label: '操作者', children: actor },
          { key: 'source', label: '操作来源', children: auditSourceLabel(record.operation_source) },
          ...(record.ai_run_id ? [{ key: 'run', label: 'AI 运行编号', children: record.ai_run_id }] : []),
          { key: 'ip', label: '操作 IP', children: <span className="audit-event-ip">{record.ip_address || '未记录'}</span> },
          { key: 'time', label: '发生时间', children: <AuditTimestamp value={record.timestamp} /> },
          { key: 'id', label: '事件编号', children: `#${record.id}` },
        ]}
      />
      {record.has_details ? <AuditBatchDetails eventId={record.id} /> : <AuditDetail record={record} />}
    </div>
  );
}

function AuditBatchDetails({ eventId }: { eventId: number }) {
  const [records, setRecords] = useState<AuditLogRecord[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const pageSize = 20;

  useRequestEffect(() => {
    let active = true;
    setLoading(true);
    setError(false);
    listAuditDetails(eventId, page, pageSize)
      .then(({ data }) => {
        if (!active) return;
        setRecords(data.data ?? []);
        setTotal(data.total ?? 0);
      })
      .catch(() => {
        if (active) setError(true);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [eventId, page, attempt]);

  return (
    <div className="audit-batch-details" aria-label="批次明细">
      <Text strong>批次明细</Text>
      {error ? (
        <Alert type="error" showIcon message="批次明细加载失败"
          action={<Button size="small" onClick={() => setAttempt((value) => value + 1)}>重试</Button>} />
      ) : (
        <Table
          size="small"
          rowKey="id"
          loading={loading}
          dataSource={records}
          locale={{ emptyText: '没有可显示的批次明细' }}
          pagination={{ current: page, pageSize, total, showSizeChanger: false, onChange: setPage }}
          expandable={{ expandedRowRender: (record) => <AuditDetail record={record} /> }}
          columns={[
            { title: '动作', dataIndex: 'action', render: auditActionLabel },
            { title: '资源', dataIndex: 'resource_type', render: auditResourceLabel },
            { title: '记录编号', dataIndex: 'resource_id', render: (value) => value ?? '—' },
          ]}
        />
      )}
    </div>
  );
}

function AuditDetail({ record }: { record: AuditLogRecord }) {
  const context = aiQueryAuditContext(record);
  if (context) {
    const stage = typeof context.stage === 'string' ? aiQueryAuditStageLabels[context.stage] : null;
    const fields = [
      ['tool', '查询工具'],
      ['capability', '所需 AI 能力'],
      ['matched_role', '命中的角色策略'],
      ['form_code', '表单编码'],
      ['form_id', '表单 ID'],
      ['record_id', '记录 ID'],
      ['reason_code', '原因代码'],
      ['run_id', '运行 ID'],
    ] as const;
    const items = fields.flatMap(([key, label]) => {
      if (key === 'run_id' && record.ai_run_id) return [];
      const value = context[key];
      return (typeof value === 'string' && value) || typeof value === 'number'
        ? [{ key, label, children: <Text code>{value}</Text> }]
        : [];
    });
    return (
      <Space direction="vertical" size={8}>
        {typeof context.reason === 'string' && context.reason && (
          <Text><Text strong>原因</Text> {context.reason}</Text>
        )}
        {stage && <Text type="secondary">检查阶段 · {stage}</Text>}
        {items.length > 0 && <Descriptions size="small" column={{ xs: 1, md: 2 }} items={items} />}
      </Space>
    );
  }
  const after = auditPayload(record.new_values);
  const before = auditPayload(record.old_values);
  const fields = auditFieldChanges(before, after);
  if (record.resource_type === 'workflow_instance') {
    for (const [key, label] of [['status', '实例状态'], ['node_id', '当前节点']] as const) {
      if (Object.prototype.hasOwnProperty.call(before, key) && before[key] !== after[key]) {
        fields.push({ key, label, before: before[key], after: after[key], redacted: false });
      }
    }
  }
  if (fields.length > 0) {
    return (
      <table className="audit-value-table">
        <thead>
          <tr><th scope="col">变更项</th><th scope="col">变更前</th><th scope="col">变更后</th></tr>
        </thead>
        <tbody>
          {fields.map((field) => (
            <tr key={field.key}>
              <th scope="row">{field.label}</th>
              <td>{field.redacted ? '—' : auditFieldValue(field.before)}</td>
              <td>{field.redacted ? '已变更' : auditFieldValue(field.after)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  }
  if (record.old_values == null && record.new_values == null) {
    return <Text type="secondary">无附加记录</Text>;
  }
  const rawDetails = (
    <div className="audit-detail">
      {record.old_values != null && (
        <div>
          <Text strong>变更前</Text>
          <pre>{formatAuditJson(record.old_values)}</pre>
        </div>
      )}
      {record.new_values != null && (
        <div>
          <Text strong>{record.old_values != null ? '变更后' : '事件数据'}</Text>
          <pre>{formatAuditJson(record.new_values)}</pre>
        </div>
      )}
    </div>
  );
  const changes = auditDesignChanges(after.changes);
  const workflow = auditWorkflowRelease(after.workflow);
  if (!changes.length && !workflow) return rawDetails;
  return (
    <div className="audit-detail">
      {workflow && <Text strong>{workflow}</Text>}
      {changes.length > 0 && (
        <ul className="audit-design-changes">
          {changes.map((change) => <li key={change.key}>{change.text}</li>)}
        </ul>
      )}
      <details>
        <summary>查看原始事件数据</summary>
        {rawDetails}
      </details>
    </div>
  );
}

function parseAuditJson(value?: string | null): unknown {
  if (!value) return null;
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}

function formatAuditJson(value?: string | null) {
  const parsed = parseAuditJson(value);
  if (parsed == null) return '无';
  return typeof parsed === 'string' ? parsed : JSON.stringify(parsed, null, 2);
}

function auditObject(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function auditPayload(value?: string | null): Record<string, unknown> {
  return auditObject(parseAuditJson(value));
}

function auditSourceLabel(source?: string | null) {
  return source ? auditSourceLabels[source] || source : '未记录';
}

function auditFieldChanges(before: Record<string, unknown>, after: Record<string, unknown>) {
  if (!Object.prototype.hasOwnProperty.call(after, 'field_labels')
    || !Object.prototype.hasOwnProperty.call(before, 'data')) return [];
  const labels = auditObject(after.field_labels);
  const oldData = auditObject(before.data);
  const newData = auditObject(after.data);
  const redacted = new Set<string>(
    Array.isArray(after.redacted_fields) ? after.redacted_fields.filter((key) => typeof key === 'string') : [],
  );
  const keys = new Set([...Object.keys(oldData), ...Object.keys(newData), ...redacted]);
  const entries = [...keys].map((key) => ({
    key: `data:${key}`,
    label: typeof labels[key] === 'string' ? labels[key] : key,
    before: oldData[key],
    after: newData[key],
    redacted: redacted.has(key),
  }));
  if (Object.prototype.hasOwnProperty.call(before, 'status') || Object.prototype.hasOwnProperty.call(after, 'status')) {
    entries.push({ key: 'status', label: '记录状态', before: before.status, after: after.status, redacted: false });
  }
  return entries;
}

function auditFieldValue(value: unknown) {
  if (value === undefined) return '未设置';
  if (value === null) return '空值';
  if (typeof value === 'string') return value || '空字符串';
  return JSON.stringify(value);
}

const auditDesignKinds: Record<string, string> = { component: '组件', field: '字段' };
const auditDesignActions: Record<string, string> = { add: '新增', update: '修改', remove: '移除' };
const auditWorkflowSections: Record<string, string> = {
  nodes: '节点', steps: '节点', edges: '连线', triggerBindings: '触发规则',
};
const auditWorkflowOutcomes: Record<string, string> = {
  advanced: '已进入下一节点', waiting: '等待其他审批', approved: '审批通过',
  rejected: '已驳回', rerouted: '退回前序节点', cancelled: '已取消',
};

function auditDesignChanges(value: unknown) {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item, index) => {
    const { kind, action, label } = auditObject(item);
    if (typeof kind !== 'string' || typeof action !== 'string' || typeof label !== 'string') return [];
    if (!auditDesignKinds[kind] || !auditDesignActions[action]) return [];
    return [{ key: index, text: `${auditDesignActions[action]}${auditDesignKinds[kind]}「${label}」` }];
  });
}

function auditVersionText(previous: unknown, current: unknown) {
  if (typeof current !== 'number') return '';
  return typeof previous === 'number' && previous !== current
    ? `版本 ${previous} → ${current}`
    : `版本 ${current}`;
}

function auditWorkflowRelease(value: unknown) {
  const workflow = auditObject(value);
  const version = auditVersionText(workflow.previous_version, workflow.version);
  if (!version) return '';
  return typeof workflow.name === 'string' && workflow.name
    ? `流程「${workflow.name}」 · ${version}`
    : `流程 · ${version}`;
}

function aiQueryAuditContext(record: AuditLogRecord): Record<string, unknown> | undefined {
  if (record.resource_type !== 'ai_assistant' || !Object.prototype.hasOwnProperty.call(aiQueryAuditActionLabels, record.action)) {
    return undefined;
  }
  return auditPayload(record.new_values);
}

const auditActionsWithTarget = new Set(['create', 'update', 'delete', 'publish', 'start', 'sync', 'archive']);

function describeAuditEvent(record: AuditLogRecord, usersById: Record<number, string>) {
  const data = auditPayload(record.new_values);
  const previous = auditPayload(record.old_values);
  const { action, resource_type: resource, resource_id: resourceId, user_id: userId } = record;
  const actionLabel = auditActionLabel(action);
  const resourceLabel = auditResourceLabel(resource);
  const actorName = typeof data.actor_name === 'string' && data.actor_name.trim();
  const account = typeof data.username === 'string' && data.username.trim();
  const actor = actorName || (userId != null ? usersById[userId] || (resource === 'auth' && account) || `用户 #${userId}`
    : resource === 'auth' ? account || '未知账号' : '系统');
  const family = resource.split(':', 1)[0];
  const isRecord = ['physical_record', 'dynamic_record', 'form_application', 'material', 'alert'].includes(family);
  const isForm = resource === 'form' || resource === 'platform_form';
  const formId = record.form_id === undefined ? data.form_id ?? previous.form_id ?? (isForm ? resourceId : null) : record.form_id;
  const formName = record.form_name === undefined && typeof data.form_name === 'string' ? data.form_name.trim() : record.form_name;
  const form = formName || (typeof formId === 'number' ? `表单 #${formId}` : '');
  const targetId = resourceId == null ? '' : `#${resourceId}`;
  const titleTarget = family === 'dynamic_record' ? '表单记录' : resourceLabel;
  const title = action === 'save_draft' ? `保存${titleTarget}草稿`
    : auditActionsWithTarget.has(action) ? `${actionLabel}${titleTarget}` : actionLabel;
  const parts: Array<string | false | undefined> = [];

  if (resource === 'auth') {
    parts.push(account && account !== actor && `账号 ${account}`);
    if (data.source === 'oidc' || data.source === 'database') {
      parts.push(data.source === 'oidc' ? '单点登录' : '账号密码');
    }
    if (data.reason === 'invalid_credentials') parts.push('账号或密码错误');
  } else if (isRecord) {
    parts.push(form, targetId && `记录 ${targetId}`);
    const changeLabels = auditFieldChanges(previous, data).map((field) => field.label);
    if (changeLabels.length) {
      const more = changeLabels.length > 3 ? `等 ${changeLabels.length} 项` : '';
      parts.push(`修改 ${changeLabels.slice(0, 3).join('、')}${more}`);
    }
  } else if (isForm) {
    parts.push(form);
    if (action === 'publish') parts.push(auditVersionText(data.previous_version, data.version));
    if (action === 'import' && typeof data.count === 'number') parts.push(`成功导入 ${data.count} 条`);
    if (action === 'export' || action === 'export_denied') {
      if (data.format === 'csv') parts.push('CSV');
      if (typeof data.row_count === 'number') parts.push(`${data.row_count} 条`);
      if (data.reason === 'permission_denied') parts.push('无导出权限');
    }
  } else {
    const name = [data.name, data.title, data.code, previous.name].find(
      (item): item is string => typeof item === 'string' && !!item.trim(),
    );
    const aiContext = aiQueryAuditContext(record);
    if (typeof aiContext?.reason === 'string') parts.push(aiContext.reason);
    else if (name) parts.push(name, targetId);
    else if (targetId) parts.push(`${resourceLabel} ${targetId}`);
    else if (!auditActionsWithTarget.has(action)) parts.push(resourceLabel);
  }
  if (resource === 'component_page' || resource === 'workflow_def') {
    if (action === 'publish') parts.push(auditVersionText(data.previous_version ?? previous.version, data.version));
  }
  if (resource === 'workflow_def' && Array.isArray(data.changed_configuration)) {
    const sections = data.changed_configuration
      .filter((section): section is string => typeof section === 'string' && !!auditWorkflowSections[section])
      .map((section) => auditWorkflowSections[section]);
    if (sections.length) parts.push(`修改 ${[...new Set(sections)].join('、')}`);
  }
  if (resource === 'workflow_binding' || resource === 'workflow_instance') parts.push(form);
  const changes = auditDesignChanges(data.changes);
  if (changes.length) {
    parts.push(...changes.slice(0, 2).map((change) => change.text));
    if (changes.length > 2) parts.push(`共 ${changes.length} 项变更`);
  }
  parts.push(auditWorkflowRelease(data.workflow));
  if (resource === 'workflow_instance' && typeof data.outcome === 'string') parts.push(auditWorkflowOutcomes[data.outcome]);
  return { title, actor, context: parts.filter(Boolean).join(' · ') };
}

const auditActionLabels: Record<string, string> = {
    request_policy_change: '请求修改保留策略',
    request_archive: '请求归档',
    backup_create: '请求全库备份',
    backup_verify: '请求校验备份',
    backup_drill: '请求恢复演练',
    backup_restore: '请求恢复至隔离库',
    backup_plan: '调整备份计划与保留策略',
    backup_replicate: '请求异地复制',
    backup_fetch: '请求取回异地备份',
    backup_catalog: '请求读取异地目录',
    cancel_archive: '请求撤回归档',
    login_success: '登录成功',
    login_failed: '登录失败',
    logout: '退出登录',
    create: '新增',
    create_org_unit: '创建组织',
    update: '修改',
    update_org_unit: '更新组织',
    delete: '删除',
    delete_org_unit: '删除组织',
    approve: '审批',
    reject: '驳回',
    confirm: '确认',
    start: '发起',
    query: '查询',
    ...aiQueryAuditActionLabels,
    import: '批量导入',
    export: '导出',
    export_denied: '导出被拒绝',
    update_user_access: '调整用户权限',
    set_role_permissions: '设置角色权限',
    create_form_permission: '新增表单权限',
    update_form_permission: '修改表单权限',
    delete_form_permission: '删除表单权限',
    delete_user: '删除用户',
    delete_role: '删除角色',
    draft: '创建草稿',
    sync: '同步',
    upload: '上传',
    freeze: '冻结',
    disable: '停用',
    archive: '归档',
    publish: '发布',
    save_draft: '保存配置草稿',
    publish_section: '发布组件分区',
    create_field: '新增字段',
    update_field: '修改字段',
    archive_field: '归档字段',
    approval_settings: '修改审批设置',
    cancel: '取消流程',
    draft_saved: '保存草稿',
    status_transition: '变更记录状态',
    workflow_dispatch: '发起流程派单',
    retry_workflow_dispatch: '重试流程派单',
    change_password: '修改密码',
    password_reset_requested: '申请重置密码',
    password_reset_confirmed: '完成密码重置',
    update_user_security: '更新账号安全设置',
    revoke_session: '撤销会话',
};

function auditActionLabel(action?: string) {
  return auditActionLabels[action ?? ''] || action || '-';
}

function auditResourceLabel(resource?: string) {
  if (resource?.startsWith('form_application:')) return '表单申请';
  if (resource?.startsWith('alert:')) return '告警';
  if (resource?.startsWith('material:')) return '料号申请';
  const labels: Record<string, string> = {
    auth: '登录认证',
    audit_retention: '数据库运维',
    database_backup: '数据库备份与恢复',
    application: '应用',
    application_binding: '应用绑定',
    platform_menu_node: '菜单节点',
    platform_form: '应用表单',
    form: '表单',
    physical_record: '表单记录',
    dynamic_record: '动态记录',
    workflow: '流程',
    workflow_def: '流程定义',
    workflow_binding: '流程绑定',
    workflow_instance: '流程实例',
    component_page: '组件页面',
    report: '报表',
    role_permission: '角色权限',
    role: '角色',
    ontology_object: '本体对象',
    ontology_relation: '本体关系',
    graph: '图谱',
    ai_assistant: 'AI 助手',
    ai_settings: 'AI 设置',
    data_asset: '数据资产',
    knowledge_asset: '知识资产',
    knowledge: '知识查询',
    maintenance_order: '维修工单',
    material_batch: '物料批次',
    supplier: '供应商',
    user: '用户',
    org_unit: '组织',
    notification: '通知',
    audit: '审计归档',
  };
  return labels[resource ?? ''] || resource || '-';
}


