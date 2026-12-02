import { Alert, Form, Modal, Select } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import {
  addObjectRecordLink, listObjectRecords, loadRelationTypes, objectRuntimeError, objectTypeId,
  type RuntimeObjectType, type RuntimeRelationType,
} from '../../services/objectRuntime';
import type { RelationshipNode } from './relationshipGraph';

export default function RelationshipLinkEditor({ node, models, onClose, onSaved }: {
  node: RelationshipNode;
  models: RuntimeObjectType[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const [relations, setRelations] = useState<RuntimeRelationType[]>();
  const [optionId, setOptionId] = useState<string>();
  const [targetKey, setTargetKey] = useState<string>();
  const [query, setQuery] = useState('');
  const [result, setResult] = useState<{ optionId: string; query: string; keys: string[] }>();
  const [catalogError, setCatalogError] = useState('');
  const [searchError, setSearchError] = useState('');
  const [saveError, setSaveError] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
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
    return (relations ?? []).flatMap(relation => {
      const source = types.get(relation.source_object_code ?? relation.source);
      const target = types.get(relation.target_object_code ?? relation.target);
      const relationId = objectTypeId(relation);
      if (!source || !target || !Number.isSafeInteger(relationId) || relationId <= 0) return [];
      return [true, false].flatMap(outgoing => {
        const [anchor, other] = outgoing ? [source, target] : [target, source];
        if (objectTypeId(anchor) !== node.typeId) return [];
        return [{
          value: `${relationId}:${outgoing}`, relationId, outgoing, other,
          label: `${relation.label} · ${outgoing ? `指向 ${other.name}` : `来自 ${other.name}`}`,
        }];
      });
    });
  }, [models, node.typeId, relations]);
  const selected = options.find(option => option.value === optionId);

  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      listObjectRecords(objectTypeId(selected.other), { q: query.trim() || undefined, page: 1, page_size: 30 }, controller.signal)
        .then(({ data }) => {
          if (!controller.signal.aborted) setResult({ optionId: selected.value, query, keys: data.data.items.map(record => record.key) });
        }).catch(error => {
          if (!controller.signal.aborted) setSearchError(objectRuntimeError(error, '无法读取可关联的记录。'));
        });
    }, query ? 250 : 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [query, selected]);

  const keys = result && result.optionId === optionId && result.query === query ? result.keys : [];
  const recordOptions = [...new Set(targetKey ? [targetKey, ...keys] : keys)].map(key => ({ value: key, label: key }));

  async function save() {
    if (!selected || !targetKey || saving) return;
    setSaveError('');
    setSaving(true);
    try {
      await addObjectRecordLink({
        relation_id: selected.relationId,
        source_key: selected.outgoing ? node.key : targetKey,
        target_key: selected.outgoing ? targetKey : node.key,
      });
      onSaved();
    } catch (error) {
      setSaveError(objectRuntimeError(error, '建立记录关联失败。'));
    } finally {
      setSaving(false);
    }
  }

  return <Modal
    title="建立记录关联" open onCancel={onClose} onOk={() => void save()}
    okText="建立关联" cancelText="取消" confirmLoading={saving}
    okButtonProps={{ disabled: !selected || !targetKey }} cancelButtonProps={{ disabled: saving }}
    closable={!saving} keyboard={!saving} maskClosable={!saving}
  >
    <Form layout="vertical" disabled={saving}>
      <Form.Item label="当前记录"><span>{node.typeName} · {node.key}</span></Form.Item>
      {catalogError && <Alert type="error" showIcon message={catalogError} />}
      <Form.Item label="关系类型" htmlFor="record-link-relation" required>
        <Select id="record-link-relation" value={optionId} options={options} showSearch optionFilterProp="label"
          loading={!relations && !catalogError} placeholder="选择已发布的关系"
          notFoundContent={relations ? '当前对象暂无可用关系' : undefined}
          onChange={value => { setOptionId(value); setQuery(''); setTargetKey(undefined); setSearchError(''); }} />
      </Form.Item>
      <Form.Item label={selected ? `${selected.other.name}记录` : '关联记录'} htmlFor="record-link-target" required
        validateStatus={searchError ? 'error' : undefined} help={searchError || undefined}>
        <Select id="record-link-target" value={targetKey} options={recordOptions} showSearch filterOption={false}
          searchValue={query} onSearch={value => { setQuery(value); setSearchError(''); }}
          onChange={value => { setTargetKey(value); setQuery(''); }} disabled={!selected || saving}
          loading={Boolean(selected && !searchError && (result?.optionId !== optionId || result?.query !== query))}
          placeholder="搜索对象标识" notFoundContent="没有匹配的记录" />
      </Form.Item>
      {saveError && <Alert type="error" showIcon message={saveError} />}
    </Form>
  </Modal>;
}
