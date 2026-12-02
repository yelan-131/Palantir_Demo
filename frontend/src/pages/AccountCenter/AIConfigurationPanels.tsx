import { createUuid } from '@/utils/uuid';
import type { DiscoveredAIModel } from '@/services/api';
import { useCallback, useEffect, useRef, useState } from 'react';
import { PlusOutlined, DeleteOutlined, ApiOutlined, LockOutlined, SearchOutlined } from '@/components/Icon/ant';
import { Alert, Button, Card, Checkbox, Collapse, Empty, Form, Input, InputNumber, Modal, Select, Space, Spin, Statistic, Switch, Tag } from 'antd';
import type { FormInstance } from 'antd';
import ModelIdField from './ModelIdField';

export type TestTarget = { serviceId?: string; modelId?: string; purpose?: string };
const number = (label: string, name: (string | number)[], min: number, max: number, extra?: string) => <Form.Item label={label} name={name} extra={extra}><InputNumber min={min} max={max} precision={0} placeholder="使用默认值" /></Form.Item>;

function isOfficialDeepSeek(baseUrl: string, modelId: string) {
  try {
    return new URL(baseUrl).hostname === 'api.deepseek.com' &&
      ['deepseek-flash', 'deepseek-v4-pro', 'deepseek-v4-flash', 'deepseek-v4-flash-vision-exp', 'deepseek-chat', 'deepseek-reasoner'].includes(modelId);
  } catch {
    return false;
  }
}

export function AIStatusSummary({ items }: { items: { label: string; value: string | number }[] }) {
  return <div className="ai-status-summary">{items.map(item => <Card key={item.label}><Statistic title={item.label} value={item.value} /></Card>)}</div>;
}

type ModelServiceDraft = {
  id: string;
  name?: string;
  provider?: string;
  baseUrl?: string;
  apiKey?: string;
  organization?: string;
  project?: string;
  timeoutSeconds?: number;
  models?: Partial<DiscoveredAIModel>[];
};

type ModelQueryTarget = { serviceId: string; serviceName: string };

type CatalogResult =
  | { status: 'loading' }
  | { status: 'failed'; error: string }
  | { status: 'ready'; models: DiscoveredAIModel[] };

const modelQueryConnectionFields = ['provider', 'baseUrl', 'apiKey', 'organization', 'project', 'timeoutSeconds'] as const;

function sameModelConnection(service?: ModelServiceDraft, source?: ModelServiceDraft) {
  return Boolean(service && source && service.id === source.id && modelQueryConnectionFields.every(key => service[key] === source[key]));
}

function configuredModelIds(service?: ModelServiceDraft) {
  return new Set((service?.models ?? []).map(model => model.id?.trim()).filter(Boolean));
}

function isEmptyStarterModel(model: Partial<DiscoveredAIModel>) {
  return model.id === '' && model.name === '' && model.inputTypes?.length === 1 && model.inputTypes[0] === 'text'
    && Object.entries(model).every(([key, value]) => ['id', 'name', 'inputTypes'].includes(key) || value == null);
}

export function ServiceCatalogPanel({ form, values, onChange, onTest, testing, queryModels, active }: {
  form: FormInstance;
  values: any;
  onChange: () => void;
  onTest: (target: TestTarget) => void;
  testing: boolean;
  queryModels: (serviceId: string) => Promise<DiscoveredAIModel[]>;
  active: boolean;
}) {
  const services: ModelServiceDraft[] = values.modelServices || [];
  const [selected, setSelected] = useState('');
  const [queryTarget, setQueryTarget] = useState<ModelQueryTarget | null>(null);
  const [serviceCatalogs, setServiceCatalogs] = useState(new Map<string, CatalogResult & { request: number }>());
  const [pickedModels, setPickedModels] = useState<Set<string>>(new Set());
  const [modelFilter, setModelFilter] = useState('');
  const [duplicateModelEdits, setDuplicateModelEdits] = useState<Record<string, string>>({});
  const queryRevision = useRef(0);
  const observedServices = useRef(services);
  const activeServiceId = services.some(service => service.id === selected) ? selected : services[0]?.id;
  const used = (sid: string, mid?: string) => Object.values(values.modelAssignments || {}).some((ref: any) => ref?.serviceId === sid && (!mid || ref.modelId === mid));
  const add = () => {
    const id = `service-${createUuid().slice(0, 8)}`;
    form.setFieldsValue({ modelServices: [...services, { id, name: '新模型服务', provider: 'openai-compatible', baseUrl: '', apiKey: '', timeoutSeconds: 30, retryCount: 2, models: [{ id: '', name: '', inputTypes: ['text'] }] }] });
    setSelected(id); onChange();
  };

  const currentServices = () => (form.getFieldValue('modelServices') ?? []) as ModelServiceDraft[];
  const catalogFor = (service?: ModelServiceDraft) => {
    if (service && sameModelConnection(service, observedServices.current.find(item => item.id === service.id))) {
      return serviceCatalogs.get(service.id);
    }
    return undefined;
  };

  useEffect(() => {
    const previous = observedServices.current;
    observedServices.current = services;
    setServiceCatalogs(current => {
      const next = new Map(current);
      for (const serviceId of current.keys()) {
        if (!sameModelConnection(services.find(item => item.id === serviceId), previous.find(item => item.id === serviceId))) {
          next.delete(serviceId);
        }
      }
      return next.size === current.size ? current : next;
    });
  }, [services]);

  const loadServiceCatalog = async (serviceId: string) => {
    const service = currentServices().find(item => item.id === serviceId);
    if (!service || catalogFor(service)?.status === 'loading') return;
    const request = ++queryRevision.current;
    setServiceCatalogs(current => new Map(current).set(serviceId, { request, status: 'loading' }));
    const finish = (result: CatalogResult) => {
      if (!sameModelConnection(currentServices().find(item => item.id === serviceId), service)) return;
      setServiceCatalogs(current => current.get(serviceId)?.request === request
        ? new Map(current).set(serviceId, { request, ...result })
        : current);
    };
    try {
      const items = await queryModels(serviceId);
      const uniqueModels = new Map<string, DiscoveredAIModel>();
      for (const model of items) {
        const id = model.id.trim();
        if (id && !uniqueModels.has(id)) uniqueModels.set(id, { ...model, id });
      }
      finish({ status: 'ready', models: [...uniqueModels.values()] });
    } catch (error) {
      const detail = error instanceof Error && error.message ? error.message : '请检查模型服务的连接配置后重试。';
      finish({ status: 'failed', error: detail });
    }
  };

  const loadModelQuery = (serviceId: string) => {
    const service = currentServices().find(item => item.id === serviceId);
    if (!service) return;
    setQueryTarget({ serviceId, serviceName: service.name?.trim() || '未命名服务' });
    setPickedModels(new Set());
    setModelFilter('');
    void loadServiceCatalog(serviceId);
  };

  const closeModelQuery = useCallback(() => {
    setQueryTarget(null);
  }, []);

  useEffect(() => {
    if (!active) closeModelQuery();
  }, [active, closeModelQuery]);

  const appendPickedModels = () => {
    if (!queryTarget) return;
    const latest = currentServices();
    const index = latest.findIndex(service => service.id === queryTarget.serviceId);
    const service = latest[index];
    const result = catalogFor(service);
    if (result?.status !== 'ready') return;
    const existing = configuredModelIds(service);
    const additions = result.models.filter(model => pickedModels.has(model.id) && !existing.has(model.id));
    if (!additions.length) return;
    const models = service.models ?? [];
    const kept = models.length === 1 && isEmptyStarterModel(models[0]) ? [] : models;
    form.setFieldValue(['modelServices', index, 'models'], [...kept, ...additions]);
    closeModelQuery();
    onChange();
  };

  const queryService = services.find(service => service.id === queryTarget?.serviceId);
  const modelQuery: CatalogResult | undefined = queryTarget ? catalogFor(queryService) ?? {
    status: 'failed', error: '连接配置已变化，请重新查询。',
  } : undefined;
  const existingModels = configuredModelIds(queryService);
  const catalogModels = modelQuery?.status === 'ready' ? modelQuery.models : [];
  const keyword = modelFilter.trim().toLowerCase();
  const visibleModels = catalogModels.filter(model => model.id.toLowerCase().includes(keyword) || model.name?.toLowerCase().includes(keyword));
  const pickedCount = catalogModels.filter(model => pickedModels.has(model.id) && !existingModels.has(model.id)).length;

  return <div className="ai-catalog">
    <aside className="ai-service-list" aria-label="模型服务列表">
      <div className="ai-service-list-heading">
        <h2>服务列表</h2>
        <Button size="small" type="text" icon={<PlusOutlined />} aria-label="添加模型服务" title="添加模型服务" onClick={add} />
      </div>
      <ul>
        {services.map(service => (
          <li key={service.id}>
            <button type="button" aria-pressed={service.id === activeServiceId} onClick={() => setSelected(service.id)}>
              <span>{service.name || '未命名服务'}</span>
              <small>{(service.models || []).filter(model => model.id).length} 个模型</small>
            </button>
          </li>
        ))}
      </ul>
      {!services.length && <p className="ai-service-empty">暂无模型服务</p>}
    </aside>
    <div className="ai-service-editor">
    <Form.List name="modelServices">{(fields, { remove }) => fields.map(field => {
      const service = services[field.name];
      if (!service) return null;
      return <section key={field.key} hidden={service.id !== activeServiceId}>
        <Form.Item name={[field.name, 'id']} hidden><Input /></Form.Item>
        <Card title="连接配置" className="settings-section ai-catalog-connection" extra={
          <Space wrap>
            <Button size="small" icon={<ApiOutlined />} loading={testing} onClick={() => onTest({ serviceId: service.id, modelId: service.models?.[0]?.id })}>测试连接</Button>
            <Button size="small" type="text" danger disabled={services.length === 1 || used(service.id)} title={used(service.id) ? '请先修改引用此服务的模型用途' : undefined} onClick={() => remove(field.name)}>移除服务</Button>
          </Space>
        }>
          <div className="ai-catalog-field-grid">
            <Form.Item name={[field.name, 'name']} label="服务名称" rules={[{ required: true, whitespace: true, message: '请输入服务名称' }]}><Input placeholder="例如：企业模型网关" /></Form.Item>
            <Form.Item name={[field.name, 'provider']} label="接口适配类型">
              <Select options={[
                { value: 'openai-compatible', label: '通用 Chat Completions' },
                { value: 'deepseek', label: 'DeepSeek 兼容' },
                { value: 'openai', label: 'OpenAI 兼容' },
                { value: 'glm', label: 'GLM 兼容' },
                { value: 'qwen', label: 'Qwen 兼容' },
              ]} />
            </Form.Item>
            <Form.Item name={[field.name, 'baseUrl']} label="服务地址" rules={[{ required: true, message: '请输入服务地址' }, { validator: (_, value) => { try { const url = new URL(value); return ['http:', 'https:'].includes(url.protocol) && url.hostname && !url.username && !url.password ? Promise.resolve() : Promise.reject(new Error('请输入不含账号密码的 HTTP(S) 地址')); } catch { return Promise.reject(new Error('请输入完整的 HTTP(S) 地址')); } } }]}><Input placeholder="https://gateway.example.com/v1" autoComplete="off" /></Form.Item>
            <Form.Item name={[field.name, 'apiKey']} label={<>API Key <Tag>{service.apiKey === '********' ? '已保存' : service.apiKey ? '待保存' : '未配置'}</Tag></>} tooltip="星号表示保留已存密钥；清空并保存将移除密钥。"><Input.Password autoComplete="new-password" placeholder="输入此服务的 API Key" /></Form.Item>
          </div>
          {/^https?:\/\/(localhost|127\.0\.0\.1)(:|\/|$)/.test(service.baseUrl || '') && <Alert showIcon type="warning" message="后端在 Docker 中，访问宿主机服务请使用 host.docker.internal。" />}
        </Card>
        <Form.List name={[field.name, 'models']}>{(models, { add: addModel, remove: removeModel }) => <Card
          title="模型目录"
          className="settings-section ai-model-directory"
          extra={<Space wrap>
            <Button size="small" icon={<SearchOutlined />} onClick={() => void loadModelQuery(service.id)}>查询可用模型</Button>
            <Button size="small" icon={<PlusOutlined />} onClick={() => addModel({ id: '', name: '', inputTypes: ['text'] })}>添加模型</Button>
          </Space>}
        >
          <div className="ai-catalog-models">{models.map(modelField => {
            const model = service.models?.[modelField.name] || {};
            const officialDeepSeek = isOfficialDeepSeek(service.baseUrl ?? '', model.id ?? '');
            const path = [modelField.name];
            const rowPath = ['modelServices', field.name, 'models', modelField.name];
            const takenIds = new Set((service.models ?? [])
              .filter((_, index) => index !== modelField.name)
              .flatMap(sibling => sibling.id?.trim() || []));
            const rowKey = `${service.id}:${modelField.key}`;
            const duplicateEdit = model.id && takenIds.has(model.id.trim()) && duplicateModelEdits[rowKey] === model.id;
            const referenced = Boolean(model.id && used(service.id, model.id) && !duplicateEdit);
            const catalog = catalogFor(service);
            const trackDuplicateEdit = (id: string) => {
              const duplicatedId = id && takenIds.has(id.trim()) && used(service.id, id) ? id : undefined;
              setDuplicateModelEdits(current => {
                if (current[rowKey] === duplicatedId) return current;
                const next = { ...current };
                if (duplicatedId) next[rowKey] = duplicatedId;
                else delete next[rowKey];
                return next;
              });
            };
            const applyModelDefaults = (choice: DiscoveredAIModel) => {
              const liveService = currentServices().find(item => item.id === service.id);
              const liveModel = liveService?.models?.[modelField.name];
              if (!liveModel || liveModel.id !== choice.id || choice.id === model.id || !isEmptyStarterModel({ ...liveModel, id: '' })) return;
              if (catalogFor(liveService)?.status !== 'ready') return;
              form.setFieldValue(rowPath, { ...liveModel, ...choice });
              onChange();
            };
            return <div className="ai-catalog-model" key={modelField.key}>
              <div className="ai-catalog-model-row">
                <Form.Item
                  name={[...path, 'id']}
                  label="模型 ID"
                  tooltip={referenced ? '当前 ID 已被模型用途引用，请先调整用途' : undefined}
                  rules={[
                    { required: true, whitespace: true, message: '请选择或输入模型 ID' },
                    { validator: (_, value?: string) => {
                      const live = currentServices().find(item => item.id === service.id);
                      const duplicate = value?.trim() && live?.models?.some((sibling, index) => (
                        index !== modelField.name && sibling.id?.trim() === value.trim()
                      ));
                      return duplicate ? Promise.reject(new Error('此服务已添加该模型 ID')) : Promise.resolve();
                    } },
                  ]}
                >
                  {referenced ? <Input readOnly suffix={<LockOutlined aria-hidden="true" />} /> : <ModelIdField
                    onChange={trackDuplicateEdit}
                    models={catalog?.status === 'ready' ? catalog.models : []}
                    takenIds={takenIds}
                    queried={catalog?.status === 'ready'}
                    loading={catalog?.status === 'loading'}
                    error={catalog?.status === 'failed' ? catalog.error : undefined}
                    disabled={!active || service.id !== activeServiceId}
                    onQuery={() => void loadServiceCatalog(service.id)}
                    onSelectModel={applyModelDefaults}
                  />}
                </Form.Item>
                <Form.Item name={[...path, 'name']} label="显示名称"><Input placeholder="可选，默认使用模型 ID" /></Form.Item>
                <Form.Item name={[...path, 'inputTypes']} label="输入能力"><Select mode="multiple" options={[{ label: '文本', value: 'text' }, { label: '图像', value: 'image' }]} /></Form.Item>
                <Button type="text" aria-label={`移除模型 ${model.id || modelField.name + 1}`} icon={<DeleteOutlined />} disabled={models.length === 1 || referenced} onClick={() => removeModel(modelField.name)} />
              </div>
              <Collapse ghost items={[{ key: 'model', label: '参数设置', children: <div className="ai-catalog-field-grid">
                {number('上下文窗口 · Token', [...path, 'contextWindow'], 1000, officialDeepSeek ? 1048576 : 2000000, officialDeepSeek ? '官方上限 1,048,576，输入和输出共用' : undefined)}
                {number('最大输出 · Token', [...path, 'maxTokens'], 32, officialDeepSeek ? 393216 : 32768, officialDeepSeek ? '官方上限 393,216' : undefined)}
                <Form.Item name={[...path, 'reasoningEffort']} label="推理强度"><Select allowClear placeholder="模型默认" options={['minimal', 'low', 'medium', 'high', 'xhigh', 'max'].map(value => ({ value, label: value }))} /></Form.Item>
              </div> }]} />
            </div>;
          })}</div>
        </Card>}</Form.List>
        <Collapse className="ai-catalog-advanced" items={[{ key: 'advanced', label: '请求与连接参数', children: <div className="ai-catalog-field-grid">
          {number('响应等待回退 · 秒', [field.name, 'timeoutSeconds'], 1, 300, '未设置流式空闲超时时使用')}
          {number('请求重试次数', [field.name, 'retryCount'], 0, 3)}
          {number('流式空闲超时 · 毫秒', [field.name, 'streamIdleTimeoutMs'], 1, 3600000)}
          <Form.Item name={[field.name, 'organization']} label="Organization"><Input placeholder="可选" /></Form.Item>
          <Form.Item name={[field.name, 'project']} label="Project"><Input placeholder="可选" /></Form.Item>
        </div> }]} />

      </section>;
    })}</Form.List>
    <Collapse className="ai-catalog-advanced" items={[{ key: 'sdk', label: 'Harness 进程设置', children: <div className="ai-catalog-field-grid">
      {number('初始化超时 · 秒', ['harnessPolicy', 'initialize_timeout_seconds'], 1, 180)}
      {number('执行超时 · 秒', ['harnessPolicy', 'request_timeout_seconds'], 1, 3600)}
    </div> }]} />
    </div>
    <Modal
      title="查询可用模型"
      width={560}
      open={active && Boolean(modelQuery)}
      onCancel={closeModelQuery}
      onOk={appendPickedModels}
      okText="添加选中模型"
      cancelText="取消"
      okButtonProps={{ disabled: pickedCount === 0 }}
      className="ai-model-query-dialog"
    >
      {queryTarget && modelQuery && <>
        <p className="ai-model-query-source">模型服务 · {queryTarget.serviceName}</p>
        {modelQuery.status === 'loading' && <div className="ai-model-query-loading" role="status"><Spin size="small" />正在读取模型列表</div>}
        {modelQuery.status === 'failed' && <Alert
          type="error"
          showIcon
          message="模型列表查询失败"
          description={modelQuery.error}
          action={<Button size="small" onClick={() => loadModelQuery(queryTarget.serviceId)}>重试</Button>}
        />}
        {modelQuery.status === 'ready' && (catalogModels.length ? <>
          <Input aria-label="筛选可用模型" prefix={<SearchOutlined />} placeholder="按模型 ID 或名称筛选" value={modelFilter} onChange={event => setModelFilter(event.target.value)} allowClear />
          {visibleModels.length ? <ul className="ai-model-query-list" aria-label="可用模型">
            {visibleModels.map(model => {
              const exists = existingModels.has(model.id);
              return <li key={model.id}>
                <Checkbox
                  aria-label={`选择模型 ${model.id}`}
                  disabled={exists}
                  checked={exists || pickedModels.has(model.id)}
                  onChange={event => setPickedModels(current => {
                    const next = new Set(current);
                    if (event.target.checked) next.add(model.id);
                    else next.delete(model.id);
                    return next;
                  })}
                >
                  <span className="ai-model-query-label">
                    <strong>{model.name || model.id}</strong>
                    {model.name && model.name !== model.id && <small>{model.id}</small>}
                  </span>
                </Checkbox>
                {exists && <Tag>已添加</Tag>}
              </li>;
            })}
          </ul> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有匹配的模型" />}
          <p className="ai-model-query-count" role="status">已选 {pickedCount} 个模型</p>
        </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该服务未返回可用模型" />)}
      </>}
    </Modal>
  </div>;
}

type ModelReference = { serviceId: string; modelId: string };
function PurposeModelSelect({ value, onChange, services, purpose, title, placeholder }: { value?: ModelReference | null; onChange?: (value: ModelReference | null) => void; services: any[]; purpose: string; title: string; placeholder: string }) {
  const eligible = services.map(service => ({ ...service, models: (service.models || []).filter((model: any) => model.id && (purpose !== 'document' || model.inputTypes?.includes('image'))) })).filter(service => service.models.length);
  const active = eligible.find(service => service.id === value?.serviceId);
  return <div className="ai-purpose-selects">
    <Select aria-label={`${title}服务`} value={value?.serviceId} placeholder={placeholder} options={eligible.map(service => ({ value: service.id, label: service.name || service.id }))} onChange={serviceId => { const service = eligible.find(item => item.id === serviceId); if (service) onChange?.({ serviceId, modelId: service.models[0].id }); }} />
    <Select aria-label={`${title}模型`} value={value?.modelId} allowClear={purpose !== 'chat'} showSearch optionFilterProp="label" placeholder={value ? '选择模型' : placeholder} options={(active?.models || []).map((model: any) => ({ value: model.id, label: model.name || model.id }))} onChange={modelId => onChange?.(modelId && value ? { serviceId: value.serviceId, modelId } : null)} />
  </div>;
}

export function PurposeModelsPanel({ values, onTest, testing }: { values: any; onTest: (target: TestTarget) => void; testing: boolean }) {
  const services = values.modelServices || [];
  const assignments = values.modelAssignments || {};
  const displayModel = (ref: ModelReference | undefined) => services.find((service: any) => service.id === ref?.serviceId)?.models?.find((model: any) => model.id === ref?.modelId)?.name || ref?.modelId;
  return <div>
    <AIStatusSummary items={[{ label: '默认对话', value: displayModel(assignments.chat) || '未配置' }, { label: '推理', value: displayModel(assignments.reasoning) || '沿用对话模型' }, { label: '文档视觉增强', value: assignments.document ? '已配置' : '关闭' }]} />
    <Card title="用途路由" className="settings-section ai-purpose-list">
      <p className="ai-settings-quiet-note">按用途分别选择服务与模型，保存后用于后续请求。</p>
      <div className="ai-purpose-column-head" aria-hidden="true"><span>用途</span><span>模型服务</span><span>模型</span><span /></div>
      {[
        { key: 'chat', title: '对话', description: '日常问答、文档问答', placeholder: '选择模型服务' },
        { key: 'reasoning', title: '推理', description: '业务分析、工具规划', placeholder: '沿用对话模型' },
        { key: 'document', title: '文档识别', description: '扫描件、图片视觉增强', placeholder: '关闭视觉增强' },
      ].map(purpose => <div className="ai-purpose-row" key={purpose.key}>
        <div><h2>{purpose.title}</h2><p>{purpose.description}</p></div>
        <Form.Item name={['modelAssignments', purpose.key]} rules={purpose.key === 'chat' ? [{ required: true, message: '请选择默认对话模型' }] : []}>
          <PurposeModelSelect services={services} purpose={purpose.key} title={purpose.title} placeholder={purpose.placeholder} />
        </Form.Item>
        <Button size="small" loading={testing} disabled={purpose.key === 'document' && !assignments.document} onClick={() => onTest({ purpose: purpose.key })}>测试</Button>
      </div>)}
      <p className="ai-settings-quiet-note ai-purpose-note">推理模型需支持工具调用；文档识别仅列出支持图像输入的模型。</p>
    </Card>
  </div>;
}

export function NativeCompactionPanel() {
  return <Card title="DSH 会话压缩" className="settings-section ai-safety-card" extra={
    <Form.Item name={['harnessPolicy', 'compaction', 'enabled']} valuePropName="checked" noStyle>
      <Switch aria-label="启用 DSH 会话压缩" />
    </Form.Item>
  }>
    <p className="ai-safety-note">达到阈值时，Harness 压缩较早的对话并保留最近的内容。</p>
    <div className="ai-safety-fields">
      <Form.Item name={['harnessPolicy', 'compaction', 'thresholdRatio']} label="触发比例">
        <InputNumber min={0.01} max={1} step={0.01} />
      </Form.Item>
      <Form.Item name={['harnessPolicy', 'compaction', 'retainRatio']} label="保留比例">
        <InputNumber min={0.01} max={0.99} step={0.01} />
      </Form.Item>
    </div>
    <Collapse ghost className="ai-safety-details" items={[{
      key: 'compression-budget',
      label: '高级压缩参数',
      children: <div className="ai-safety-fields">
        {number('压缩预留 · Token', ['harnessPolicy', 'compaction', 'headroomTokens'], 0, 32768, '留空时按所选模型计算')}
        {number('摘要输出上限 · Token', ['harnessPolicy', 'compaction', 'maxTokens'], 1, 32768, '不得超过模型输出上限')}
      </div>,
    }]} />
  </Card>;
}
