import { useEffect, useId, useMemo, useState } from 'react';
import { buildTracePresentation } from './tracePresentation';
import type { TracePresentationInput, TracePresentationRow } from './tracePresentation';

interface Props {
  items: TracePresentationInput[];
  active: boolean;
  awaitingConfirmation?: boolean;
}

function describeOperation(row: TracePresentationRow): string | undefined {
  if (row.kind === 'skill') return `读取技能「${row.content}」`;
  if (row.kind !== 'tool' || !row.hasResult) return undefined;
  const action = row.queryContext || row.title;
  if (row.status === 'completed' && row.resultCount !== undefined) {
    return row.resultCount === 0 ? `${action}，未找到匹配项` : `${action}，返回 ${row.resultCount} 项`;
  }
  const detail = row.detail === '404: Form not found' ? '，表单不存在（404）' : '';
  return `${action}，${row.statusLabel}${detail}`;
}

const stepKinds: Record<TracePresentationRow['kind'], string> = {
  skill: '技能',
  tool: '工具',
  page: '页面',
  note: '说明',
};

function TraceStepRow({ row, sequence }: { row: TracePresentationRow; sequence: number }) {
  const [expanded, setExpanded] = useState(false);
  const detailId = useId();
  const preview = row.resultPreview?.items.length ? row.resultPreview : undefined;
  const description = row.detail?.trim();
  const detail = description === row.tool || description === row.skillId ? undefined : description;
  const expandable = Boolean(preview || detail);
  useEffect(() => {
    if (!expandable) setExpanded(false);
  }, [expandable]);

  const title = row.title || row.content;
  const status = row.kind === 'skill' ? '已读取' : row.statusLabel;
  const label = (
    <span className="ai-agent-trace-tool-main">
      <span className="ai-agent-trace-tool-label">{title}</span>
      {row.queryContext && <span className="ai-agent-trace-condition">{row.queryContext}</span>}
    </span>
  );

  return <>
    <tr data-status={row.status}>
      <td className="ai-agent-trace-number">{sequence}</td>
      <td className="ai-agent-trace-kind">{stepKinds[row.kind]}</td>
      <td>
        {expandable ? (
          <button
            type="button"
            className="ai-agent-trace-step-toggle"
            aria-expanded={expanded}
            aria-controls={detailId}
            onClick={() => setExpanded(previous => !previous)}
          >
            {label}
          </button>
        ) : label}
      </td>
      <td className="ai-agent-trace-status">{status || '—'}</td>
      <td className="ai-agent-trace-count">{row.resultCount ?? '—'}</td>
    </tr>
    {expandable && (
      <tr id={detailId} hidden={!expanded} className="ai-agent-trace-detail-row">
        <td colSpan={5} className="ai-agent-trace-tool-detail">
          {preview && (
            <>
              <ul className="ai-agent-trace-result-list" aria-label="返回结果">
                {preview.items.map((item, index) => (
                  <li key={`${index}-${item.label}`} title={item.secondary}>
                    {item.label}
                    {item.description && <span className="ai-agent-trace-condition">{item.description}</span>}
                  </li>
                ))}
              </ul>
              {preview.remaining > 0 && <p>另有 {preview.remaining} 项</p>}
            </>
          )}
          {detail && <p>{detail}</p>}
        </td>
      </tr>
    )}
  </>;
}

export function AgentExecutionTrace({ items, active, awaitingConfirmation }: Props) {
  const [executionOpen, setExecutionOpen] = useState(active);
  useEffect(() => {
    if (active) setExecutionOpen(true);
  }, [active]);

  const { rows } = useMemo(() => buildTracePresentation(items), [items]);
  const reasoning = rows.filter(row => row.source === 'reasoning');
  const diagnostics = rows.filter(row => row.source === 'dsh' || row.source === 'validation');
  const visibleSteps = rows.filter(row => !row.source);
  const explanation = [...new Set(visibleSteps.flatMap(row => describeOperation(row) || []))];
  const modelSteps = diagnostics.filter(row => row.source === 'dsh');
  const latestModelStep = modelSteps[modelSteps.length - 1];
  const phase = active ? '执行中' : awaitingConfirmation ? '待确认' : undefined;

  return <>
    {reasoning.length > 0 && (
      <details className="ai-agent-trace ai-agent-reasoning">
        <summary><span className="ai-agent-trace-title">模型推理</span></summary>
        <div className="ai-agent-reasoning-body">
          {reasoning.map(step => <p key={step.id}>{step.content}</p>)}
        </div>
      </details>
    )}
    {(visibleSteps.length > 0 || diagnostics.length > 0) && (
      <details
        className="ai-agent-trace"
        open={executionOpen}
        onToggle={event => {
          if (event.target === event.currentTarget) setExecutionOpen(event.currentTarget.open);
        }}
      >
        <summary>
          <span className="ai-agent-trace-title">执行过程</span>
          {phase && <span className="ai-agent-trace-phase">{phase}</span>}
        </summary>
        {explanation.length > 0 && (
          <details className="ai-agent-trace-explanation">
            <summary>执行说明</summary>
            <ol>{explanation.map(statement => <li key={statement}>{statement}</li>)}</ol>
          </details>
        )}
        {(visibleSteps.length > 0 || (active && latestModelStep)) && (
          <div className="ai-agent-trace-list" role="log" aria-label="执行步骤" aria-relevant="additions text">
            {active && latestModelStep && <p className="ai-agent-trace-progress">{latestModelStep.content}</p>}
            {visibleSteps.length > 0 && (
              <table className="ai-agent-trace-table" aria-label="执行步骤明细">
                <thead>
                  <tr>
                    <th scope="col" className="ai-agent-trace-number">序号</th>
                    <th scope="col" className="ai-agent-trace-kind">类型</th>
                    <th scope="col">内容</th>
                    <th scope="col" className="ai-agent-trace-status">状态</th>
                    <th scope="col" className="ai-agent-trace-count">数量</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleSteps.map((row, index) => <TraceStepRow key={row.id} row={row} sequence={index + 1} />)}
                </tbody>
              </table>
            )}
          </div>
        )}
        {diagnostics.length > 0 && (
          <details className="ai-agent-trace-diagnostics">
            <summary>运行详情</summary>
            <ul>
              {diagnostics.map(step => <li key={step.id}>{step.content}</li>)}
            </ul>
          </details>
        )}
      </details>
    )}
  </>;
}
