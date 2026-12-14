import { Alert, Button, Input, Pagination, Select, Tag, Typography } from 'antd';
import { useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { StateBlock } from '@/components/StateBlock';
import { formatServerDateTime } from '../../utils/dateTime';
import { objectRuntimeError } from '../../services/objectRuntime';
import {
  completeObjectAction, submitObjectAction, type ActionEvent, type ActionOffer, type AnalysisRequest,
  type MatchResult, type ObjectReference, type SetMember, type TraceResult,
} from '../../services/ontologyOperations';
import { actionNames, draftIsCurrent, draftKey, originNames, recordLink, stateNames, type ActionDraft } from './analysisModel';

export function ObjectLink({ node }: { node: ObjectReference }) {
  return <Link to={recordLink(node)}>{node.key}</Link>;
}

export function Pages<T>({ items, children, size = 8 }: {
  items: T[];
  children: (item: T, index: number) => ReactNode;
  size?: number;
}) {
  const [page, setPage] = useState(1);
  const current = Math.min(page, Math.max(1, Math.ceil(items.length / size)));
  return <>
    {items.slice((current - 1) * size, current * size).map(children)}
    {items.length > size && <Pagination current={current} pageSize={size} total={items.length}
      onChange={setPage} simple showSizeChanger={false} />}
  </>;
}

function PathEvidence({ paths }: { paths: ObjectReference[][] }) {
  if (!paths.length || paths[0].length < 2) return null;
  return <details className="ontology-evidence">
    <summary>查看 {paths.length} 条证据路径</summary>
    <Pages items={paths} size={3}>{(path, index) => <ol key={index}>
      {path.map(({ via, ...node }, i) => <li key={i}>
        {via && <span className="ontology-caption">
          {via.direction === 'incoming' && '反向 · '}{via.name} · {originNames[via.origin]}
          {(via.valid_from || via.valid_until) && ' · ' + (via.valid_from || '不限') + ' 至 ' + (via.valid_until || '不限')}
        </span>}
        <span>{node.object_name}　<ObjectLink node={node} /></span>
      </li>)}
    </ol>}</Pages>
  </details>;
}

export function MemberList({ items }: { items: SetMember[] }) {
  if (!items.length) return <StateBlock kind="no-match" compact title="未找到符合条件的可见对象" />;
  return <Pages items={items}>{item => <section key={item.instance_id} className="ontology-result-row">
    <div><ObjectLink node={item} />{item.label !== item.key && '　' + item.label}</div>
    <PathEvidence paths={item.paths} />
  </section>}</Pages>;
}

const progressNames = { pending: '审批中', approved: '待反馈', rejected: '已驳回', cancelled: '已撤销', completed: '已反馈' };

// The drawer outlives individual result rows, page changes and analysis refreshes.
export function useActionDrafts() {
  const [entries, setEntries] = useState<Map<string, ActionDraft>>(new Map());
  const [saving, setSaving] = useState<string>();
  const lock = useRef(false);
  function update(key: string, draft?: ActionDraft) {
    setEntries(current => {
      const next = new Map(current);
      if (draft) next.set(key, draft);
      else next.delete(key);
      return next;
    });
  }
  async function save(key: string, draft: ActionDraft, submit: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true;
    setSaving(key);
    update(key, { ...draft, error: undefined });
    try {
      await submit();
      update(key);
    } catch (err) {
      update(key, { ...draft, error: objectRuntimeError(err, '未能保存。请刷新分析并核对申请状态。') });
    } finally {
      setSaving(undefined);
      lock.current = false;
    }
  }
  const dirty = Array.from(entries.values()).some(draft => draft.note.trim().length > 0);
  return { entries, update, save, saving, dirty };
}

export interface ActionContext {
  request: AnalysisRequest;
  onSaved: (message: string) => void;
  drafts: ReturnType<typeof useActionDrafts>;
}

function ActionPanel({ offer, context }: { offer?: ActionOffer; context: ActionContext }) {
  if (!offer) return null;
  const { drafts } = context;
  const key = draftKey(context.request, offer);
  const draft = drafts.entries.get(key);
  const editing = draft?.mode;
  const current = draft && draftIsCurrent(draft, offer);
  const busy = !!drafts.saving;
  const { token, target, kind, reason, history } = offer;
  const completing = typeof editing === 'number';
  const name = actionNames[kind];
  function changeMode(mode?: 'submit' | number) {
    drafts.update(key, mode === undefined ? undefined : { mode, note: '', token });
  }
  function save() {
    const note = draft?.note.trim();
    if (!draft || !current || !note || busy) return;
    return drafts.save(key, draft, async () => {
      if (typeof editing === 'number') {
        await completeObjectAction(editing, note);
        context.onSaved('已登记处理结果。');
      } else if (token) {
        const { data } = await submitObjectAction(context.request, target.instance_id, token, note);
        context.onSaved(name + '申请 #' + data.data.id + ' 已进入审批待办。');
      }
    });
  }
  function historyEntry(event: ActionEvent) {
    const link = '/workflow?' + new URLSearchParams({ instance_id: String(event.id), tab: event.view ?? 'initiated' });
    return <li key={event.id}>
      <div className="ontology-inline">
        {event.participant ? <Link to={link}>{actionNames[event.kind]} #{event.id}</Link>
          : <span>{actionNames[event.kind]} #{event.id}</span>}
        <span>{progressNames[event.status]}</span>
        <span className="ontology-caption">{formatServerDateTime(event.created_at, '—')}</span>
        {event.can_complete && !draft && <Button size="small" disabled={busy} onClick={() => changeMode(event.id)}>登记处理结果</Button>}
      </div>
      {event.outcome && <p>{event.outcome}</p>}
    </li>;
  }
  return <div className="ontology-action">
    {history.length > 0 && <div>
      <ul>{historyEntry(history[0])}</ul>
      {history.length > 1 && <details><summary>较早的申请</summary><ul>{history.slice(1).map(historyEntry)}</ul></details>}
    </div>}
    {!draft ? token
      ? <Button type="primary" disabled={busy} onClick={() => changeMode('submit')}>申请{name}</Button>
      : reason && !['approved', 'pending'].includes(history[0]?.status) && <span className="ontology-caption">{reason}</span>
      : <div className="ontology-controls">
        <label>
          <span className="ontology-control-label">{completing ? '处理结果' : '申请理由'} · {target.key}</span>
          <Input.TextArea value={draft.note} onChange={e => drafts.update(key, { ...draft, note: e.target.value })} disabled={busy} autoFocus
            rows={3} maxLength={completing ? 1000 : 500} showCount />
        </label>
        <p className="ontology-caption">{completing ? '反馈会保存到本次申请记录。' : '提交后由另一位有权限的用户审批。审批结果不改写源表。'}</p>
        {!current && <Alert type="warning" showIcon message={reason || '申请依据或权限已变化，请核对后重新操作。'}
          description={!completing && token && <Button disabled={busy} onClick={() => drafts.update(key, { ...draft, error: undefined, token })}>
            已核对新依据，保留理由
          </Button>} />}
        {draft.error && <Alert type="error" message={draft.error} showIcon />}
        <div className="ontology-inline">
          <Button type="primary" disabled={!current || !draft.note.trim() || (busy && drafts.saving !== key)}
            loading={drafts.saving === key} onClick={save}>{completing ? '保存反馈' : '提交审批'}</Button>
          <Button disabled={busy} onClick={() => changeMode()}>取消</Button>
        </div>
      </div>}
  </div>;
}

export function TraceResults({ result, context }: { result: TraceResult; context: ActionContext }) {
  const [scope, setScope] = useState('all');
  const matches = result.items.filter(item => scope === 'all' || item.state === scope);
  return <>
    <section className="ontology-summary">
      <div className="ontology-inline">
        <h3>{result.items.length ? '在役产品 ' + result.counts.active + ' 台' : '尚未确认受影响产品'}</h3>
        {result.as_of !== result.today && <Tag color="processing">日期推演</Tag>}
      </div>
      <p>可见产品共 {result.total} 台，已退役 {result.counts.retired} 台，未投运 {result.counts.not_started} 台，待核对 {result.counts.unknown} 台。</p>
      <p className="ontology-caption">按已知投运和退役日期判断在役状态。追溯结果仅说明存在用料关联，不能据此认定产品有缺陷。</p>
    </section>
    {result.items.length > 0 && <section>
      <div className="ontology-subhead">
        <h4>产品实例</h4>
        <Select aria-label="按在役状态筛选" value={scope} onChange={setScope} options={[
          { value: 'all', label: '全部状态' }, ...Object.entries(stateNames).map(([value, label]) => ({ value, label })),
        ]} />
      </div>
      {!matches.length && <StateBlock kind="no-match" compact title="此状态下没有可见产品" />}
      <Pages items={matches} key={scope}>{item => <article className="ontology-result-row" key={item.instance_id}>
        <div className="ontology-inline">
          <ObjectLink node={item} /><Tag color={item.state === 'active' ? 'success' : item.state === 'unknown' ? 'warning' : undefined}>
            {stateNames[item.state]}</Tag>
        </div>
        <p className="ontology-caption">投运 {item.commissioned_on ?? '待核对'}
          {item.retired_on && '　退役 ' + item.retired_on + '　'}
          {item.retirement && <ObjectLink node={item.retirement} />}</p>
        <PathEvidence paths={item.paths} />
        <ActionPanel offer={result.actions.find(action => action.target.instance_id === item.instance_id)} context={context} />
      </article>}</Pages>
    </section>}
    <section className="ontology-other">
      {([['生产批次', result.batches], ['生产工单', result.orders], ['销售订单', result.sales_orders]] as const)
        .map(([label, rows]) => rows.length > 0 && <details key={label}>
          <summary>{label}（{rows.length}）</summary>
          <MemberList items={rows} />
        </details>)}
      {!!result.customers.length && <details><summary>交付客户（{result.customers.length}）</summary>
        <Pages items={result.customers}>{customer => <div className="ontology-result-row" key={customer.name}>
          {customer.name}<PathEvidence paths={customer.paths} />
        </div>}</Pages>
      </details>}
    </section>
  </>;
}

const checkLabels = { pass: '通过', pending: '待核对', fail: '不通过' };
const resultLabels = { candidate: '满足五项条件', pending: '资料待核对', rejected: '不满足适配条件' };

export function MatchResults({ result, context }: { result: MatchResult; context: ActionContext }) {
  if (!result.fit) return null;
  return <>
    <section className="ontology-summary">
      <h3>{resultLabels[result.status]}</h3>
      <p className="ontology-caption">{result.substitution ? '正在核对备选材料，原配套保持不变。' : '当前核对原配套材料。'}结论供工程评审使用。</p>
      <dl>
        {([['工艺配套', result.fit], ['产品规格', result.product_spec], ['工艺版本', result.process_version],
          ['原材料', result.material_grade], ['备选材料', result.substitution ? result.material : undefined],
          ['依据试验', result.selected_trial]] as const).map(([title, node]) => node && <div key={title}>
            <dt>{title}</dt><dd><ObjectLink node={node} />{node.label !== node.key && '　' + node.label}</dd>
          </div>)}
      </dl>
    </section>
    {result.checks.length > 0 && <section>
      <div className="ontology-subhead"><h4>核对依据</h4><Typography.Text type="secondary">同牌号试验 {result.trial_count} 条</Typography.Text></div>
      {result.checks.map(check => <div key={check.code} className="ontology-check">
        <Tag color={check.status === 'pass' ? 'success' : check.status === 'pending' ? 'warning' : 'error'}>{checkLabels[check.status]}</Tag>
        <div><strong>{check.label}</strong><p>{check.explanation}</p></div>
      </div>)}
      {!!result.trials?.length && <details className="ontology-evidence">
        <summary>查看同牌号试验</summary>
        <Pages items={result.trials}>{trial => <div key={trial.instance_id}><ObjectLink node={trial} /></div>}</Pages>
        {result.trials.length < (result.trial_count ?? 0) && <p>这里只展示前 {result.trials.length} 条试验。</p>}
      </details>}
    </section>}
    <ActionPanel offer={result.actions[0]} context={context} />
  </>;
}
