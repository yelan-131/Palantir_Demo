import ShortFormDrawer from '@/components/ShortFormDrawer';
import { Alert, DatePicker, Form, Input, Select } from 'antd';
import { useMemo, useState } from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import {
  addObjectRecordLink, listObjectRecords, loadRelationTypes, objectRuntimeError, objectTypeId,
  type RuntimeObjectType, type RuntimeRelationType,
} from '../../services/objectRuntime';
import type { RelationshipNode } from './relationshipGraph';
import { proposeLink, type LinkProof } from '../../services/ontologyOperations';

export default function RelationshipLinkEditor({ node, models, other, proposal, onClose, onSaved }: {
  node: RelationshipNode;
  other?: RelationshipNode;
  proposal: boolean;
  models: RuntimeObjectType[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const [relations, setRelations] = useState<RuntimeRelationType[]>();
  const [optionId, setOptionId] = useState<string>();
  const [targetKey, setTargetKey] = useState<string | undefined>(other?.key);
  const [targetRef, setTargetRef] = useState<string | undefined>(other?.instanceId);
  const [proof, setProof] = useState<LinkProof>({});
  const [query, setQuery] = useState('');
  const [result, setResult] = useState<{ optionId: string; query: string; records: { key: string; instance_id: string }[] }>();
  const [catalogError, setCatalogError] = useState('');
  const [searchError, setSearchError] = useState('');
  const [saveError, setSaveError] = useState('');
  const [open, setOpen] = useState(true);
  const [saving, setSaving] = useState(false);

  useRequestEffect(() => {
    const controller = new AbortController();
    loadRelationTypes(controller.signal).then(({ data }) => {
      if (!controller.signal.aborted) setRelations(data.data);
    }).catch(error => {
      if (!controller.signal.aborted) setCatalogError(objectRuntimeError(error, '无法读取已发布的关系。'));
    });
    return () => controller.abort();
  }, []);

  const options = useMemo(() => {
    const types = new Map(models.map(model => [model.code, model]));
    return (relations ?? []).filter(relation => relation.status === 'published').flatMap(relation => {
      const source = types.get(relation.source_object_code ?? relation.source);
      const target = types.get(relation.target_object_code ?? relation.target);
      const relationId = objectTypeId(relation);
      if (!source || !target || !Number.isSafeInteger(relationId) || relationId <= 0) return [];
      return [true, false].flatMap(outgoing => {
        const [anchor, opposite] = outgoing ? [source, target] : [target, source];
        if (objectTypeId(anchor) !== node.typeId || (other && objectTypeId(opposite) !== other.typeId)) return [];
        return [{
          value: `${relationId}:${outgoing}`, relationId, outgoing, other: opposite,
          label: `${relation.label} · ${outgoing ? `指向 ${opposite.name}` : `来自 ${opposite.name}`}`,
        }];
      });
    });
  }, [models, node.typeId, other, relations]);
  const selected = options.find(option => option.value === optionId);

  useRequestEffect(() => {
    if (!selected || other) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      listObjectRecords(objectTypeId(selected.other), { q: query.trim() || undefined, page: 1, page_size: 30 }, controller.signal)
        .then(({ data }) => {
          if (!controller.signal.aborted) setResult({ optionId: selected.value, query, records: data.data.items });
        }).catch(error => {
          if (!controller.signal.aborted) setSearchError(objectRuntimeError(error, '无法读取可关联的记录。'));
        });
    }, query ? 250 : 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [query, selected, other]);

  const rows = result && result.optionId === optionId && result.query === query ? result.records : [];
  const keys = rows.map(item => item.key);
  const recordOptions = [...new Set(targetKey ? [targetKey, ...keys] : keys)].map(key => ({ value: key, label: key }));

  async function save() {
    if (!selected || !targetKey || !targetRef || !node.instanceId || saving) return;
    setSaveError('');
    setSaving(true);
    try {
      const endpoints = {
        relation_id: selected.relationId,
        source_instance_id: selected.outgoing ? node.instanceId : targetRef,
        target_instance_id: selected.outgoing ? targetRef : node.instanceId,
      };
      if (proposal) {
        await proposeLink({ ...endpoints, ...proof, evidence: proof.evidence?.trim() || '' });
      } else {
        await addObjectRecordLink({
          ...endpoints, ...proof,
          source_key: selected.outgoing ? node.key : targetKey,
          target_key: selected.outgoing ? targetKey : node.key,
        });
      }
      onSaved();
    } catch (error) {
      setSaveError(objectRuntimeError(error, '未能保存关联，请核对关系两端和日期。'));
    } finally {
      setSaving(false);
    }
  }

  return <ShortFormDrawer
    title={proposal ? '建议记录关联' : '建立记录关联'} open={open} onClose={() => setOpen(false)} afterClose={onClose}
    dirty={Boolean(optionId || targetKey !== other?.key || proof.valid_from || proof.valid_until || proof.evidence)}
    busy={saving} onSubmit={() => void save()} submitText={proposal ? '提交审核' : '建立关联'}
    disabled={!selected || !targetKey || !targetRef || !node.instanceId || (proposal && !proof.evidence?.trim())
      || Boolean(proof.valid_from && proof.valid_until && proof.valid_until < proof.valid_from)}
  >
    <Form layout="vertical" disabled={saving}>
      <Form.Item label="当前记录"><span>{node.typeName} · {node.key}</span></Form.Item>
      {catalogError && <Alert type="error" showIcon message={catalogError} />}
      {relations && !options.length && <Alert type="info" showIcon message="两端尚无可用的关系类型，请先在模型设计中发布关系。" />}
      <Form.Item label="关系类型" htmlFor="record-link-relation" required>
        <Select id="record-link-relation" value={optionId} options={options} showSearch optionFilterProp="label"
          loading={!relations && !catalogError} placeholder="选择已发布的关系"
          notFoundContent={relations ? '当前对象暂无可用关系' : undefined}
          onChange={value => { setOptionId(value); setQuery(''); setTargetKey(other?.key); setTargetRef(other?.instanceId); setSearchError(''); }} />
      </Form.Item>
      <Form.Item label={selected ? `${selected.other.name}记录` : '关联记录'} htmlFor="record-link-target" required
        validateStatus={searchError ? 'error' : undefined} help={searchError || undefined}>
        <Select id="record-link-target" value={targetKey} options={recordOptions} showSearch filterOption={false}
          searchValue={query} onSearch={value => { setQuery(value); setSearchError(''); }}
          onChange={value => { setTargetKey(value); setTargetRef(rows.find(item => item.key === value)?.instance_id); setQuery(''); }}
          disabled={!!other || !selected || saving}
          loading={Boolean(!other && selected && !searchError && (result?.optionId !== optionId || result?.query !== query))}
          placeholder="搜索对象标识" notFoundContent="没有匹配的记录" />
      </Form.Item>
      <Form.Item label="有效期" extra="含起止两天，留空表示该端不限。">
        <DatePicker.RangePicker allowEmpty={[true, true]} aria-label="关联有效期"
          onChange={(_, dates) => setProof(prev => ({ ...prev, valid_from: dates[0] || undefined, valid_until: dates[1] || undefined }))} />
      </Form.Item>
      <Form.Item label="关联依据" required={proposal} extra={proposal ? '管理员审核通过后，关联才会进入查询和追溯。' : undefined}>
        <Input.TextArea aria-label="关联依据" value={proof.evidence} maxLength={500} rows={2}
          onChange={event => setProof({ ...proof, evidence: event.target.value })} />
      </Form.Item>
      {saveError && <Alert type="error" showIcon message={saveError} />}
    </Form>
  </ShortFormDrawer>;
}
