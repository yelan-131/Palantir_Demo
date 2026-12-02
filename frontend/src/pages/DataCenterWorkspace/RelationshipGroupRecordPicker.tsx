import { useId } from 'react';
import { Select } from 'antd';
import { relationshipNodeLabel } from './relationshipCardDetails';
import type { RelationshipEdge, RelationshipNode } from './relationshipGraph';
import './relationshipGroupPicker.css';

interface PickerOption {
  value: string;
  label: string;
}

function recordLabel(record: RelationshipNode) {
  const name = relationshipNodeLabel(record);
  return name === record.key ? record.key : `${name} · ${record.key}`;
}

function GroupPicker({ title, countLabel, placeholder, emptyLabel, options, value, onChange, disabled }: {
  title: string;
  countLabel: string;
  placeholder: string;
  emptyLabel: string;
  options: readonly PickerOption[];
  value?: string;
  onChange: (id: string) => void;
  disabled?: boolean;
}) {
  const inputId = useId();
  return <div className="relationship-group-picker">
    <div className="relationship-group-picker-heading">
      <label htmlFor={inputId} title={title}>{title}</label>
      <span>{countLabel}</span>
    </div>
    <Select<string, PickerOption> id={inputId} aria-label={`${title}，${placeholder}`}
      value={options.some(option => option.value === value) ? value : undefined}
      onChange={onChange} options={[...options]} disabled={disabled || options.length === 0}
      showSearch optionFilterProp="label" placeholder={options.length ? placeholder : emptyLabel}
      notFoundContent="未找到匹配项" />
  </div>;
}

export default function RelationshipGroupRecordPicker({ group, selectedRecordId, onSelectRecord, disabled }: {
  group: { name: string; records: readonly RelationshipNode[] };
  selectedRecordId?: string;
  onSelectRecord: (id: string) => void;
  disabled?: boolean;
}) {
  return <GroupPicker title={group.name} countLabel={`${group.records.length} 条记录`}
    placeholder="选择记录" emptyLabel="暂无记录" disabled={disabled} value={selectedRecordId} onChange={onSelectRecord}
    options={group.records.map(record => ({ value: record.id, label: recordLabel(record) }))} />;
}

export function RelationshipGroupEdgePicker({ group, nodes, selectedEdgeId, onSelectEdge, disabled }: {
  group: { name: string; records: readonly RelationshipEdge[]; source: { name: string }; target: { name: string } };
  nodes: ReadonlyMap<string, RelationshipNode>;
  selectedEdgeId?: string;
  onSelectEdge: (id: string) => void;
  disabled?: boolean;
}) {
  const options = group.records.flatMap(edge => {
    const source = nodes.get(edge.source);
    const target = nodes.get(edge.target);
    if (!source || !target) return [];
    const arrow = edge.symmetric ? '↔' : '→';
    return [{ value: edge.id, label: `${recordLabel(source)} ${arrow} ${recordLabel(target)}` }];
  });
  return <GroupPicker title={group.name} countLabel={`${options.length} 条关联`}
    placeholder="选择关联明细" emptyLabel="暂无关联明细" disabled={disabled} value={selectedEdgeId} onChange={onSelectEdge}
    options={options} />;
}
