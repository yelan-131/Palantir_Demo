import { useMemo, useState } from 'react';
import { Alert, Pagination, Select } from 'antd';
import { ArrowRight } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Icon } from '../../components/Icon';
import { StateBlock } from '../../components/StateBlock';
import { objectTypeId, type RuntimeObjectType } from '../../services/objectRuntime';
import RelationshipTypeCanvas, {
  groupRelationshipGraph, type RelationshipRelationGroup, type RelationshipTypeGroup,
} from './RelationshipTypeCanvas';
import type { RelationshipNode, TypeRelationshipQueryResult } from './relationshipGraph';

type Selection = { kind: 'type'; id: number } | { kind: 'relation'; id: string };
type DetailOption = { label: string; value: string; selection: Selection };

const pageSize = 8;

function recordGraphPath(node: RelationshipNode) {
  return `?${new URLSearchParams({ view: 'graph', objectView: 'records', objectType: String(node.typeId), objectKey: node.key })}`;
}

function fieldLabel(model: RuntimeObjectType | undefined, fieldCode: string) {
  const field = model?.fields.find(field => (field.code || field.name) === fieldCode);
  return field?.label || fieldCode;
}

function recordValues(node: RelationshipNode, model: RuntimeObjectType | undefined) {
  const masked = new Set(node.maskedFields);
  return Object.entries(node.values).filter(([field, value]) => !masked.has(field)
    && model?.fields.find(item => (item.code || item.name) === field)?.list !== false
    && (typeof value === 'boolean' || typeof value === 'number' || typeof value === 'string')
    && String(value).trim() && String(value) !== node.key).slice(0, 3);
}

function RecordRows({ group, model }: { group: RelationshipTypeGroup; model?: RuntimeObjectType }) {
  const [page, setPage] = useState(1);
  return (
    <>
      <div className="relationship-type-detail-meta">{group.records.length} 条记录</div>
      <ul className="relationship-type-records">
        {group.records.slice((page - 1) * pageSize, page * pageSize).map(node => {
          const values = recordValues(node, model);
          return (
            <li key={node.id}>
              <Link to={recordGraphPath(node)}>{node.key}</Link>
              {values.length > 0 && <dl>
                {values.map(([field, value]) => (
                  <div key={field}>
                    <dt>{fieldLabel(model, field)}</dt>
                    <dd>{typeof value === 'boolean' ? (value ? '是' : '否') : String(value)}</dd>
                  </div>
                ))}
              </dl>}
            </li>
          );
        })}
      </ul>
      {group.records.length > pageSize && (
        <Pagination size="small" onChange={setPage} total={group.records.length} pageSize={pageSize} current={page} showSizeChanger={false} />
      )}
    </>
  );
}

function RelationRows(
  { group, nodes, models }: { group: RelationshipRelationGroup; nodes: Map<string, RelationshipNode>; models: Map<number, RuntimeObjectType> },
) {
  const [page, setPage] = useState(1);
  return (
    <>
      <div className="relationship-type-detail-meta">
        <span>{group.source.name}</span><Icon icon={ArrowRight} size={14} /><span>{group.target.name}</span>
        <span className="relationship-type-count">{group.records.length} 条关联</span>
      </div>
      <ul className="relationship-type-records">
        {group.records.slice((page - 1) * pageSize, page * pageSize).map(edge => {
          const source = nodes.get(edge.source);
          const target = nodes.get(edge.target);
          if (!source || !target) return null;
          return (
            <li key={edge.id}>
              <div className="relationship-type-record-pair">
                <Link to={recordGraphPath(source)}>{source.key}</Link>
                <Icon icon={ArrowRight} size={14} />
                <Link to={recordGraphPath(target)}>{target.key}</Link>
              </div>
              {edge.evidence ? <dl>
                <div><dt>{fieldLabel(models.get(source.typeId), edge.evidence.sourceField)}</dt><dd>{edge.evidence.sourceValue}</dd></div>
                <div><dt>{fieldLabel(models.get(target.typeId), edge.evidence.targetField)}</dt><dd>{edge.evidence.targetValue}</dd></div>
              </dl> : <span className="relationship-type-evidence-note">{edge.origin === 'manual' ? '手工建立的关联' : '暂无可见的匹配依据'}</span>}
            </li>
          );
        })}
      </ul>
      {group.records.length > pageSize && (
        <Pagination size="small" onChange={setPage} total={group.records.length} pageSize={pageSize} current={page} showSizeChanger={false} />
      )}
    </>
  );
}

export default function RelationshipTypeResults({ result, models }: { result: TypeRelationshipQueryResult; models: RuntimeObjectType[] }) {
  const groups = useMemo(() => groupRelationshipGraph(result.nodes, result.edges), [result]);
  const modelById = useMemo(() => new Map(models.map(model => [objectTypeId(model), model])), [models]);
  const [selection, setSelection] = useState<Selection | undefined>(groups.types[0] && { kind: 'type', id: groups.types[0].id });

  const selectedType = selection?.kind === 'type' ? groups.types.find(group => group.id === selection.id) : undefined;
  const selectedRelation = selection?.kind === 'relation' ? groups.relations.find(group => group.id === selection.id) : undefined;
  const options: { label: string; options: DetailOption[] }[] = [
    { label: '对象', options: groups.types.map(group => ({
      label: `${group.name} · ${group.records.length} 条记录`, value: JSON.stringify(['type', group.id]),
      selection: { kind: 'type', id: group.id } as const,
    })) },
    { label: '关系', options: groups.relations.map(group => ({
      label: `${group.name} · ${group.source.name} → ${group.target.name} · ${group.records.length} 条关联`,
      value: JSON.stringify(['relation', group.id]),
      selection: { kind: 'relation', id: group.id } as const,
    })) },
  ].filter(group => group.options.length);
  const rootShown = result.nodes.filter(node => node.level === 0).length;
  const notes = [
    result.truncated && '当前仅展示部分结果，可以增加条件后重新查询。',
    result.failedExpansions > 0 && `${result.failedExpansions} 条记录的关联未能读取。`,
    result.unresolvedRelations > 0 && `${result.unresolvedRelations} 组关系没有可展示的匹配记录。`,
  ].filter(Boolean).join(' ');

  return (
    <section className="relationship-type-results" aria-labelledby="type-results-heading">
      <header className="relationship-type-section-header">
        <h2 id="type-results-heading">查询结果</h2>
        <span className="relationship-type-result-count" aria-live="polite">
          起点命中 {result.rootTotal} 条{rootShown < result.rootTotal && `，展示 ${rootShown} 条`}
          {groups.types.length > 0 && ` · ${groups.types.length} 类对象 · ${result.edges.length} 条关联`}
        </span>
      </header>
      {notes && <Alert className="relationship-type-result-notice" type="info" showIcon message={notes} />}
      {groups.types.length === 0 ? (
        <StateBlock compact kind="no-match"
          title={result.rootTotal > 0 ? '暂无可展示的记录' : '没有找到满足条件的记录'}
          description="调整条件后可重新查询。" />
      ) : (
        <div className="relationship-type-board">
          <div className="relationship-type-canvas" aria-label="按类型汇总的对象关系图">
            <RelationshipTypeCanvas types={groups.types} relations={groups.relations}
              selectedTypeId={selectedType?.id} selectedRelationId={selectedRelation?.id}
              onSelectType={id => setSelection({ kind: 'type', id })}
              onSelectRelation={id => setSelection({ kind: 'relation', id })} />
          </div>
          <aside className="relationship-type-inspector" aria-label="查询详情">
            <div className="relationship-type-inspector-header">
              <label htmlFor="relationship-result-selection">查看详情</label>
              <Select id="relationship-result-selection" options={options} showSearch optionFilterProp="label"
                value={selection && JSON.stringify([selection.kind, selection.id])}
                onChange={value => {
                  const option = options.flatMap(group => group.options).find(item => item.value === value);
                  if (option) setSelection(option.selection);
                }} />
            </div>
            <div className="relationship-type-inspector-content">
              {selectedType && <RecordRows key={selectedType.id} group={selectedType} model={modelById.get(selectedType.id)} />}
              {selectedRelation && <RelationRows key={selectedRelation.id} group={selectedRelation} nodes={groups.nodes} models={modelById} />}
            </div>
          </aside>
        </div>
      )}
    </section>
  );
}
