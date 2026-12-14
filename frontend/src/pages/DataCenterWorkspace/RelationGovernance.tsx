import { Alert, Button, Input, Popconfirm, Select, Skeleton, Tag } from 'antd';
import { useState } from 'react';
import { StateBlock } from '@/components/StateBlock';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { deleteObjectRecordLink, objectRuntimeError, objectTypeId, type RuntimeRelationType } from '../../services/objectRuntime';
import {
  decideLink, manualLinks, pendingLinks, setRelationPolicy, type Cardinality, type ManualLink, type PendingLink,
} from '../../services/ontologyOperations';
import { originNames } from './analysisModel';
import { usePublishedRelations } from './ObjectSetPath';
import { useSettingState } from './useSettingsExit';

const cardinalities = [
  { value: 'many_to_many', label: '多对多' },
  { value: 'many_to_one', label: '多对一 · 每个来源至多关联一个目标' },
  { value: 'one_to_many', label: '一对多 · 每个目标至多关联一个来源' },
  { value: 'one_to_one', label: '一对一 · 双方至多各关联一个对象' },
];

function interval(item: { valid_from?: string; valid_until?: string }) {
  return item.valid_from || item.valid_until ? (item.valid_from || '不限') + ' 至 ' + (item.valid_until || '不限') : '长期有效';
}

export function RelationGovernance({ relation, onChange }: {
  relation: RuntimeRelationType; onChange: (value: RuntimeRelationType) => void;
}) {
  const [choice, setChoice] = useState<Cardinality>(relation.cardinality ?? 'many_to_many');
  const [page, setPage] = useState(1);
  const [entries, setEntries] = useState<{ items: ManualLink[]; more: boolean }>();
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(false);
  const id = objectTypeId(relation);
  useSettingState('cardinality', choice !== (relation.cardinality ?? 'many_to_many'), saving);
  useRequestEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setEntries(undefined);
    manualLinks(id, page, controller.signal).then(({ data }) => {
      if (!controller.signal.aborted) setEntries(data.data);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(objectRuntimeError(reason, '无法加载关联清单。'));
    });
    return () => controller.abort();
  }, [page, id, revision, open]);

  async function change(linkId?: number) {
    setSaving(true);
    setError('');
    try {
      if (linkId) {
        await deleteObjectRecordLink(linkId);
        setRevision(n => n + 1);
        onChange(relation);
      } else {
        const { data } = await setRelationPolicy(id, choice);
        onChange(data.data);
      }
    } catch (reason) {
      setError(objectRuntimeError(reason, '保存失败，请刷新后再试。'));
    } finally {
      setSaving(false);
    }
  }

  return <div className="ontology-controls">
    <div className="ontology-subhead"><strong>关系基数</strong><span className="ontology-caption">从来源到目标，按有效期核对</span></div>
    <div className="ontology-set-name">
      <Select aria-label="关系基数" value={choice} options={cardinalities} disabled={saving} onChange={setChoice} />
      <Button onClick={() => change()} loading={saving} disabled={choice === (relation.cardinality ?? 'many_to_many')}>保存基数</Button>
    </div>
    {error && <Alert type="error" showIcon message={error} />}
    <details onToggle={e => setOpen(e.currentTarget.open)}>
      <summary>人工关联清单（含未生效和已过期）</summary>
      {open && !entries && !error && <Skeleton active paragraph={{ rows: 2 }} />}
      {entries && <>
        {!entries.items.length && <StateBlock kind="empty" compact title="本页没有可查看的人工关联" />}
        {entries.items.map(item => <div className="ontology-result-row" key={item.id}>
          <div className="ontology-inline">
            <strong>{item.source_key} 至 {item.target_key}</strong>
            <Tag>{originNames[item.origin]}</Tag>
            <span>{interval(item)} · {item.active ? '生效中' : '当前无效'}</span>
            <Popconfirm title="移除该人工关联？" description="属性匹配产生的关系会保留。"
              okText="移除" cancelText="取消" onConfirm={() => change(item.id)}>
              <Button type="text" danger size="small" disabled={saving}>移除</Button>
            </Popconfirm>
          </div>
          {item.evidence_note && <span>关联依据　{item.evidence_note}</span>}
          {item.review_note && <span>审核意见　{item.review_note}</span>}
        </div>)}
        {(entries.more || page > 1) && <div className="ontology-inline">
          <Button disabled={page <= 1} onClick={() => setPage(n => n - 1)}>上一页</Button>
          <Button disabled={!entries.more} onClick={() => setPage(n => n + 1)}>下一页</Button>
        </div>}
      </>}
    </details>
  </div>;
}

export function LinkReviewQueue({ onChange }: { onChange: () => void }) {
  const { items: relations, error: relationError, reload } = usePublishedRelations();
  const [pending, setPending] = useState<PendingLink[]>();
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [notes, setNotes] = useState<Record<number, string>>({});
  useSettingState('review', Object.values(notes).some(Boolean), saving);
  useRequestEffect(() => {
    const controller = new AbortController();
    setError('');
    setPending(undefined);
    pendingLinks(undefined, controller.signal).then(({ data }) => {
      if (!controller.signal.aborted) setPending(data.data);
    }).catch(reason => {
      if (!controller.signal.aborted) setError(objectRuntimeError(reason, '无法加载待审核建议。'));
    });
    return () => controller.abort();
  }, [revision]);

  async function decide(item: PendingLink, decision: 'approve' | 'reject') {
    setSaving(true);
    setError('');
    try {
      await decideLink(item.id, decision, notes[item.id].trim());
      setNotes(previous => {
        const next = { ...previous };
        delete next[item.id];
        return next;
      });
      setRevision(n => n + 1);
      onChange();
    } catch (reason) {
      setError(objectRuntimeError(reason, '审核失败，请重新核对关联。'));
    } finally {
      setSaving(false);
    }
  }

  return <div className="ontology-controls">
    <div className="ontology-subhead">
      <strong>待审核的关联建议{pending && '（' + pending.length + '）'}</strong>
      <Button disabled={saving} onClick={() => { setRevision(n => n + 1); reload(); }}>刷新建议</Button>
    </div>
    {(error || relationError) && <Alert type="error" showIcon message={error || relationError} />}
    {!pending && !error && <Skeleton active />}
    {pending?.length === 0 && <StateBlock kind="empty" compact title="暂无待审核建议" />}
    {pending?.map(item => <section className="ontology-result-row" key={item.id}>
      <strong>{relations?.find(r => objectTypeId(r) === item.relation_id)?.label ?? '关联建议'} #{item.id}</strong>
      {item.stale ? <Alert type="warning" message="对象或有效期已变化、不可见或已有相同关联，请核对后驳回。" showIcon /> : <>
        <span>{item.source_key} 至 {item.target_key}　{interval(item)}</span>
        <span>关联依据　{item.evidence}</span>
      </>}
      <Input.TextArea aria-label="审核意见" rows={2} maxLength={500} disabled={saving} placeholder="填写审核意见" value={notes[item.id] ?? ''}
        onChange={event => setNotes({ ...notes, [item.id]: event.target.value })} />
      <div className="ontology-inline">
        <Button type="primary" disabled={saving || item.stale || !notes[item.id]?.trim()} onClick={() => decide(item, 'approve')}>确认关联</Button>
        <Button disabled={saving || !notes[item.id]?.trim()} onClick={() => decide(item, 'reject')}>驳回建议</Button>
      </div>
    </section>)}
  </div>;
}
