import { readMetricCalculation, type MetricField, type MetricOperand } from './metricCalculation';
import { widgetSourceId, type PageDefinition, type PageWidget } from './model';

const aggregates = {sum: '合计', avg: '平均值', min: '最小值', max: '最大值', count_distinct: '去重数'};
const formatter = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 6});

/** A chart title describes the view. Only reuse an unambiguous card name for the same published binding. */
function sharedMeasureName(widget: PageWidget, definition?: PageDefinition) {
  if (widget.type === 'metric') return widget.title.trim() || undefined;
  const source = widgetSourceId(definition, widget);
  const version = widget.sharedMetricVersion;
  if (!definition || !source || !version || version < 1 || !Number.isInteger(version)) return;
  const names = new Set(definition.widgets
    .filter(item => item.type === 'metric' && item.sharedMetricId === widget.sharedMetricId
      && item.sharedMetricVersion === version && widgetSourceId(definition, item) === source)
    .map(item => item.title.trim()).filter(Boolean));
  return names.size === 1 ? [...names][0] : undefined;
}

export function sharedReference(widget: PageWidget) {
  return widget.sharedMetricId
    ? '共享指标' + (widget.sharedMetricVersion ? ' v' + widget.sharedMetricVersion : '') : undefined;
}

export function readingMeasure(widget: PageWidget, labels: Record<string, string>, fields: MetricField[] = [], definition?: PageDefinition) {
  const computation = readMetricCalculation(widget, fields);
  const reference = sharedReference(widget);
  const operand = ({aggregate, field}: MetricOperand) =>
    aggregate === 'count' ? '记录数' : (labels[field] || '字段') + aggregates[aggregate];
  const label = (() => {
    switch (computation.mode) {
      case 'count': return '记录数';
      case 'distinct': return (labels[computation.field] || '字段') + '去重数';
      case 'aggregate': return operand(computation);
      case 'ratio': return operand(computation.numerator) + ' ÷ ' + operand(computation.denominator);
      case 'conditional': return (labels[computation.field] || '字段') + ' ' + computation.operator + ' ' + computation.value + ' 的记录数';
      case 'shared': return sharedMeasureName(widget, definition) || '数值';
      case 'advanced': {
        // Only describe a recognized scaling operation. Never derive a unit or a divisor from a title.
        const match = /^(?:sum\s*\(\s*([a-zA-Z_]\w*)\s*\)|([a-zA-Z_]\w*))\s*(?:([*/])\s*(\d+(?:\.\d+)?))?$/.exec(computation.expression.trim());
        if (!match) return '自定义公式';
        const base = (labels[match[1] || match[2]] || '字段') + '合计';
        return match[3] ? base + (match[3] === '/' ? ' ÷ ' : ' × ') + formatter.format(Number(match[4])) : base;
      }
    }
  })();
  const records = computation.mode === 'count' || computation.mode === 'conditional';
  const unit = widget.format === 'percent' ? '%' : widget.format === 'duration' ? '秒' : widget.format === 'currency' ? '¥'
    : widget.unit || (records ? '条' : '');
  return { label, unit, records, reference, withUnit: label + (unit ? '（' + unit + '）' : '') };
}

/** A category axis has equal slots even for dates months apart. Describe only the dates returned. */
export function dateExtent(points: {name: string}[]) {
  if (!points.length) return;
  const dates = new Set<string>();
  for (const point of points) {
    const date = point.name;
    if (!/^\d{4}-\d\d-\d\d$/.test(date)) return;
    const time = Date.parse(date);
    if (!Number.isFinite(time) || new Date(time).toISOString().slice(0,10) !== date) return;
    dates.add(date);
  }
  const sorted = [...dates].sort();
  const first = sorted[0], last = sorted[sorted.length-1];
  const gap = (Date.parse(last) - Date.parse(first)) / 86400000 + 1 > dates.size;
  const short = first.slice(0,4) === last.slice(0,4) ? last.slice(5) : last;
  return { text: first === last ? first : first + ' 至 ' + short, gap };
}
