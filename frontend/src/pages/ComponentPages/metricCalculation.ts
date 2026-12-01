import type {PageWidget} from './model';

export type MetricField = {
  field_name: string;
  label: string;
  field_type: string;
  business_type?: string | null;
  ui_config?: Record<string, unknown> | null;
  archived?: boolean;
};

type NumericAggregate = Exclude<PageWidget['aggregate'], 'count'>;
type OperandAggregate = NumericAggregate | 'count' | 'count_distinct';
type Comparison = '==' | '!=' | '>' | '>=' | '<' | '<=';
export type MetricOperand = {aggregate: OperandAggregate; field: string};
export type MetricCalculation =
  | {mode: 'count'}
  | {mode: 'aggregate'; aggregate: NumericAggregate; field: string}
  | {mode: 'distinct'; field: string}
  | {mode: 'ratio'; numerator: MetricOperand; denominator: MetricOperand}
  | {mode: 'conditional'; field: string; operator: Comparison; value: string}
  | {mode: 'advanced'; expression: string; format?: PageWidget['format']}
  | {mode: 'shared'};

export const numericAggregates = [
  {value: 'sum', label: '求和'},
  {value: 'avg', label: '平均值'},
  {value: 'min', label: '最小值'},
  {value: 'max', label: '最大值'},
] satisfies {value: NumericAggregate; label: string}[];

export const operandAggregates = [
  ...numericAggregates,
  {value: 'count', label: '记录数'},
  {value: 'count_distinct', label: '去重计数'},
] satisfies {value: OperandAggregate; label: string}[];

const comparisons = [
  {value: '==', label: '等于'},
  {value: '!=', label: '不等于'},
  {value: '>', label: '大于'},
  {value: '>=', label: '大于或等于'},
  {value: '<', label: '小于'},
  {value: '<=', label: '小于或等于'},
] satisfies {value: Comparison; label: string}[];

const numericTypes = new Set(['int', 'integer', 'float', 'decimal', 'number']);
const unsupportedConditionTypes = new Set(['attachment', 'json', 'person', 'relation', 'table', 'subtable']);
const identifier = /^[A-Za-z_]\w*$/;
const numericLiteral = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;
const countPattern = /^count\s*\(\s*\*?\s*\)$/;
const countStarPattern = /^count\s*\(\s*\*\s*\)$/i;
const aggregatePattern = /^(sum|avg|min|max)\s*\(\s*([A-Za-z_]\w*)\s*\)$/;
const distinctPattern = /^count_distinct\s*\(\s*([A-Za-z_]\w*)\s*\)$/;

export function hasNumericMetricStorage(field: MetricField) {
  return numericTypes.has(field.field_type);
}

export function isNumericMetricField(field: MetricField) {
  return hasNumericMetricStorage(field) && (field.business_type ?? field.ui_config?.businessType) !== 'code';
}

export function canUseMetricField(field: MetricField) {
  return !field.archived && identifier.test(field.field_name);
}

export function canCompareMetricField(field: MetricField) {
  if (field.field_type === 'enum') {
    const settings = field.ui_config?.typeSettings as {selectionMode?: string; displayMode?: string} | undefined;
    if (settings?.selectionMode === 'multiple' || settings?.displayMode === 'tags') return false;
  }
  return canUseMetricField(field) && !unsupportedConditionTypes.has(field.field_type);
}

export function metricComparisonOptions(field?: MetricField) {
  return field && isNumericMetricField(field) ? comparisons : comparisons.slice(0, 2);
}

export function newMetricCalculation(mode: MetricCalculation['mode']): MetricCalculation {
  switch (mode) {
    case 'aggregate': return {mode, aggregate: 'sum', field: ''};
    case 'distinct': return {mode, field: ''};
    case 'ratio': return {mode, numerator: {aggregate: 'sum', field: ''}, denominator: {aggregate: 'sum', field: ''}};
    case 'conditional': return {mode, field: '', operator: '==', value: ''};
    case 'advanced': return {mode, expression: ''};
    default: return {mode};
  }
}

function readOperand(text: string): MetricOperand | undefined {
  if (countPattern.test(text) || countStarPattern.test(text)) return {aggregate: 'count', field: ''};
  const distinct = distinctPattern.exec(text);
  if (distinct) return {aggregate: 'count_distinct', field: distinct[1]};
  const numeric = aggregatePattern.exec(text);
  if (numeric) return {aggregate: numeric[1] as NumericAggregate, field: numeric[2]};
  if (identifier.test(text)) return {aggregate: 'sum', field: text};
}

function readCondition(text: string, fields: readonly MetricField[]): MetricCalculation | undefined {
  const match = /^count_if\s*\(\s*([A-Za-z_]\w*)\s*(==|!=|>=|<=|>|<)\s*(.*?)\s*\)$/.exec(text);
  if (!match) return;
  const [, code, rawOperator, literal] = match;
  const field = fields.find(item => item.field_name === code && canCompareMetricField(item));
  const operator = rawOperator as Comparison;
  if (!field || !metricComparisonOptions(field).some(option => option.value === operator)) return;

  let value: string;
  if (field.field_type === 'boolean') {
    if (literal !== 'True' && literal !== 'False') return;
    value = literal;
  } else if (hasNumericMetricStorage(field)) {
    if (!numericLiteral.test(literal) || !Number.isFinite(Number(literal))) return;
    value = literal;
  } else {
    if (!literal.startsWith('"')) return;
    try {
      const parsed: unknown = JSON.parse(literal);
      if (typeof parsed !== 'string' || !parsed || Array.from(parsed).length > 128) return;
      value = parsed;
    } catch {
      return;
    }
  }
  return {mode: 'conditional', field: code, operator, value};
}

export function readMetricCalculation(widget: PageWidget, fields: readonly MetricField[]): MetricCalculation {
  if (widget.sharedMetricId) return {mode: 'shared'};
  if (!widget.expression) {
    return widget.aggregate === 'count'
      ? {mode: 'count'}
      : {mode: 'aggregate', aggregate: widget.aggregate, field: widget.measure ?? ''};
  }
  const expression = widget.expression.trim();
  if (countPattern.test(expression) || countStarPattern.test(expression)) return {mode: 'count'};
  const numeric = aggregatePattern.exec(expression);
  if (numeric) return {mode: 'aggregate', aggregate: numeric[1] as NumericAggregate, field: numeric[2]};
  const distinct = distinctPattern.exec(expression);
  if (distinct) return {mode: 'distinct', field: distinct[1]};
  const ratio = expression.split('/');
  if (ratio.length === 2) {
    const numerator = readOperand(ratio[0].trim());
    const denominator = readOperand(ratio[1].trim());
    if (numerator && denominator) return {mode: 'ratio', numerator, denominator};
  }
  return readCondition(expression, fields) ?? {mode: 'advanced', expression: widget.expression};
}

function operandExpression(operand: MetricOperand, fields: readonly MetricField[]) {
  if (operand.aggregate === 'count') return 'count()';
  const field = fields.find(item => item.field_name === operand.field && canUseMetricField(item));
  if (!field || (operand.aggregate !== 'count_distinct' && !isNumericMetricField(field))) return;
  return `${operand.aggregate}(${field.field_name})`;
}

export function metricCalculationExpression(calculation: MetricCalculation, fields: readonly MetricField[]): string | undefined {
  switch (calculation.mode) {
    case 'count':
      return 'count()';
    case 'aggregate':
      return operandExpression(calculation, fields);
    case 'distinct':
      return operandExpression({aggregate: 'count_distinct', field: calculation.field}, fields);
    case 'ratio': {
      const numerator = operandExpression(calculation.numerator, fields);
      const denominator = operandExpression(calculation.denominator, fields);
      if (numerator && denominator) return `${numerator} / ${denominator}`;
      return;
    }
    case 'conditional': {
      const {operator, value} = calculation;
      const field = fields.find(item => item.field_name === calculation.field && canCompareMetricField(item));
      if (!field || !value || !metricComparisonOptions(field).some(option => option.value === operator)) return;
      let literal = JSON.stringify(value);
      if (field.field_type === 'boolean') {
        if (value !== 'True' && value !== 'False') return;
        literal = value;
      } else if (hasNumericMetricStorage(field)) {
        if (!numericLiteral.test(value) || !Number.isFinite(Number(value))) return;
        literal = String(Number(value));
      } else if (Array.from(value).length > 128) {
        return;
      }
      const expression = `count_if(${field.field_name} ${operator} ${literal})`;
      return expression.length <= 512 ? expression : undefined;
    }
    case 'advanced': {
      const expression = calculation.expression.trim();
      return expression && expression.length <= 512 ? expression : undefined;
    }
  }
}

export function metricCalculationPatch(calculation: MetricCalculation, widget: PageWidget, saved: MetricCalculation, fields: readonly MetricField[]): Partial<PageWidget> | null {
  const expression = metricCalculationExpression(calculation, fields);
  if (!expression) return null;

  const patch: Partial<PageWidget> = {aggregate: 'count', measure: null, expression: null};
  if (calculation.mode === 'aggregate') {
    patch.aggregate = calculation.aggregate;
    patch.measure = calculation.field;
  } else if (calculation.mode !== 'count') {
    patch.expression = expression;
  }
  if (widget.sharedMetricId) {
    patch.sharedMetricId = null;
    patch.sharedMetricVersion = null;
    patch.sharedFields = [];
  }
  if (calculation.mode === 'ratio' && saved.mode !== 'ratio') patch.format = 'percent';
  if (calculation.mode === 'advanced' && calculation.format) patch.format = calculation.format;
  if ((saved.mode === 'ratio' || saved.mode === 'shared') && widget.format === 'percent'
      && calculation.mode !== 'ratio' && calculation.mode !== 'advanced') patch.format = 'number';
  return patch;
}
