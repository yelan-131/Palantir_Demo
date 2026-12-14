import { useEffect, useRef, useState } from 'react';
import {
  ArrowLeftOutlined, ArrowRightOutlined, CheckOutlined, DatabaseOutlined,
  DeleteOutlined, ExperimentOutlined, PlusOutlined, ReloadOutlined, SendOutlined,
} from '@/components/Icon/ant';
import { Alert, AutoComplete, Button, Checkbox, Empty, Input, Popconfirm, Radio, Select, Space, Table, Tag } from 'antd';
import { isAxiosError } from 'axios';
import {
  getModelingProfile, submitModelingDraft, suggestModelingDraft, validateModelingDraft,
  type ModelingDraft, type ModelingField, type ModelingFieldProfile, type ModelingRelation,
  type ModelingReceipt, type ModelingRow, type ModelingSourceProfile, type ModelingSuggestion, type ModelingValidation,
} from '../../services/sourceModeling';
import type { DataAsset, OntologyObject } from './semanticAssetShared';
import './source-modeling-wizard.css';

const steps = [
  { title: '选择来源', detail: '数据源和数据表' },
  { title: '查看数据画像', detail: '字段、样本和关系线索' },
  { title: '确认识别结果', detail: '对象、属性和关系' },
  { title: '验证并提交', detail: '预览映射结果并送审' },
];

const fieldTypes = [
  { value: 'string', label: '文本' }, { value: 'integer', label: '整数' },
  { value: 'decimal', label: '小数' }, { value: 'boolean', label: '布尔值' },
  { value: 'date', label: '日期' }, { value: 'datetime', label: '日期时间' },
  { value: 'json', label: 'JSON' },
];

const numberFormat = new Intl.NumberFormat('zh-CN');
const propertyCode = (field: OntologyObject['fields'][number]) => field.code || field.name;
const publishedProperties = (model?: OntologyObject) => (model?.fields || []).filter(field => field.status === 'published');
const sourceLabel = (field: ModelingFieldProfile) => field.label || field.name;
const receiptStatus = { pending_review: '建模草稿已提交审核', pending_publish: '建模方案已批准，等待发布', published: '建模方案已发布' };

const displayValue = (value: unknown): string => {
  if (value == null) return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
};

function errorMessage(error: unknown, fallback: string) {
  const detail: unknown = isAxiosError(error) ? error.response?.data?.detail : undefined;
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') {
    return detail.message;
  }
  return fallback;
}

function RowPreview({ rows, fields }: { rows: ModelingRow[]; fields?: Array<{ code: string; name: string }> }) {
  if (!rows.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无可预览的数据" />;
  const keys = [...new Set(rows.flatMap(Object.keys))];
  const previewColumns = keys.map(key => ({
    key,
    title: fields?.find(field => field.code === key)?.name || key,
    render: (_: unknown, row: { index: number; data: ModelingRow }) => {
      const value = displayValue(row.data[key]);
      return <span className="source-modeling-preview-cell" title={value}>{value}</span>;
    },
  }));
  return <Table size="small" columns={previewColumns} dataSource={rows.map((data, index) => ({ data, index }))}
    rowKey="index" pagination={rows.length > 5 && { pageSize: 5, showSizeChanger: false }} scroll={{ x: 'max-content' }} />;
}

export type SourceModelingWizardProps = {
  assets: DataAsset[];
  models: OntologyObject[];
  initialSourceId?: number;
  initialEntityName?: string;
  initialObjectCode?: string;
  onScan?: (sourceId: number) => Promise<void>;
  onSubmitted: (id: number, status: ModelingReceipt['status']) => void | Promise<void>;
};

export function SourceModelingWizard({
  assets, models, initialSourceId, initialEntityName, initialObjectCode, onScan, onSubmitted,
}: SourceModelingWizardProps) {
  const [step, setStep] = useState(0);
  const [sourceId, setSourceId] = useState(initialSourceId);
  const [entityName, setEntityName] = useState(initialEntityName);
  const [profile, setProfile] = useState<ModelingSourceProfile>();
  const [draft, setDraft] = useState<ModelingDraft>();
  const [newObject, setNewObject] = useState({ code: '', name: '' });
  const [suggestion, setSuggestion] = useState<ModelingSuggestion>();
  const [validation, setValidation] = useState<ModelingValidation>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [receipt, setReceipt] = useState<ModelingReceipt>();
  const operation = useRef(false);
  const markedObject = useRef(initialObjectCode);
  const heading = useRef<HTMLHeadingElement>(null);
  const previousStep = useRef(step);
  useEffect(() => {
    if (previousStep.current !== step) heading.current?.focus();
    previousStep.current = step;
  }, [step]);

  const allowedModels = models.filter(model => model.status === 'published');
  const sources = assets.filter(asset => asset.persisted);
  const source = sources.find(asset => asset.id === sourceId);
  const entity = source?.tables.find(table => table.name === entityName);
  const selection = source && source.allow_ontology !== false && entity
    ? { source_id: source.id, entity_name: entity.name } : undefined;
  const existingModel = draft?.mode === 'reuse' ? allowedModels.find(model => model.code === draft.object_code) : undefined;
  const modelProperties = publishedProperties(existingModel);
  const modelOptions = allowedModels.map(model => ({ value: model.code, label: `${model.name} · ${model.code}` }));
  const fieldsBySource = new Map(draft?.fields.map(field => [field.source_field, field]));
  const mappedSourceOptions = profile?.fields.filter(field => fieldsBySource.has(field.name)).map(field => ({
    value: field.name,
    label: field.label && field.label !== field.name ? `${field.label} · ${field.name}` : field.name,
  })) || [];
  const propertiesByCode = new Map(modelProperties.map(property => [propertyCode(property), property]));

  const run = async (action: () => Promise<void>, fallback: string) => {
    if (operation.current) return;
    operation.current = true;
    setBusy(true);
    setError(undefined);
    try {
      await action();
    } catch (failure) {
      setError(errorMessage(failure, fallback));
    } finally {
      operation.current = false;
      setBusy(false);
    }
  };

  const clearResults = () => {
    setProfile(undefined);
    setDraft(undefined);
    setSuggestion(undefined);
    setValidation(undefined);
    setError(undefined);
  };

  const revise = (nextDraft: ModelingDraft) => {
    setDraft(nextDraft);
    setValidation(undefined);
    setError(undefined);
  };

  const applyModel = (nextDraft: ModelingDraft, code: string): ModelingDraft => {
    const model = allowedModels.find(item => item.code === code);
    if (!model) return { ...nextDraft, mode: 'reuse', object_code: '', object_name: '' };
    const properties = publishedProperties(model);
    return {
      ...nextDraft,
      mode: 'reuse',
      object_code: model.code,
      object_name: model.name,
      fields: nextDraft.fields.map(field => {
        const canonical = properties.find(item => propertyCode(item) === field.code || propertyCode(item) === field.source_field);
        return canonical ? { ...field, code: propertyCode(canonical), name: canonical.label || canonical.name, type: canonical.type } : field;
      }),
    };
  };

  const profileSource = () => selection && run(async () => {
    let nextProfile = profile;
    if (!nextProfile) {
      try {
        nextProfile = await getModelingProfile(selection);
      } catch (failure) {
        if (!onScan || !isAxiosError(failure) || failure.response?.status !== 404) throw failure;
        await onScan(selection.source_id);
        nextProfile = await getModelingProfile(selection);
      }
    }
    setProfile(nextProfile);
    setStep(1);
  }, '读取数据画像失败，请检查连接后重试。');

  const identify = (useAi = false) => selection && run(async () => {
    if (draft && !useAi) {
      setStep(2);
      return;
    }
    const result = await suggestModelingDraft(selection, useAi);
    const proposed = result.draft;
    if (proposed.mode === 'new') setNewObject({ code: proposed.object_code, name: proposed.object_name });
    const targetCode = draft?.mode === 'reuse' ? draft.object_code : markedObject.current;
    revise(targetCode && allowedModels.some(model => model.code === targetCode) ? applyModel(proposed, targetCode) : proposed);
    markedObject.current = undefined;
    setSuggestion(result);
    setStep(2);
  }, useAi ? 'AI 识别失败，请重试。' : '生成识别结果失败，请重试。');

  const applyField = (sourceField: string, replacement?: ModelingField) => {
    if (!draft) return;
    const fields = replacement && !draft.fields.some(field => field.source_field === sourceField)
      ? [...draft.fields, replacement]
      : draft.fields.flatMap(field => field.source_field !== sourceField ? [field] : replacement ? [replacement] : []);
    revise({ ...draft, fields });
  };

  const reviseRelation = (index: number, replacement?: ModelingRelation) => {
    if (!draft) return;
    revise({ ...draft, relations: draft.relations.flatMap((relation, position) => {
      if (position !== index) return [relation];
      return replacement ? [replacement] : [];
    }) });
  };

  const checkDraft = () => selection && draft && run(async () => {
    setStep(3);
    setValidation(undefined);
    setValidation(await validateModelingDraft({ ...selection, draft }));
  }, '验证失败，请重试。');

  const submitDraft = () => selection && draft && validation?.valid && run(async () => {
    const result = await submitModelingDraft({ ...selection, draft });
    setReceipt(result);
    await onSubmitted(result.id, result.status);
  }, '操作失败，请稍后重试。');

  const goBack = () => {
    setError(undefined);
    setStep(previous => Math.max(0, previous - 1));
  };

  const stepHeading = (title: string, description: string) => <div className="source-modeling-heading">
    <h3 ref={heading} tabIndex={-1}>{title}</h3><p>{description}</p>
  </div>;

  return <section className="source-modeling" aria-label="从数据源建模" aria-busy={busy}>
    <ol className="source-modeling-steps" aria-label="建模步骤">
      {steps.map((item, index) => <li key={item.title} aria-current={index === step ? 'step' : undefined} data-complete={index < step}>
        <span className="source-modeling-step-index" aria-hidden="true">{index < step ? <CheckOutlined /> : index + 1}</span>
        <span><strong>{item.title}</strong><small>{item.detail}</small></span>
      </li>)}
    </ol>

    <div className="source-modeling-body">
      {error && <Alert type="error" showIcon message={error} />}
      {receipt ? <Alert type="success" showIcon message={receiptStatus[receipt.status]}
        action={<Space wrap>
          <Button onClick={() => run(async () => { await onSubmitted(receipt.id, receipt.status); }, '打开提交详情失败，请重试。')}
            loading={busy}>查看结果</Button>
          <Button disabled={busy} onClick={() => {
            clearResults();
            setNewObject({ code: '', name: '' });
            setReceipt(undefined);
            setStep(0);
          }}>开始新建模</Button>
        </Space>} /> : <>
        {step === 0 && <>
          {stepHeading('选择建模来源', '选择一个已接入的数据源及其数据表，读取可用于建模的字段和样本。')}
          {!sources.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无已接入的数据源，请在「数据资产」中接入数据源。" /> :
            <div className="source-modeling-source-grid">
              <div className="source-modeling-controls">
                <label htmlFor="model-source">数据源</label>
                <Select id="model-source" placeholder="选择数据源" value={sourceId} disabled={busy} showSearch optionFilterProp="label"
                  options={sources.map(asset => ({ value: asset.id, label: `${asset.name}${asset.allow_ontology === false ? '（未授权建模）' : ''}`, disabled: asset.allow_ontology === false }))}
                  onChange={value => { setSourceId(value); setEntityName(undefined); clearResults(); }} />
                <label htmlFor="model-source-entity">数据表</label>
                <Select id="model-source-entity" placeholder="选择数据表" value={entity?.name} showSearch optionFilterProp="label"
                  disabled={busy || !source?.tables.length || source.allow_ontology === false}
                  options={source?.tables.map(table => ({ value: table.name, label: table.label === table.name ? table.name : `${table.label || table.name} · ${table.name}` }))}
                  onChange={value => { setEntityName(value); clearResults(); }} />
                {source?.allow_ontology === false && <p className="source-modeling-muted">请在数据源连接设置中开启对象建模权限。</p>}
                {source && source.allow_ontology !== false && !source.tables.length && <p className="source-modeling-muted">暂无可选的数据表。请扫描元数据以获取表和字段。</p>}
                {source && source.allow_ontology !== false && onScan && <div><Button icon={<ReloadOutlined />} disabled={busy}
                  onClick={() => run(async () => { await onScan(source.id); clearResults(); }, '扫描元数据失败，请检查连接后重试。')}>扫描元数据</Button></div>}
              </div>
              <aside className="source-modeling-source-summary">
                <h4><DatabaseOutlined /> {source?.name || '来源概况'}</h4>
                {source ? <dl>
                  <div><dt>来源类型</dt><dd>{source.type || '—'}</dd></div>
                  <div><dt>数据表</dt><dd>{entity?.label || entity?.name || '未选择'}</dd></div>
                  <div><dt>目录字段</dt><dd>{entity ? numberFormat.format(entity.fields.length) : '—'}</dd></div>
                </dl> : <p>选择数据源后查看来源类型和数据表。</p>}
              </aside>
            </div>}
        </>}

        {step === 1 && profile && <>
          {stepHeading(profile.entity_label || profile.entity_name, '核对来源字段、样本值与关系线索，再生成可编辑的建模草稿。')}
          <div className="source-modeling-profile-stats" aria-label="样本概况">
            <span>记录总数 <strong>{profile.row_count == null ? '未知' : numberFormat.format(profile.row_count)}</strong></span>
            <span>已读取样本 <strong>{numberFormat.format(profile.sample_count)}</strong></span>
            <span>来源字段 <strong>{numberFormat.format(profile.fields.length)}</strong></span>
          </div>
          {profile.sample_count === 0 && <Alert type="info" showIcon message={profile.restricted
            ? '受限数据源仅显示字段元数据。' : '当前来源没有可读取的样本，可依据字段元数据继续建模。'} />}
          <Table<ModelingFieldProfile> size="small" dataSource={profile.fields} rowKey="name" scroll={{ x: 620 }}
            pagination={profile.fields.length > 10 && { pageSize: 10, showSizeChanger: false }} columns={[
              { title: '来源字段', key: 'label', render: (_, field) => <><strong>{sourceLabel(field)}</strong><small className="source-modeling-code">{field.name}</small></> },
              { title: '来源类型', key: 'type', dataIndex: 'type', render: (type: string) => <Tag>{type || '未知'}</Tag> },
              { title: '字段约束', key: 'constraints', render: (_, field) => field.primary_key ? <Tag>主键</Tag> : field.nullable === false ? '必填' : '—' },
              { title: '样本非空', key: 'non_null', dataIndex: 'non_null', render: (count?: number) => count == null ? '—' : `${numberFormat.format(count)} / ${profile.sample_count}` },
              { title: '样本不同值', key: 'distinct', dataIndex: 'distinct', render: (count?: number) => count == null ? '—' : numberFormat.format(count) },
              { title: '样本值', key: 'sample_values', render: (_, field) => (field.sample_values || []).length ?
                <div className="source-modeling-samples">{field.sample_values?.map((value, index) => <Tag key={index} title={displayValue(value)}>{displayValue(value)}</Tag>)}</div> : '—' },
            ]} />
          {!!profile.relationships?.length && <details className="source-modeling-details">
            <summary>来源关系线索（{profile.relationships.length}）</summary>
            <ul>{profile.relationships.map((relation, index) => <li key={index}>
              {relation.name || relation.source_field || '来源字段'} → {[relation.target_entity, relation.target_field].filter(Boolean).join('.') || '目标字段'}
            </li>)}</ul>
          </details>}
          {!!profile.sample_rows.length && <details className="source-modeling-details">
            <summary>查看原始样本</summary>
            <RowPreview rows={profile.sample_rows} />
          </details>}
        </>}

        {step === 2 && draft && profile && <>
          <div className="source-modeling-section-heading">
            {stepHeading('确认建模草稿', '核对对象类型、属性映射和对象间的关系。')}
            {profile.allow_ai && <Popconfirm title="用 AI 重新识别？" description="重新识别将替换当前草稿。" okText="重新识别" cancelText="取消"
              onConfirm={() => identify(true)} disabled={busy}>
              <Button icon={<ExperimentOutlined />} disabled={busy}>用 AI 重新识别</Button>
            </Popconfirm>}
          </div>
          {suggestion && <details className="source-modeling-details" open={suggestion.evidence.length > 0}>
            <summary>{suggestion.method === 'ai' ? 'AI 识别依据' : '基于来源元数据识别'}{suggestion.evidence.length ? `（${suggestion.evidence.length}）` : ''}</summary>
            {suggestion.evidence.length ? <ul>{suggestion.evidence.map((evidence, index) => <li key={index}>{evidence}</li>)}</ul> : <p>请结合字段名称与样本核对识别结果。</p>}
          </details>}
          <div className="source-modeling-object-form">
            <div className="source-modeling-object-mode"><span id="source-modeling-object-mode">对象类型</span>
              <Radio.Group aria-labelledby="source-modeling-object-mode" value={draft.mode} disabled={busy} onChange={event => {
                if (event.target.value === 'reuse') {
                  setNewObject({ code: draft.object_code, name: draft.object_name });
                  revise(applyModel(draft, ''));
                } else {
                  revise({ ...draft, mode: 'new', object_code: newObject.code, object_name: newObject.name });
                }
              }}>
                <Radio.Button value="new">新建对象</Radio.Button>
                <Radio.Button value="reuse" disabled={!allowedModels.length}>复用已有对象</Radio.Button>
              </Radio.Group>
            </div>
            {draft.mode === 'new' ? <>
              <label>对象名称<Input value={draft.object_name} disabled={busy} placeholder="输入业务名称" maxLength={200}
                onChange={event => revise({ ...draft, object_name: event.target.value })} /></label>
              <label>对象编码<Input value={draft.object_code} disabled={busy} placeholder="输入唯一编码" maxLength={120}
                onChange={event => revise({ ...draft, object_code: event.target.value })} /></label>
            </> : <label>已有对象<Select aria-label="已有对象" value={draft.object_code || undefined} options={modelOptions} disabled={busy}
              showSearch optionFilterProp="label" placeholder="选择已有对象" onChange={code => revise(applyModel(draft, code))} /></label>}
            <label>记录标识字段<Select aria-label="记录标识字段" allowClear showSearch optionFilterProp="label"
              placeholder="选择可唯一识别记录的来源字段" options={mappedSourceOptions} value={draft.identity_field || undefined} disabled={busy}
              onChange={identity_field => revise({ ...draft, identity_field })} /></label>
            {draft.mode === 'new' && <label className="source-modeling-object-description">对象说明<Input.TextArea value={draft.description} rows={2}
              disabled={busy} maxLength={5000} placeholder="填写该对象的业务含义（选填）" onChange={event => revise({ ...draft, description: event.target.value })} /></label>}
          </div>

          <section aria-labelledby="source-modeling-properties">
            <div className="source-modeling-subheading"><h4 id="source-modeling-properties">属性映射</h4><span>已选 {draft.fields.length} 个字段</span></div>
            <Table<ModelingFieldProfile> size="small" dataSource={profile.fields} rowKey="name" scroll={{ x: 770 }}
              pagination={profile.fields.length > 10 && { pageSize: 10, showSizeChanger: false }} columns={[
                { title: '使用', key: 'include', width: 56, render: (_, field) => <Checkbox aria-label={`使用字段 ${sourceLabel(field)}`} disabled={busy}
                  checked={fieldsBySource.has(field.name)} onChange={event => {
                    const baseline = suggestion?.draft.fields.find(item => item.source_field === field.name);
                    const property = propertiesByCode.get(baseline?.code || field.name);
                    const included = property ? { source_field: field.name, code: propertyCode(property), name: property.label || property.name, type: property.type }
                      : baseline || { source_field: field.name, code: field.name, name: sourceLabel(field), type: fieldTypes.some(item => item.value === field.type) ? field.type : 'string' };
                    applyField(field.name, event.target.checked ? included : undefined);
                  }} /> },
                { title: '来源字段', key: 'source', width: 155, render: (_, field) => <><strong>{sourceLabel(field)}</strong><small className="source-modeling-code">{field.name}</small></> },
                { title: '属性编码', key: 'code', width: 160, render: (_, field) => {
                  const item = fieldsBySource.get(field.name);
                  return item && <AutoComplete aria-label={`${field.name} 属性编码`} value={item.code} disabled={busy}
                    options={modelProperties.map(property => ({ value: propertyCode(property), label: `${property.label || property.name} · ${propertyCode(property)}` }))}
                    onChange={code => {
                      const property = propertiesByCode.get(code);
                      applyField(field.name, property ? { ...item, code, name: property.label || property.name, type: property.type } : { ...item, code });
                    }}><Input maxLength={120} /></AutoComplete>;
                } },
                { title: '属性名称', key: 'name', width: 150, render: (_, field) => {
                  const item = fieldsBySource.get(field.name);
                  return item && <Input aria-label={`${field.name} 属性名称`} value={item.name} disabled={busy || propertiesByCode.has(item.code)} maxLength={200}
                    onChange={event => applyField(field.name, { ...item, name: event.target.value })} />;
                } },
                { title: '类型', key: 'type', width: 115, render: (_, field) => {
                  const item = fieldsBySource.get(field.name);
                  const options = item && !fieldTypes.some(option => option.value === item.type) ? [...fieldTypes, { value: item.type, label: item.type }] : fieldTypes;
                  return item && <Select aria-label={`${field.name} 属性类型`} options={options} value={item.type} disabled={busy || propertiesByCode.has(item.code)}
                    onChange={type => applyField(field.name, { ...item, type })} />;
                } },
                { title: '单位', key: 'unit', width: 100, render: (_, field) => {
                  const item = fieldsBySource.get(field.name);
                  return item && <Input aria-label={`${field.name} 单位`} value={item.unit || ''} disabled={busy} placeholder="选填" maxLength={120}
                    onChange={event => applyField(field.name, { ...item, unit: event.target.value })} />;
                } },
                { title: '参与相似度', key: 'comparable', width: 95, render: (_, field) => {
                  const item = fieldsBySource.get(field.name);
                  return item && <Checkbox aria-label={`${field.name} 参与相似度`} checked={!!item.comparable} disabled={busy}
                    onChange={event => applyField(field.name, { ...item, comparable: event.target.checked })} />;
                } },
              ]} />
          </section>

          <section aria-labelledby="source-modeling-relations">
            <div className="source-modeling-subheading">
              <h4 id="source-modeling-relations">关系映射</h4>
              <Button icon={<PlusOutlined />} disabled={busy || !allowedModels.length || !draft.fields.length || draft.relations.length >= 100} onClick={() => revise({ ...draft, relations: [
                ...draft.relations, { name: '', source_field: '', target_object_code: '', target_field: '' },
              ] })}>添加关系</Button>
            </div>
            {!draft.relations.length && <p className="source-modeling-muted">{allowedModels.length ? '可选择来源字段与目标对象的属性进行匹配。' : '建立目标对象后，可为当前对象添加关系。'}</p>}
            {draft.relations.map((relation, index) => {
              const target = allowedModels.find(model => model.code === relation.target_object_code);
              return <div className="source-modeling-relation" key={index}>
                <label>关系名称<Input value={relation.name} disabled={busy} placeholder="输入关系名称" maxLength={200}
                  onChange={event => reviseRelation(index, { ...relation, name: event.target.value })} /></label>
                <label>来源字段<Select aria-label={`关系 ${index + 1} 来源字段`} options={mappedSourceOptions} value={relation.source_field || undefined}
                  disabled={busy} showSearch optionFilterProp="label" placeholder="选择字段" onChange={source_field => reviseRelation(index, { ...relation, source_field })} /></label>
                <label>目标对象<Select aria-label={`关系 ${index + 1} 目标对象`} options={modelOptions} value={relation.target_object_code || undefined}
                  disabled={busy} showSearch optionFilterProp="label" placeholder="选择对象"
                  onChange={target_object_code => reviseRelation(index, { ...relation, target_object_code, target_field: '' })} /></label>
                <label>目标属性<Select aria-label={`关系 ${index + 1} 目标属性`} value={relation.target_field || undefined}
                  options={publishedProperties(target).map(field => ({ value: propertyCode(field), label: `${field.label || field.name} · ${propertyCode(field)}` }))}
                  showSearch optionFilterProp="label" disabled={busy || !target} placeholder="选择属性" onChange={target_field => reviseRelation(index, { ...relation, target_field })} /></label>
                <Button aria-label={`移除关系 ${index + 1}`} icon={<DeleteOutlined />} disabled={busy} onClick={() => reviseRelation(index)} />
              </div>;
            })}
          </section>
        </>}

        {step === 3 && draft && <>
          {stepHeading('验证并提交草稿', '检查样本值是否符合属性类型，以及关系字段能否匹配目标对象。')}
          <div className="source-modeling-profile-stats" aria-label="建模结果">
            <span>{draft.mode === 'reuse' ? '复用对象' : '新建对象'} <strong>{draft.object_name || draft.object_code || '未填写'}</strong></span>
            <span>属性 <strong>{draft.fields.length}</strong></span>
            <span>关系 <strong>{draft.relations.length}</strong></span>
          </div>
          {busy && !validation && <Alert type="info" showIcon message="正在验证建模草稿…" />}
          {validation && <>
            <Alert type={validation.valid ? 'success' : 'error'} showIcon
              message={validation.valid ? '验证通过，可以提交审核。' : '验证未通过，请返回确认页修改草稿。'}
              description={validation.errors.length > 0 && <ul className="source-modeling-messages">
                {validation.errors.map((message, index) => <li key={index}>{message}</li>)}
              </ul>} />
            {!!validation.warnings.length && <Alert type="warning" showIcon message="验证提示" description={<ul className="source-modeling-messages">
              {validation.warnings.map((message, index) => <li key={index}>{message}</li>)}
            </ul>} />}
            <section aria-labelledby="source-modeling-preview">
              <div className="source-modeling-subheading"><h4 id="source-modeling-preview">映射后的样本</h4></div>
              <RowPreview rows={validation.preview_rows} fields={draft.fields} />
            </section>
            {!!validation.relation_checks?.length && <section aria-labelledby="source-modeling-relation-results">
              <div className="source-modeling-subheading"><h4 id="source-modeling-relation-results">关系匹配结果</h4></div>
              <div className="source-modeling-relation-checks">{validation.relation_checks.map((check, index) =>
                <div key={index}><span>{check.name}</span><Tag color={check.total > 0 && check.matched === check.total ? 'success' : 'default'}>
                  {check.total ? `匹配 ${check.matched} / ${check.total} 条样本` : '暂无可匹配的样本'}</Tag></div>,
              )}</div>
            </section>}
          </>}
        </>}
      </>}
    </div>

    {receipt === undefined && <footer className="source-modeling-footer">
      {step > 0 ? <Button icon={<ArrowLeftOutlined />} onClick={goBack} disabled={busy}>{step === 3 ? '返回修改' : '上一步'}</Button> : <span />}
      <Space wrap>
        {step === 0 && <Button type="primary" icon={<ArrowRightOutlined />} loading={busy} disabled={!selection} onClick={profileSource}>查看数据画像</Button>}
        {step === 1 && <>
          {profile?.allow_ai && !draft && <Button icon={<ExperimentOutlined />} disabled={busy || !profile.fields.length}
            onClick={() => identify(true)}>用 AI 识别</Button>}
          <Button type="primary" icon={<ArrowRightOutlined />} loading={busy} disabled={!profile?.fields.length} onClick={() => identify()}>确认识别结果</Button>
        </>}
        {step === 2 && <Button type="primary" icon={<CheckOutlined />} loading={busy} onClick={checkDraft}>验证草稿</Button>}
        {step === 3 && <>
          {!validation?.valid && <Button icon={<ReloadOutlined />} loading={busy} onClick={checkDraft}>重新验证</Button>}
          <Button type="primary" icon={<SendOutlined />} loading={busy && !!validation} disabled={!validation?.valid} onClick={submitDraft}>提交审核</Button>
        </>}
      </Space>
    </footer>}
  </section>;
}
