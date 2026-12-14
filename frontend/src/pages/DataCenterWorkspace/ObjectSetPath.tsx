import { Button, Input, Select, Space, Typography } from 'antd';
import { useState } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import {
  loadRelationTypes, objectRuntimeError, type RuntimeObjectType, type RuntimeRelationType, type RelationshipFilter,
} from '../../services/objectRuntime';
import type { RelationStep } from '../../services/ontologyOperations';
import { relationOptions, resolveSteps } from './analysisModel';

export function usePublishedRelations() {
  const [items, setItems] = useState<RuntimeRelationType[]>();
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  useRequestEffect(() => {
    const controller = new AbortController();
    setError('');
    loadRelationTypes(controller.signal).then(({ data }) => {
      if (!controller.signal.aborted) setItems(data.data.filter(item => item.status === 'published'));
    }).catch(reason => {
      if (!controller.signal.aborted) setError(objectRuntimeError(reason, '无法加载关系类型。'));
    });
    return () => controller.abort();
  }, [revision]);
  return { items, error, reload: () => setRevision(n => n + 1) };
}

interface PathProps {
  model: RuntimeObjectType;
  models: RuntimeObjectType[];
  relations: RuntimeRelationType[];
  steps: RelationStep[];
  onChange: (steps: RelationStep[]) => void;
}

export function ObjectSetPath({ model, models, relations, steps, onChange }: PathProps) {
  const { path, code, valid } = resolveSteps(model.code, steps, models, relations);
  const options = relationOptions(code, models, relations);
  return <div className="ontology-path-builder">
    {path.length > 0 && <ol>
      {path.map((item, index) => <li key={index}>
        <span>{item.label}</span>
        <Button type="link" size="small" onClick={() => onChange(steps.slice(0, index))}>
          {index + 1 === steps.length ? '移除' : '从此步重选'}
        </Button>
      </li>)}
    </ol>}
    {!valid && <Typography.Text type="warning">原路径已变化，请重新选择。
      <Button type="link" size="small" onClick={() => onChange([])}>清空路径</Button>
    </Typography.Text>}
    {valid && steps.length < 12 && (options.length
      ? <Select showSearch aria-label="添加关系" placeholder={steps.length ? '继续添加关系' : '选择关系和方向'}
        value={null} options={options} optionFilterProp="label" onChange={(_, option) => {
          if (option && !Array.isArray(option)) onChange([...steps, option.step]);
        }} />
      : <Typography.Text type="secondary">{steps.length ? '已到达路径终点。' : '当前类型没有可查询的已发布关系。'}</Typography.Text>)}
  </div>;
}

const operators = { eq: '等于', contains: '包含', gte: '不小于', lte: '不大于' } as const;

export function ObjectSetQuery({ model, models, onRun }: {
  model: RuntimeObjectType;
  models: RuntimeObjectType[];
  onRun: (steps?: RelationStep[], filters?: RelationshipFilter[]) => void;
}) {
  const { items, error, reload } = usePublishedRelations();
  const [steps, setSteps] = useState<RelationStep[]>([]);
  const [selected, setSelected] = useState<string>();
  const [filter, setFilter] = useState<RelationshipFilter>({ field: '', operator: 'contains', value: '' });
  const { code, valid } = resolveSteps(model.code, steps, models, items ?? []);
  const target = models.find(item => item.code === code);
  const fields = target?.fields.filter(field => field.status === 'published') ?? [];
  const kind = fields.find(field => (field.code || field.name) === filter.field)?.type;
  const allowed = ['integer', 'int', 'number', 'decimal', 'float', 'date', 'datetime'].includes(kind ?? '')
    ? ['eq', 'gte', 'lte'] : kind === 'boolean' ? ['eq'] : ['eq', 'contains'];
  function changePath(next: RelationStep[], name?: string) {
    setSteps(next);
    setSelected(name);
    setFilter({ field: '', operator: 'contains', value: '' });
    onRun();
  }
  function changeFilter(next: RelationshipFilter) {
    setFilter(next);
    onRun();
  }
  if (error) return <Typography.Text type="danger">{error}<Button onClick={reload}>重试</Button></Typography.Text>;
  return <div className="ontology-controls">
    {!!model.object_sets?.length && <Select aria-label="已保存对象集" placeholder="选择已保存的对象集" allowClear
      options={model.object_sets.map(item => ({ label: item.name, value: item.name }))} value={selected}
      onChange={value => changePath(model.object_sets?.find(item => item.name === value)?.steps ?? [], value)} />}
    {items && <ObjectSetPath {...{ model, models, relations: items, steps }} onChange={next => changePath(next)} />}
    {valid && steps.length > 0 && <div>
      <span className="ontology-control-label">筛选{target?.name}（选填）</span>
      <Space.Compact block className="ontology-filter">
        <Select aria-label="筛选属性" value={filter.field} onChange={field => changeFilter({ ...filter, field, operator: 'eq' })}
          options={[{ label: '对象标识', value: '' }, ...fields.map(f => ({ label: f.label || f.name, value: f.code || f.name }))]} />
        <Select aria-label="筛选条件" value={filter.operator} onChange={operator => changeFilter({ ...filter, operator })}
          options={Object.entries(operators).filter(([value]) => allowed.includes(value)).map(([value, label]) => ({ value, label }))} />
        <Input maxLength={500} aria-label="筛选值" placeholder="输入筛选值" value={filter.value}
          onChange={e => changeFilter({ ...filter, value: e.target.value })} />
      </Space.Compact>
    </div>}
    <Button type="primary" className="ontology-run" loading={!items} disabled={!steps.length || !valid}
      onClick={() => onRun(steps, filter.value.trim() ? [filter] : [])}>查询关联对象</Button>
  </div>;
}
