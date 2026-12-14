import { useState } from 'react';
import { Alert, Button, Checkbox, Drawer, Form, Input, InputNumber, Switch } from 'antd';
import { time } from './model';

export interface Plan {
  enabled: boolean; time: string; replicate: boolean; prune: boolean; keep_latest: number; retention_days: number;
}
export interface Schedule {
  automation: boolean; plan: Plan; revision: string; candidates: number | null;
  remote_enabled: boolean; remote_error: boolean; prune_error: boolean; last_remote_at: string | null;
  next_at: string | null; last_success_at: string | null; catalog_at: string | null;
}

export function PlanSummary({ report }: { report: Schedule }) {
  const { plan } = report;
  return <section className="ops-notices ops-plan">
    <div><h3>定时备份</h3>
      <p>{plan.enabled ? '每天 ' + plan.time + '（北京时间）' : '已关闭'}</p>
      <p>{plan.enabled ? '下次执行 ' + time(report.next_at) : '仍可手动创建备份'}</p>
    </div>
    <div><h3>本地保留策略</h3>
      <p>保留 {plan.retention_days} 天，至少留存最近 {plan.keep_latest} 份定时备份</p>
      <p>{plan.prune ? '核验后自动清理' : '仅预览'} · {report.candidates == null ? '等待盘点' : report.candidates + ' 份到期'}</p>
    </div>
    <div><h3>异地复制</h3>
      <p>{!report.remote_enabled ? '仓库未接入' : plan.replicate ? '创建后自动复制' : '按需手动复制'}</p>
      <p>{report.last_remote_at ? '最近核验 ' + time(report.last_remote_at) : '暂无已核验的复制记录'}</p>
    </div>
  </section>;
}

export default function BackupPlan({ initial, busy, onClose, onSave }: {
  initial: Schedule; busy: boolean; onClose: () => void; onSave: (p: Plan & { revision: string }) => Promise<boolean>;
}) {
  const { enabled, time: clock, keep_latest, retention_days, replicate, prune } = initial.plan;
  const [plan, update] = useState<Plan>({ enabled, time: clock, keep_latest, retention_days, replicate, prune });
  const [checked, confirm] = useState(false);
  const [failed, setFailed] = useState(false);
  const change = (patch: Partial<Plan>) => {
    const next = { ...plan, ...patch };
    if (!next.enabled || !next.replicate) next.prune = false;
    update(next);
    confirm(false);
  };
  const valid = /^([01]\d|2[0-3]):[0-5]\d$/.test(plan.time)
    && plan.retention_days >= 7 && plan.retention_days <= 3650 && plan.keep_latest >= 2 && plan.keep_latest <= 365
    && (!plan.prune || checked) && (!plan.replicate || initial.remote_enabled);
  return <Drawer title="备份计划与保留策略" open width={452} onClose={onClose}
    closable={!busy} maskClosable={!busy} keyboard={!busy}
    footer={<div className="ops-actions">
      <Button disabled={busy} onClick={onClose}>取消</Button>
      <Button type="primary" loading={busy} disabled={!valid || failed} onClick={async () => {
        if (!await onSave({ ...plan, revision: initial.revision })) setFailed(true);
      }}>保存计划</Button>
    </div>}>
    <Form layout="vertical" className="ops-form">
      {failed && <Alert type="error" showIcon message="未能确认计划，请关闭面板并刷新核对。" />}
      <Form.Item label="每日自动备份" htmlFor="ops-daily">
        <Switch id="ops-daily" checked={plan.enabled} onChange={enabled => change({ enabled })} />
      </Form.Item>
      <Form.Item label="执行时间（北京时间）" htmlFor="ops-clock">
        <Input id="ops-clock" type="time" disabled={!plan.enabled} value={plan.time}
          onChange={event => change({ time: event.target.value })} />
      </Form.Item>
      <Form.Item label="自动复制到异地" htmlFor="ops-replicate" extra={initial.remote_enabled
        ? '覆盖新建的手动和定时备份。上传后完整读回核对。' : '请先为备份进程配置 S3 兼容仓库。'}>
        <Switch id="ops-replicate" checked={plan.replicate} disabled={!initial.remote_enabled && !plan.replicate}
          onChange={replicate => change({ replicate })} />
      </Form.Item>
      <Form.Item label="本地定时备份保留天数" htmlFor="ops-days">
        <InputNumber id="ops-days" precision={0} min={7} max={3650} value={plan.retention_days || null}
          onChange={v => change({ retention_days: v ?? 0 })} /><span className="ops-unit">天，最短 7 天</span>
      </Form.Item>
      <Form.Item label="至少保留最近的定时备份" htmlFor="ops-min">
        <InputNumber id="ops-min" precision={0} min={2} max={365} value={plan.keep_latest || null}
          onChange={v => change({ keep_latest: v ?? 0 })} /><span className="ops-unit">份，至少 2 份</span>
      </Form.Item>
      <Form.Item label="自动清理到期副本" htmlFor="ops-prune"
        extra="开启定时备份和异地复制后可用。关闭时只统计到期数量。手工备份和异地副本始终保留。">
        <Switch id="ops-prune" checked={plan.prune} disabled={!plan.enabled || !plan.replicate}
          onChange={prune => change({ prune })} />
      </Form.Item>
      {plan.prune && <Checkbox checked={checked} onChange={event => confirm(event.target.checked)}>
        确认每次定时备份成功后，核验本地与异地副本，最多删除 5 份符合以上条件的本地定时备份。
      </Checkbox>}
    </Form>
  </Drawer>;
}
