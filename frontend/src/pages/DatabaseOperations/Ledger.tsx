import { useEffect, useRef, useState } from 'react';
import { Select, Table, Tabs } from 'antd';
import { StateBlock } from '@/components/StateBlock';
import { bytes, format, kinds, outcomes, problem, tiers, time, type Overview, type Tier } from './model';

export default function Ledger({ data, showIssues }: { data: Overview; showIssues: number }) {
  const [tab, setTab] = useState('months');
  const [filter, setFilter] = useState('all');
  const section = useRef<HTMLElement>(null);
  useEffect(() => {
    if (showIssues) {
      setFilter('problem');
      setTab('months');
      section.current?.focus();
      section.current?.scrollIntoView({ block: 'nearest' });
    }
  }, [showIssues]);
  const { inventory, control } = data;
  const receipts = control.worker?.months ?? {};
  const source = new Map(inventory.months.map(item => [item.month, item]));
  const months = [...new Set([...source.keys(), ...Object.keys(receipts)])].sort().reverse();
  const rows = months.map(month => ({ month, item: source.get(month), receipt: receipts[month] }))
    .filter(row => filter === 'all' || (filter === 'problem' ? problem(row.receipt) : row.item?.tier === filter));
  const history = (Object.keys(kinds) as Array<keyof typeof kinds>).map(kind =>
    ({ kind, values: inventory.history.totals[kind] }));
  const max = inventory.months.reduce((value, row) => Math.max(value, row.body_bytes), 1);
  return <section ref={section} tabIndex={-1} className="ops-ledger" aria-label="分月与版本明细">
    <div className="ops-ledger-head">
      <Tabs activeKey={tab} onChange={setTab} items={[
        { key: 'months', label: '审计月份' }, { key: 'history', label: '历史版本' },
      ]} />
      {tab === 'months' && <Select aria-label="筛选月份" value={filter} onChange={setFilter}
        options={[{ value: 'all', label: '全部月份' },
          ...Object.keys(tiers).map(value => ({ value, label: tiers[value as Tier] })),
          { value: 'problem', label: '处理异常' }]} />}
    </div>
    {tab === 'months' ? <>
      <Table rowKey="month" size="small" key={filter} dataSource={rows} scroll={{ x: 990 }}
        locale={{ emptyText: <StateBlock compact kind={months.length ? 'no-match' : 'empty'}
          title={months.length ? '没有符合条件的月份' : '暂无可归月的审计事件'}
          action={months.length ? <ButtonReset onClick={() => setFilter('all')} /> : undefined} /> }}
        pagination={{ hideOnSinglePage: true, pageSize: 8, showSizeChanger: false, showTotal: n => '共 ' + n + ' 个月' }}
        columns={[
          { title: '主事件月份', dataIndex: 'month', width: 112, sorter: (a, b) => a.month.localeCompare(b.month) },
          { title: '数据分层', width: 105, render: (_, row) => row.item
            ? <span className="ops-tier"><i data-tier={row.item.tier} />{tiers[row.item.tier]}</span> : '源月缺失' },
          { title: '主事件', align: 'right', render: (_, r) => r.item ? format(r.item.roots) : '—' },
          { title: '明细', align: 'right', render: (_, r) => r.item ? format(r.item.details) : '—' },
          { title: '在线正文', align: 'right', width: 148, sorter: (a, b) => (a.item?.body_bytes ?? 0) - (b.item?.body_bytes ?? 0),
            render: (_, r) => r.item ? <span className="ops-size"><span><i style={{ width: r.item.body_bytes / max * 100 + '%' }} /></span>{bytes(r.item.body_bytes)}</span> : '—' },
          { title: '冷副本', align: 'right', render: (_, r) => r.receipt ? r.receipt.copies + ' 份' : '—' },
          { title: '副本占用', align: 'right', render: (_, r) => r.receipt ? bytes(r.receipt.bytes) : '—' },
          { title: '最近结果', render: (_, r) => r.receipt
            ? <span className={problem(r.receipt) ? 'ops-danger' : ''}>
                {r.receipt.invalid ? r.receipt.invalid + ' 份异常' : outcomes[r.receipt.outcome]}</span> : '—' },
          { title: '检查时间', width: 165, render: (_, r) => time(r.receipt?.checked_at) },
        ]} />
      <p className="ops-note">按主事件月份归类，包含跨月明细。冷副本保留所有已登记版本，在线原文继续保留。</p>
    </> : <>
      <Table rowKey="kind" dataSource={history} pagination={false} size="small" scroll={{ x: 700 }} columns={[
        { title: '版本类型', render: (_, r) => kinds[r.kind] },
        ...Object.entries({ versions: '全部版本', protected_versions: '受保护', hot_versions: '热数据',
          cold_versions: '冷数据', review_versions: '到期复核', body_bytes: '正文容量' })
          .map(([key, title]) => ({ title, align: 'right' as const, render: (_: unknown, r: typeof history[number]) =>
            key === 'body_bytes' ? bytes(r.values[key]) : format(r.values[key]) })),
      ]} />
      <p className="ops-note">当前版本、实例引用、冻结及异常版本优先保护。此处仅做统计，配置和快照始终保留在原表。</p>
    </>}
  </section>;
}

function ButtonReset({ onClick }: { onClick: () => void }) {
  return <button type="button" className="ops-link" onClick={onClick}>查看全部月份</button>;
}
