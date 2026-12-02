import {useEffect, useRef, useState} from 'react';
import {Alert, Button} from 'antd';
import {ArrowRightOutlined, DownOutlined} from '@/components/Icon/ant';
import {formatAnalyticsValue} from '../AppPrograms/analyticsExploration';
import type {AnalyticsWidgetData} from '../AppPrograms/analyticsTypes';
import {formatWidgetMetricValue, MetricPercentProgress, thresholdColor} from './metricValueDisplay';
import type {PageWidget} from './model';

export interface MetricTrialScopeSource {
  id: string;
  label: string;
  description?: string;
  configure: () => void;
}

export interface MetricTrialContext {
  signature: string;
  scopeSources: MetricTrialScopeSource[];
  configureScope?: {label: string; description: string; configure: () => void};
  conditions: string[];
  rangeHint?: string;
  wait?: string;
  calculate: (candidate: Partial<PageWidget>, signal: AbortSignal) => Promise<AnalyticsWidgetData>;
}

type TrialState = {data?: AnalyticsWidgetData; error?: string};
type MetricTrialProps = {
  widget: PageWidget;
  candidate: Partial<PageWidget> | null;
  context: MetricTrialContext;
  disabled: boolean;
};

export default function MetricTrial(props: MetricTrialProps) {
  const {id, expression, aggregate, measure, format, sharedMetricId, sharedMetricVersion, sharedFields} = {
    ...props.widget, ...props.candidate,
  };
  const calculationKey = props.candidate === null ? null : [
    expression || null, aggregate, measure || null, format === 'percent',
    sharedMetricId || null, sharedMetricVersion ?? null, sharedFields ?? [],
  ];
  const signature = JSON.stringify([props.context.signature, id, calculationKey]);
  return <MetricTrialRequest key={signature} {...props} />;
}

function TrialDetails({context, data, calculation, disabled}: {
  context: MetricTrialContext;
  data?: AnalyticsWidgetData;
  calculation: PageWidget;
  disabled: boolean;
}) {
  const {conditions, scopeSources, configureScope, rangeHint, wait} = context;
  const scope = wait ? '范围待确认' : conditions.length ? `已筛选 · ${conditions.length} 项` : '全部可见记录';
  const operands = data?.calculationDetails?.[calculation.id];
  const groups = calculation.type === 'chart' ? data?.series ?? [] : [];

  return <details className="component-metric-trial-details" data-editor-escape-handled="" onKeyDown={event => {
    if (event.key !== 'Escape' || !event.currentTarget.open) return;
    event.currentTarget.open = false;
    event.currentTarget.querySelector('summary')?.focus();
  }}>
    <summary>
      <span>范围与明细</span>
      <span className="component-metric-trial-scope">{scope}</span>
      <DownOutlined aria-hidden />
    </summary>
    <div className="component-metric-trial-detail-content">
      {data && <dl className="component-metric-trial-breakdown">
        <div><dt>范围内记录</dt><dd className="ui-num">{`${data.total.toLocaleString('zh-CN')} 条`}</dd></div>
        {operands && <>
          <div><dt>分子</dt><dd className="ui-num">{formatAnalyticsValue(operands.numerator)}</dd></div>
          <div><dt>分母</dt><dd className="ui-num">{formatAnalyticsValue(operands.denominator)}</dd></div>
        </>}
      </dl>}
      {groups.length > 0 && <div className="component-metric-trial-groups">
        <h4>分组试算</h4>
        <ul aria-label="分组试算结果">
          {groups.slice(0, 3).map(point => <li key={point.name}>
            <span>{point.name}</span><strong className="ui-num">{formatWidgetMetricValue(point[calculation.id], calculation)}</strong>
          </li>)}
        </ul>
        {groups.length > 3 && <p>显示前 3 个分组</p>}
      </div>}
      {conditions.length > 0 && <div>
        <h4>已应用条件</h4>
        <ul className="component-metric-trial-conditions">
          {conditions.map((condition, index) => <li key={`${index}:${condition}`}>{condition}</li>)}
        </ul>
      </div>}
      <div className="component-metric-trial-scope-settings">
        <h4>筛选配置</h4>
        {rangeHint && <p>{rangeHint}</p>}
        {scopeSources.map(({id, label, description, configure}) => <div key={id}>
          <button type="button" className="component-metric-trial-scope-action" disabled={disabled}
            onClick={configure}>配置「{label}」<ArrowRightOutlined aria-hidden /></button>
          {description && <p>{description}</p>}
        </div>)}
        {configureScope && <div>
          <button type="button" className="component-metric-trial-scope-action" disabled={disabled}
            onClick={configureScope.configure}>{configureScope.label}<ArrowRightOutlined aria-hidden /></button>
          <p>{configureScope.description}</p>
        </div>}
        {!scopeSources.length && !configureScope && <p>此组件尚未联动筛选。</p>}
      </div>
    </div>
  </details>;
}

function MetricTrialRequest({widget, candidate, context, disabled}: MetricTrialProps) {
  const [current, setState] = useState<TrialState>();
  const pending = useRef<AbortController>();
  useEffect(() => () => pending.current?.abort(), []);
  const calculation = {...widget, ...candidate};
  const data = current?.data;
  const result = data?.metricValues[widget.id];
  const details = data?.calculationDetails?.[widget.id];
  const loading = Boolean(current && !current.data && !current.error);
  const emptyReason = data?.total === 0 ? '当前范围内没有记录'
    : details?.denominator === 0 ? '分母为零'
    : details && details.denominator == null ? '分母无有效值'
    : details && details.numerator == null ? '分子无有效值'
    : '当前范围内没有可计算的数值';
  const hint = loading ? '正在试算…' : context.wait || (!candidate ? '补全计算口径后可试算' : '运行试算后查看展示效果');
  const color = widget.type === 'metric' ? thresholdColor(result, calculation.threshold) : undefined;

  const run = async () => {
    if (!candidate || disabled || context.wait) return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setState({});
    try {
      const output = await context.calculate(candidate, controller.signal);
      if (!controller.signal.aborted) setState({data: output});
    } catch (error) {
      if (!controller.signal.aborted) setState({error: error instanceof Error ? error.message : '试算失败，请重试'});
    } finally {
      if (pending.current === controller) pending.current = undefined;
    }
  };

  return <section className="component-metric-trial" aria-label="试算预览" aria-busy={loading}>
    <div className="component-metric-trial-readout">
      <div role="status">
        {data ? <>
          <strong className="component-metric-trial-value ui-num" style={{color}}>{formatWidgetMetricValue(result, calculation)}</strong>
          {result == null && <p>{emptyReason}</p>}
        </> : <p>{current?.error ? '试算未完成' : hint}</p>}
      </div>
      <Button size="small" type={data ? 'default' : 'primary'} loading={loading} disabled={disabled || !candidate || Boolean(context.wait)}
        onClick={() => void run()}>{current?.error ? '重试' : data ? '重新试算' : '试算'}</Button>
    </div>
    {widget.type === 'metric' && <MetricPercentProgress widget={calculation} value={result} color={color} />}
    {current?.error && <Alert type="error" showIcon message={current.error} />}
    <TrialDetails context={context} data={data} calculation={calculation} disabled={disabled} />
  </section>;
}
