import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { Alert, Button, Input, Select, Skeleton } from 'antd';
import { Network, Plus, Search, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Icon } from '../../components/Icon';
import { StateBlock } from '../../components/StateBlock';
import {
  loadObjectTypes, loadRelationTypes, objectRuntimeError, objectTypeId,
  type RelationshipFilter, type RuntimeObjectType, type RuntimeRelationType,
} from '../../services/objectRuntime';
import { loadTypeRelationshipQuery, type TypeRelationshipQueryResult } from './relationshipGraph';
import RelationshipTypeResults from './RelationshipTypeResults';
import './relationshipTypeExplorer.css';

type FilterRow = RelationshipFilter & { id: number };
type FilterKind = 'text' | 'number' | 'date' | 'boolean';

const allOperators = {
  eq: { value: 'eq', label: '等于' },
  contains: { value: 'contains', label: '包含' },
  gte: { value: 'gte', label: '大于等于' },
  lte: { value: 'lte', label: '小于等于' },
} as const;
const operatorOptions: Record<FilterKind, { value: RelationshipFilter['operator']; label: string }[]> = {
  text: [allOperators.eq, allOperators.contains],
  number: [allOperators.eq, allOperators.gte, allOperators.lte],
  date: [allOperators.eq, allOperators.gte, allOperators.lte],
  boolean: [allOperators.eq],
};
const depthOptions: { value: 1 | 2; label: string }[] = [
  { value: 1, label: '一层关系' }, { value: 2, label: '两层关系' },
];

function filterKind(type?: string): FilterKind {
  switch (type?.toLowerCase()) {
    case 'integer': case 'int': case 'number': case 'decimal': case 'float': return 'number';
    case 'date': case 'datetime': return 'date';
    case 'boolean': return 'boolean';
    default: return 'text';
  }
}

function availableRelations(
  relations: readonly RuntimeRelationType[], models: readonly RuntimeObjectType[], root: RuntimeObjectType | undefined, depth: 1 | 2,
) {
  if (!root) return [];
  const typeNames = new Map(models.map(model => [model.code, model.name]));
  const available = relations.filter(relation => relation.status === 'published'
    && typeNames.has(relation.source) && typeNames.has(relation.target));
  const allowedEndpoints = new Set([root.code]);
  if (depth === 2) {
    for (const relation of available) {
      if (relation.source === root.code) allowedEndpoints.add(relation.target);
      if (relation.target === root.code) allowedEndpoints.add(relation.source);
    }
  }
  return available.filter(({ source, target }) => allowedEndpoints.has(source) || allowedEndpoints.has(target))
    .map(relation => ({
      value: objectTypeId(relation),
      label: `${relation.label}（${typeNames.get(relation.source)} → ${typeNames.get(relation.target)}）`,
    }));
}

export default function RelationshipTypeExplorer({ isAdmin }: { isAdmin: boolean }) {
  const [catalog, setCatalog] = useState<{ models: RuntimeObjectType[]; relations: RuntimeRelationType[] }>();
  const [catalogError, setCatalogError] = useState('');
  const [catalogRevision, setCatalogRevision] = useState(0);
  const [typeId, setTypeId] = useState<number>();
  const [depth, setDepth] = useState<1 | 2>(1);
  const [relationIds, setRelationIds] = useState<number[]>([]);
  const [filters, setFilters] = useState<FilterRow[]>([]);
  const [conditionError, setConditionError] = useState('');
  const [queryError, setQueryError] = useState('');
  const [running, setRunning] = useState(false);
  const [results, setResults] = useState<{ query: number; result: TypeRelationshipQueryResult }>();
  const nextConditionId = useRef(0);
  const nextQueryId = useRef(0);
  const currentQuery = useRef<AbortController>();

  const model = catalog?.models.find(item => objectTypeId(item) === typeId);
  const fieldOptions = useMemo(() => [
    { value: '', label: '对象标识', kind: 'text' as FilterKind },
    ...(model?.fields.filter(field => field.status === 'published')
      .map(field => ({ value: field.code || field.name, label: field.label || field.name, kind: filterKind(field.type) })) ?? []),
  ], [model]);
  const relationOptions = useMemo(() => catalog
    ? availableRelations(catalog.relations, catalog.models, model, depth) : [], [catalog, model, depth]);

  useRequestEffect(() => {
    const controller = new AbortController();
    Promise.all([loadObjectTypes(controller.signal), loadRelationTypes(controller.signal)]).then(([objects, relations]) => {
      if (controller.signal.aborted) return;
      const models = objects.data.data.filter(item => item.status === 'published'
        && (item.record_bound ?? Boolean(item.record_binding)));
      setCatalog({ models, relations: relations.data.data });
      setTypeId(models[0] ? objectTypeId(models[0]) : undefined);
    }).catch(error => {
      if (!controller.signal.aborted) setCatalogError(objectRuntimeError(error, '无法读取对象与关系。'));
    });
    return () => controller.abort();
  }, [catalogRevision]);

  useEffect(() => () => currentQuery.current?.abort(), []);

  function changeType(value: number) {
    setTypeId(value);
    setFilters([]);
    setRelationIds([]);
    setResults(undefined);
    setConditionError('');
    setQueryError('');
  }

  function changeDepth(value: 1 | 2) {
    setDepth(value);
    const available = new Set(catalog
      ? availableRelations(catalog.relations, catalog.models, model, value).map(option => option.value) : []);
    setRelationIds(ids => ids.filter(id => available.has(id)));
  }

  function changeFilter(id: number, next: Partial<RelationshipFilter>) {
    setConditionError('');
    setFilters(current => current.map(row => row.id === id ? { ...row, ...next } : row));
  }

  async function runQuery(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!model || typeId === undefined || currentQuery.current) return;
    if (filters.some(row => !row.value.trim())) {
      setConditionError('请填写每条查询条件的值。');
      return;
    }

    const controller = new AbortController();
    currentQuery.current = controller;
    const query = ++nextQueryId.current;
    setRunning(true);
    setConditionError('');
    setQueryError('');
    setResults(undefined);
    try {
      const result = await loadTypeRelationshipQuery({
        typeId, typeName: model.name, depth, relationIds,
        filters: filters.map(({ field, operator, value }) => ({ field, operator, value: value.trim() })),
      }, controller.signal);
      if (!controller.signal.aborted) setResults({ query, result });
    } catch (error) {
      if (!controller.signal.aborted) setQueryError(objectRuntimeError(error, '查询对象关系失败。请重试。'));
    } finally {
      if (currentQuery.current === controller) currentQuery.current = undefined;
      if (!controller.signal.aborted) setRunning(false);
    }
  }

  return <div className="relationship-type-explorer">
    <section className="relationship-type-query" aria-labelledby="type-query-heading">
      <header className="relationship-type-section-header">
        <h2 id="type-query-heading">对象关系查询</h2>
        <Link className="relationship-type-record-link" to="?view=graph&objectView=records">
          <Icon icon={Network} /> 记录图
        </Link>
      </header>
      {catalogError ? (
        <Alert type="error" showIcon message={catalogError} action={<Button size="small" onClick={() => {
          setCatalogError(''); setCatalogRevision(revision => revision + 1);
        }}>重试</Button>} />
      ) : !catalog ? (
        <div aria-label="正在读取对象与关系" role="status"><Skeleton active paragraph={{ rows: 1 }} /></div>
      ) : !model ? (
        <StateBlock compact kind="empty" title="暂无可查询的对象" description="发布对象并绑定记录来源后，即可查询它的关系。"
          action={isAdmin && <Link to="?view=ontology">前往模型设计</Link>} />
      ) : (
        <form onSubmit={event => { void runQuery(event); }} className="relationship-type-form">
          <div className="relationship-type-scope">
            <div className="relationship-type-field">
              <label htmlFor="relationship-query-model">起点对象</label>
              <Select id="relationship-query-model" value={typeId} showSearch optionFilterProp="label" disabled={running}
                onChange={changeType} options={catalog.models.map(item => ({ value: objectTypeId(item), label: item.name }))} />
            </div>
            <div className="relationship-type-field">
              <label htmlFor="relationship-query-depth">展开范围</label>
              <Select id="relationship-query-depth" value={depth} disabled={running} onChange={changeDepth} options={depthOptions} />
            </div>
            <div className="relationship-type-field">
              <label htmlFor="relationship-query-relations">关系</label>
              <Select id="relationship-query-relations" mode="multiple" allowClear maxTagCount={2} value={relationIds}
                placeholder={relationOptions.length ? '全部可用关系' : '暂无关联关系'} options={relationOptions}
                optionFilterProp="label" disabled={running || !relationOptions.length} onChange={setRelationIds} />
            </div>
          </div>
          {filters.length > 0 && (
            <div className="relationship-type-filters" aria-label="查询条件">
              <div className="relationship-type-filter-heading">同时满足以下条件</div>
              {filters.map((row, index) => {
                const kind = fieldOptions.find(option => option.value === row.field)?.kind ?? 'text';
                const valueLabel = `条件 ${index + 1} 的值`;
                return (
                  <div className="relationship-type-filter" key={row.id}>
                    <Select aria-label={`条件 ${index + 1} 的属性`} value={row.field} options={fieldOptions} showSearch optionFilterProp="label"
                      disabled={running} onChange={field => changeFilter(row.id, { field, operator: 'eq', value: '' })} />
                    <Select aria-label={`条件 ${index + 1} 的比较方式`} value={row.operator}
                      options={operatorOptions[kind]} disabled={running} onChange={operator => changeFilter(row.id, { operator })} />
                    {kind === 'boolean' ? (
                      <Select aria-label={valueLabel} placeholder="选择值" value={row.value || undefined} disabled={running}
                        options={[{ value: 'true', label: '是' }, { value: 'false', label: '否' }]}
                        onChange={value => changeFilter(row.id, { value })} />
                    ) : (
                      <Input aria-label={valueLabel} value={row.value} disabled={running} maxLength={500}
                        type={kind === 'number' ? 'number' : kind === 'date' ? 'date' : 'text'} step={kind === 'number' ? 'any' : undefined}
                        placeholder={kind === 'number' ? '输入数值' : '输入属性值'}
                        onChange={event => changeFilter(row.id, { value: event.target.value })} />
                    )}
                    <Button type="text" htmlType="button" aria-label={`删除条件 ${index + 1}`} disabled={running} icon={<Icon icon={X} />}
                      onClick={() => {
                        setConditionError('');
                        setFilters(current => current.filter(item => item.id !== row.id));
                      }} />
                  </div>
                );
              })}
            </div>
          )}
          {conditionError && <Alert type="error" showIcon message={conditionError} />}
          <div className="relationship-type-form-actions">
            <Button htmlType="button" icon={<Icon icon={Plus} />} disabled={running || filters.length >= 12}
              onClick={() => {
                const id = ++nextConditionId.current;
                setFilters(current => [...current, { id, field: '', operator: 'eq', value: '' }]);
              }}>添加条件</Button>
            {filters.length === 0 && <span>未添加条件时，从起点对象的可见记录查询。</span>}
            <Button type="primary" htmlType="submit" loading={running} icon={<Icon icon={Search} />}>查询关系</Button>
          </div>
        </form>
      )}
    </section>
    {queryError && <Alert type="error" showIcon message={queryError} />}
    {running && <section className="relationship-type-results-loading" role="status" aria-label="正在查询关系">
      <Skeleton active paragraph={{ rows: 4 }} />
    </section>}
    {results && catalog && <RelationshipTypeResults key={results.query} result={results.result} models={catalog.models} />}
  </div>;
}
