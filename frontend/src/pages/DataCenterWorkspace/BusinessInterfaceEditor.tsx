import { Alert, Button, Checkbox, ConfigProvider, Empty, Input, Select, Skeleton, Typography } from 'antd';
import { useState } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { formSnapshot } from '@/hooks/useDiscardChanges';
import { useSettingState, useSettingSwitch } from './useSettingsExit';
import { objectRuntimeError, objectTypeId, type RuntimeObjectType, type RuntimeRelationType } from '../../services/objectRuntime';
import { loadInterfaces, setBusinessInterface, type BusinessInterface, type InterfaceCatalog } from '../../services/ontologyOperations';
import { actionNames } from './analysisModel';
import { ObjectSetPath, usePublishedRelations } from './ObjectSetPath';
import './objectAnalysis.css';

export default function BusinessInterfaceEditor({ models, initialObjectId, onChange }: {
  models: RuntimeObjectType[]; initialObjectId?: number; onChange: () => void;
}) {
  const [id, setId] = useState(initialObjectId);
  const requestSwitch = useSettingSwitch();
  const [saving, setSaving] = useState(false);
  const [catalog, setCatalog] = useState<InterfaceCatalog>();
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const { items, error: relationError, reload } = usePublishedRelations();
  const selected = models.find(model => objectTypeId(model) === id) ?? models[0];
  useRequestEffect(() => {
    const controller = new AbortController();
    setError('');
    loadInterfaces(controller.signal).then(({ data }) => {
      if (!controller.signal.aborted) setCatalog(data.data);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(objectRuntimeError(reason, '无法加载业务接口。'));
    });
    return () => controller.abort();
  }, [revision]);

  if (!selected) return <Empty description="请先在模型设计中发布对象类型" />;
  if (error || relationError) return <Alert type="error" showIcon message={error || relationError}
    action={<Button onClick={() => { reload(); setRevision(n => n + 1); }}>重试</Button>} />;
  if (!catalog || !items) return <Skeleton active />;
  return <ConfigProvider componentDisabled={saving}><div className="ontology-controls">
    <div>
      <span className="ontology-control-label">对象类型</span>
      <Select showSearch optionFilterProp="label" aria-label="配置业务接口的对象类型"
        value={objectTypeId(selected)} options={models.map(m => ({ label: m.name + ' · ' + m.code, value: objectTypeId(m) }))}
        onChange={next => requestSwitch(() => setId(next))} />
    </div>
    <Binding key={selected.id} model={selected} catalog={catalog} models={models} relations={items}
      saving={saving} setSaving={setSaving} onChange={onChange} />
  </div></ConfigProvider>;
}

function Binding({ model, models, relations, catalog, saving, setSaving, onChange }: {
  model: RuntimeObjectType; models: RuntimeObjectType[]; relations: RuntimeRelationType[];
  saving: boolean; setSaving: (value: boolean) => void;
  catalog: InterfaceCatalog; onChange: () => void;
}) {
  const [value, setValue] = useState<BusinessInterface>(model.business_interface ?? {
    role: null, fields: {}, action: { enabled: false }, sets: [],
  });
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const [baseline, setBaseline] = useState(() => formSnapshot(value));
  useSettingState('interface', baseline !== formSnapshot(value), saving);
  const contract = catalog.interfaces.find(item => item.role === value.role);
  const mapped = new Set(model.record_sources?.flatMap(binding => Object.keys(binding.property_fields)));
  const fields = model.fields.filter(field => field.status === 'published' && mapped.has(field.code || field.name))
    .map(field => ({ label: (field.label || field.name) + ' · ' + (field.code || field.name), value: field.code || field.name }));
  const roles = catalog.roles.map(role => ({ value: role.id, label: role.label }));
  const complete = contract?.fields.every(field => field.optional || value.fields[field.code]) ?? true;
  function update(next: Partial<BusinessInterface>) {
    if (saving) return;
    setError('');
    setSaved(false);
    setValue(prev => ({ ...prev, ...next }));
  }
  function chooseRole(role?: string) {
    const next = catalog.interfaces.find(item => item.role === role);
    const matched = next?.fields.filter(slot => mapped.has(slot.code)).map(slot => [slot.code, slot.code]) ?? [];
    update({ role: role || null, fields: Object.fromEntries(matched), action: { enabled: false } });
  }
  async function save() {
    if (saving) return;
    setSaving(true);
    setSaved(false);
    setError('');
    try {
      await setBusinessInterface(objectTypeId(model), value);
      setBaseline(formSnapshot(value));
      setSaved(true);
      onChange();
    } catch (reason) {
      setError(objectRuntimeError(reason, '保存失败，请核对字段和关系配置。'));
    } finally {
      setSaving(false);
    }
  }
  return <>
    <div>
      <span className="ontology-control-label">业务接口</span>
      <Select aria-label="业务接口类型" allowClear placeholder="通用对象，仅查询已确认的关系"
        value={value.role} showSearch optionFilterProp="label" onChange={role => chooseRole(role ?? undefined)}
        options={catalog.interfaces.map(item => ({ value: item.role, label: item.name }))} />
    </div>
    <Typography.Text type="secondary">使用相同接口的对象会共用分析规则。请按实际业务含义选择接口，核对属性及单位。</Typography.Text>
    {!!contract?.fields.length && <div className="ontology-mappings">
      {contract.fields.map(slot => <div key={slot.code}>
        <span>{slot.name}{slot.unit && '（' + slot.unit + '）'}{slot.optional && '（选填）'}</span>
        <Select aria-label={slot.name} allowClear showSearch optionFilterProp="label" placeholder="选择已映射属性"
          options={fields} value={value.fields[slot.code]} onChange={field => {
            const next = { ...value.fields };
            if (field) next[slot.code] = field;
            else delete next[slot.code];
            update({ fields: next });
          }} />
      </div>)}
    </div>}
    {contract?.action_type && <>
      <Checkbox checked={value.action.enabled}
        onChange={event => update({ action: { ...value.action, enabled: event.target.checked } })}>
        启用{actionNames[contract.action_type]}申请
      </Checkbox>
      {value.action.enabled && <>
        <div className="ontology-pair ontology-roles">
          {([['submit_role_id', '申请角色'], ['review_role_id', '审批角色']] as const).map(([key, label]) => <div key={key}>
            <span className="ontology-control-label">{label}</span>
            <Select allowClear aria-label={label} value={value.action[key]} options={roles} placeholder="仅租户管理员"
              onChange={role => update({ action: { ...value.action, [key]: role ?? null } })} />
          </div>)}
        </div>
        <Typography.Text type="secondary">留空时仅管理员可执行。系统从审批角色中选择另一名能核对相同证据的用户。</Typography.Text>
      </>}
    </>}
    <div className="ontology-subhead">
      <strong>已保存的对象集</strong>
      <Button size="small" disabled={saving || value.sets.length >= 12}
        onClick={() => update({ sets: [...value.sets, { name: '', steps: [] }] })}>添加对象集</Button>
    </div>
    {value.sets.map((item, index) => <div key={index} className="ontology-controls">
      <div className="ontology-set-name">
        <Input aria-label="对象集名称" placeholder="例如关联生产批次" maxLength={40} value={item.name}
          onChange={event => update({ sets: value.sets.map((row, i) => index === i ? { ...row, name: event.target.value } : row) })} />
        <Button type="text" danger onClick={() => update({ sets: value.sets.filter((_, i) => index !== i) })}>移除</Button>
      </div>
      <ObjectSetPath {...{ model, models, relations, steps: item.steps }}
        onChange={steps => update({ sets: value.sets.map((row, i) => index === i ? { ...row, steps } : row) })} />
    </div>)}
    {error && <Alert type="error" showIcon message={error} />}
    {saved && <Alert type="success" showIcon message="业务接口与对象集已保存" />}
    <Button type="primary" className="ontology-run" loading={saving}
      disabled={!complete || value.sets.some(item => !item.name.trim() || !item.steps.length)} onClick={save}>保存业务接口</Button>
  </>;
}
