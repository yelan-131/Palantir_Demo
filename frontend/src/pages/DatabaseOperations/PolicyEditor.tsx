import { useState } from 'react';
import { useEditorExit } from '@/hooks/useEditorExit';
import { Alert, Button, Drawer, Form, InputNumber, Space, Switch, Tag } from 'antd';
import { isCold, tierFor, type Overview, type Policy } from './model';

interface Props {
  data: Overview;
  busy: boolean;
  onClose: () => void;
  onSave: (policy: Policy, revision: string) => Promise<boolean>;
}

function download(data: Overview, value: Policy) {
  const file = { version: 1, tenant_id: data.tenant_id, ...value };
  const url = URL.createObjectURL(new Blob([JSON.stringify(file, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'policy.json';
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function PolicyEditor({ data, busy, onClose, onSave }: Props) {
  const { policy, revision, mode } = data.control;
  const [p, set] = useState<Policy>(() => ({
    hot_months: policy.hot_months, review_after_months: policy.review_after_months,
    batch_months: policy.batch_months, enabled: policy.enabled, hold_months: policy.hold_months,
  }));
  const [month, setMonth] = useState('');
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(true);
  const [initial] = useState(p);
  const close = () => setOpen(false);
  const { requestClose, confirming, discardDialog } = useEditorExit({
    open, busy, dirty: Boolean(month) || JSON.stringify(initial) !== JSON.stringify(p), onDiscard: close,
  });
  const valid = p.hot_months > 0 && p.hot_months < p.review_after_months && p.review_after_months <= 1200
    && p.batch_months > 0 && p.batch_months <= 24 && !month;
  const managed = mode === 'managed' && revision;
  const eligible = data.inventory.months.filter(row => isCold(tierFor(row.month, data.as_of, p))).length;
  const add = () => {
    if (!/^[0-9]{4}-(0[1-9]|1[0-2])$/.test(month) || month.startsWith('0000')) return;
    set({ ...p, hold_months: [...new Set([...p.hold_months, month])].sort() });
    setMonth('');
  };
  const field = (key: 'hot_months' | 'review_after_months' | 'batch_months', label: string, max: number) => (
    <Form.Item label={label} htmlFor={key}>
      <InputNumber id={key} min={1} max={max} precision={0} value={p[key] || null}
        onChange={n => set({ ...p, [key]: n ?? 0 })} />
      <span className="ops-unit">个月</span>
    </Form.Item>
  );
  return <><Drawer open={open} width="min(440px, 100vw)" title={managed ? '编辑保留策略' : '预览保留策略'} onClose={requestClose}
    afterOpenChange={visible => { if (!visible) onClose(); }}
    closable={!busy} maskClosable={!busy && !confirming} keyboard={!busy && !confirming}
    footer={<div className="ops-actions">
      <Button onClick={requestClose} disabled={busy}>取消</Button>
      <Button disabled={!valid || busy} type={managed ? 'default' : 'primary'} onClick={() => download(data, p)}>下载策略</Button>
      {managed && <Button type="primary" loading={busy} disabled={!valid} onClick={async () => {
        const ok = await onSave(p, managed);
        if (ok) close();
        else setFailed(true);
      }}>保存策略</Button>}
    </div>}>
    <Form layout="vertical" disabled={busy} className="ops-form">
      {!managed && <Alert type="info" message="当前仅供预览，下载文件不会改变服务设置。" />}
      {failed && <Alert type="error" message="提交未确认。请关闭面板并刷新，核对最新策略后重试。" />}
      <Form.Item label="自动归档" htmlFor="ops-enabled">
        <Switch id="ops-enabled" checked={p.enabled} onChange={enabled => set({ ...p, enabled })} />
        <span className="ops-unit">{p.enabled ? '开启' : '关闭'}</span>
      </Form.Item>
      {field('hot_months', '热数据保留期（不含当月）', 1199)}
      {field('review_after_months', '超过此期限提醒复核', 1200)}
      {field('batch_months', '每批最多处理', 24)}
      <Form.Item label="冻结主事件月份" htmlFor="ops-month" extra="冻结后暂停该月的归档与轮检。跨月明细跟随主事件。">
        <Space>
          <input id="ops-month" type="month" value={month} disabled={busy}
            onChange={e => setMonth(e.target.value)} />
          <Button onClick={add} disabled={!month || p.hold_months.length >= 1200}>添加</Button>
        </Space>
        <div>{p.hold_months.map(m => <Tag key={m} closable={!busy} onClose={() =>
          set({ ...p, hold_months: p.hold_months.filter(held => held !== m) })}>{m}</Tag>)}</div>
      </Form.Item>
      <Alert type={valid ? 'info' : 'warning'} message={valid
        ? '按此策略，' + eligible + ' 个月份符合冷副本条件。复核到期仍保留数据。'
        : month ? '请添加或清空所选月份。' : '请填写有效月数。复核期限须大于热数据保留期，每批最多 24 个月。'} />
    </Form>
  </Drawer>{discardDialog}</>;
}
