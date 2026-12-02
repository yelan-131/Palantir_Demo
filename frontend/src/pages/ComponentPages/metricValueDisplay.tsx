import {formatAnalyticsValue} from '../AppPrograms/analyticsExploration';
import type {PageWidget} from './model';
import './metric-value-display.css';

type MetricFormat = Pick<PageWidget, 'id' | 'title' | 'format' | 'unit' | 'decimalPlaces'>;
type ProgressFormat = Pick<PageWidget, 'format' | 'decimalPlaces' | 'percentDisplay' | 'percentTarget'>;

function formatPercent(value: number, decimalPlaces: number | null | undefined) {
  const precision = typeof decimalPlaces === 'number' && Number.isInteger(decimalPlaces)
    && decimalPlaces >= 0 && decimalPlaces <= 4 ? decimalPlaces : undefined;
  return `${value.toLocaleString('zh-CN', {minimumFractionDigits: precision, maximumFractionDigits: precision ?? 2})}%`;
}

export function formatWidgetMetricValue(value: unknown, widget: MetricFormat) {
  if (widget.format === 'percent' && (typeof value === 'number' || typeof value === 'string') && Number.isFinite(Number(value))) {
    return formatPercent(Number(value), widget.decimalPlaces);
  }
  return formatAnalyticsValue(value, {id:widget.id, name:widget.title, format:widget.format, unit:widget.unit});
}

export function thresholdColor(value: number | null | undefined, threshold?: string) {
  if (value == null || !threshold) return undefined;
  const match = threshold.match(/(红色|绿色|黄色|橙色|正常)\s*(>=|<=|>|<|=)\s*(-?\d+(?:\.\d+)?)%?/);
  if (!match) return undefined;
  const target = Number(match[3]);
  const pass = match[2] === '>=' ? value >= target : match[2] === '<=' ? value <= target : match[2] === '>' ? value > target : match[2] === '<' ? value < target : value === target;
  return pass ? ({红色:'#dc4446',绿色:'#24986b',黄色:'#ad8700',橙色:'#c26b18',正常:undefined})[match[1]] : undefined;
}

export function MetricPercentProgress({widget, value, color}: {
  widget: ProgressFormat;
  value: number | null | undefined;
  color?: string;
}) {
  if (widget.format !== 'percent' || widget.percentDisplay !== 'progress' || value == null || !Number.isFinite(value)) return null;
  const configuredTarget = widget.percentTarget;
  const target = configuredTarget != null && Number.isFinite(configuredTarget)
    && configuredTarget >= 0.01 && configuredTarget <= 10000 ? configuredTarget : 100;
  const clampedValue = Math.min(target, Math.max(0, value));
  const targetText = `${target.toLocaleString('zh-CN', {maximumFractionDigits: 4})}%`;

  return <div className="component-metric-progress">
    <div className="component-metric-progress-track" role="meter" aria-label="目标进度"
      aria-valuemin={0} aria-valuemax={target} aria-valuenow={clampedValue}
      aria-valuetext={`${formatPercent(value, widget.decimalPlaces)}，目标 ${targetText}`}>
      <span style={{width:`${clampedValue / target * 100}%`, backgroundColor:color}} />
    </div>
    <span className="component-metric-progress-target">目标 <span className="ui-num">{targetText}</span></span>
  </div>;
}
