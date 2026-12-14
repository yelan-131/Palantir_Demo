import { Tabs } from 'antd';
import { Link } from 'react-router-dom';
import ApprovalHistory, { type HistoryEntry } from '@/components/RecordDetail/ApprovalHistory';
import ReadOnlyRecordForm, { type ReadOnlyFormProps } from '@/components/RecordDetail/ReadOnlyRecordForm';
import type { RecordApproval } from '@/services/api';
import { formatServerMinute } from '@/utils/dateTime';

const historyLabels: Record<string, string> = {
  draft: '保存草稿', edit: '修改草稿', create: '保存草稿', update: '修改草稿',
  submit: '提交审批', approve: '审批通过', reject: '驳回', return: '退回', cancel: '撤销申请',
};
const historyTones: Record<string, HistoryEntry['tone']> = {
  submit: 'info', approve: 'success', reject: 'danger', return: 'danger',
};

function findResubmissions(history: NonNullable<RecordApproval['history']>) {
  const resubmissions = new Map<number, number>();
  let hasSubmitted = false;
  let draftStart: number | undefined;

  for (const [index, { action }] of history.entries()) {
    if (action === 'edit' || action === 'update' || action === 'draft' || action === 'create') {
      draftStart ??= index;
      continue;
    }
    if (action === 'submit') {
      if (hasSubmitted) resubmissions.set(index, draftStart ?? index);
      hasSubmitted = true;
    }
    draftStart = undefined;
  }
  return resubmissions;
}

function RecordHistory({ history = [] }: Pick<RecordApproval, 'history'>) {
  const resubmissions = findResubmissions(history);
  const roundStarts = new Set(resubmissions.values());
  const entries = history.map((entry, index) => {
    const action = String(entry.action || '审批记录');
    const timestamp = entry.created_at;
    return {
      title: resubmissions.has(index) ? '重新提交' : historyLabels[action] || action,
      startsRound: roundStarts.has(index),
      actor: String(entry.actor_name || ''),
      time: formatServerMinute(typeof timestamp === 'string' || typeof timestamp === 'number' ? timestamp : undefined, ''),
      comment: String(entry.comment || ''),
      tone: historyTones[action],
    };
  });
  return <ApprovalHistory title="审批与修改记录" entries={entries} updated={entries[entries.length - 1]?.time} />;
}

export default function RecordDetail(props: ReadOnlyFormProps) {
  const { formId, record } = props;
  const approval = record._approval as RecordApproval | undefined;
  const activeWorkflowPath = approval?.status === 'pending' && approval.workflow_id && record.id
    ? `/workflow?tab=initiated&source_form_id=${formId}&source_record_id=${record.id}&instance_id=${approval.workflow_id}`
    : undefined;
  return (
    <Tabs className="workflow-detail-tabs" items={[
      { key: 'form', label: '表单数据', children: <ReadOnlyRecordForm {...props} /> },
      ...(approval ? [{
        key: 'progress', label: '流程进度',
        children: <>
          <RecordHistory history={approval.history} />
          {activeWorkflowPath && <Link className="mf-record-workflow-link" to={activeWorkflowPath}>
            在流程与待办中打开
          </Link>}
        </>,
      }] : []),
    ]} />
  );
}
