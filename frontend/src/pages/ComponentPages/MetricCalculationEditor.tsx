import {useEffect, useLayoutEffect, useRef, useState, type ComponentRef, type ReactNode} from 'react';
import {Button, Input, Segmented, Select} from 'antd';
import {PropertyRow} from '@/components/PropertyInspector';
import type {PageWidget} from './model';
import {
  canCompareMetricField, canUseMetricField, hasNumericMetricStorage, isNumericMetricField, metricCalculationExpression,
  metricCalculationPatch, metricComparisonOptions, newMetricCalculation, numericAggregates, operandAggregates,
  readMetricCalculation, type MetricCalculation, type MetricField, type MetricOperand,
} from './metricCalculation';
import './metric-calculation.css';

type CommonCalculation = Exclude<MetricCalculation, {mode: 'advanced' | 'shared'}>;
type CommonMode = CommonCalculation['mode'];
type AdvancedCalculation = Extract<MetricCalculation, {mode: 'advanced'}>;
type Category = 'common' | 'advanced' | 'shared';
type FieldOption = {label: string; value: string};
const useIsomorphicLayoutEffect = typeof window === 'undefined' ? useEffect : useLayoutEffect;
const modeOptions: {value: CommonMode; label: string}[] = [
  {value: 'count', label: '记录数'},
  {value: 'aggregate', label: '按字段汇总'},
  {value: 'distinct', label: '按字段去重'},
  {value: 'conditional', label: '条件计数'},
  {value: 'ratio', label: '比率'},
];
const categoryOptions: {value: Category; label: string}[] = [
  {value: 'common', label: '常用统计'},
  {value: 'advanced', label: '自定义公式'},
  {value: 'shared', label: '共享指标'},
];
const formulaFunctions = [
  ...operandAggregates.map(({value, label}) => ({value, label: `${label} ${value}()`})),
  {value: 'count_if', label: '条件计数 count_if()'},
];
const formulaOperators = [
  {symbol: '+', text: ' + ', label: '加号'},
  {symbol: '−', text: ' - ', label: '减号'},
  {symbol: '×', text: ' * ', label: '乘号'},
  {symbol: '÷', text: ' / ', label: '除号'},
  {symbol: '(', text: '(', label: '左括号'},
  {symbol: ')', text: ')', label: '右括号'},
];

const fieldOptions = (fields: readonly MetricField[]) => fields.map(field => ({
  label: field.label || field.field_name,
  value: field.field_name,
}));

const matchesField = (query: string, option?: FieldOption) => {
  const normalized = query.toLowerCase();
  return Boolean(option && (option.label.toLowerCase().includes(normalized) || option.value.toLowerCase().includes(normalized)));
};

function OperandFields({label, operand, fields, disabled, onChange}: {
  label: string;
  operand: MetricOperand;
  fields: readonly MetricField[];
  disabled: boolean;
  onChange: (value: MetricOperand) => void;
}) {
  const available = operand.aggregate === 'count_distinct' ? fields : fields.filter(isNumericMetricField);
  const changeAggregate = (aggregate: MetricOperand['aggregate']) => {
    const currentField = fields.find(field => field.field_name === operand.field);
    const keepField = aggregate !== 'count' && currentField && (aggregate === 'count_distinct' || isNumericMetricField(currentField));
    onChange({aggregate, field: keepField ? operand.field : ''});
  };
  return <div className="metric-calculation-operand" role="group" aria-label={label}>
    <span>{label}</span>
    <div className="metric-calculation-operand-controls">
      <Select<MetricOperand['aggregate']> aria-label={`${label}汇总`} options={operandAggregates}
        value={operand.aggregate} disabled={disabled} onSelect={changeAggregate} />
      {operand.aggregate !== 'count' && <Select<string, FieldOption> aria-label={`${label}字段`}
        options={fieldOptions(available)} value={operand.field || undefined} placeholder="选择字段" showSearch
        filterOption={matchesField} disabled={disabled} notFoundContent={available.length ? undefined : '此来源暂无可用字段'}
        onSelect={field => onChange({...operand, field})} />}
    </div>
  </div>;
}

function AdvancedFormula({expression, fields, disabled, onChange, onCommit}: {
  expression: string;
  fields: readonly MetricField[];
  disabled: boolean;
  onChange: (expression: string) => void;
  onCommit: () => void;
}) {
  const textarea = useRef<ComponentRef<typeof Input.TextArea>>(null);
  const selection = useRef<[number, number]>([expression.length, expression.length]);
  const fieldChoices = fieldOptions(fields);
  const rememberSelection = (input: HTMLTextAreaElement) => {
    selection.current = [input.selectionStart, input.selectionEnd];
  };
  const insert = (text: string, caretOffset = text.length) => {
    const [start, end] = selection.current;
    const next = expression.slice(0, start) + text + expression.slice(end);
    if (next.length > 512) return;
    onChange(next);
    const caret = start + caretOffset;
    selection.current = [caret, caret];
    requestAnimationFrame(() => {
      const input = textarea.current?.resizableTextArea?.textArea;
      input?.focus();
      input?.setSelectionRange(caret, caret);
    });
  };
  return <div className="metric-calculation-expression-editor" onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) onCommit();
  }}>
    <PropertyRow stacked label="指标公式"
      hint="支持 count、sum、avg、min、max、count_distinct、count_if 及四则运算。百分比公式返回比例。">
      <Input.TextArea ref={textarea} className="metric-calculation-formula" value={expression} maxLength={512}
        autoSize={{minRows: 2, maxRows: 6}} placeholder="例如 sum(actual) / sum(target)" disabled={disabled}
        onChange={event => onChange(event.target.value)}
        onSelect={event => rememberSelection(event.currentTarget)} onBlur={event => rememberSelection(event.currentTarget)} />
    </PropertyRow>
    <PropertyRow label="插入字段">
      <Select<string, FieldOption> options={fieldChoices} showSearch filterOption={matchesField} value={undefined}
        placeholder="搜索字段名称或编码" disabled={disabled || !fieldChoices.length} onChange={field => insert(field)}
        optionRender={option => <span className="metric-calculation-field-option">
          {option.data.label} <code>{option.data.value}</code>
        </span>} />
    </PropertyRow>
    <PropertyRow label="插入函数">
      <Select<string> options={formulaFunctions} value={undefined} disabled={disabled}
        placeholder="选择计算函数" onChange={name => insert(`${name}()`, name.length + 1)} />
    </PropertyRow>
    <div className="metric-calculation-operators" role="group" aria-label="插入运算符">
      <span>运算符</span>
      <div>
        {formulaOperators.map(({symbol, text, label}) => <Button key={symbol} type="text" size="small" disabled={disabled}
          aria-label={`插入${label}`} title={label} onMouseDown={event => event.preventDefault()}
          onClick={() => insert(text)}>{symbol}</Button>)}
      </div>
    </div>
    {!expression.trim() && <p className="metric-calculation-summary">请输入公式。页面草稿保留当前口径。</p>}
  </div>;
}

type Props = {
  widget: PageWidget;
  fields: readonly MetricField[];
  disabled?: boolean;
  renderSharedPicker?: (binding: PageWidget, onChange: (patch: Partial<PageWidget>) => void) => ReactNode;
  onApply: (patch: Partial<PageWidget>) => void;
  renderSections?: (configuration: ReactNode, candidate: Partial<PageWidget> | null) => ReactNode;
};

function CommonCalculationFields({draft, fields, disabled, edit, onModeChange}: {
  draft: CommonCalculation;
  fields: readonly MetricField[];
  disabled: boolean;
  edit: (value: CommonCalculation, commit?: boolean) => void;
  onModeChange: (mode: CommonMode) => void;
}) {
  const numericFields = fields.filter(isNumericMetricField);
  const conditionalField = draft.mode === 'conditional' ? fields.find(field => field.field_name === draft.field) : undefined;
  const expression = metricCalculationExpression(draft, fields);
  const numericCondition = conditionalField && hasNumericMetricStorage(conditionalField);
  const invalidConditionValue = draft.mode === 'conditional' && numericCondition && Boolean(draft.value) && !expression;
  return <>
    <PropertyRow label="计算方式">
      <Select<CommonMode> value={draft.mode} options={modeOptions} disabled={disabled} onSelect={onModeChange} />
    </PropertyRow>
    {draft.mode === 'aggregate' && <>
      <PropertyRow label="数值字段">
        <Select<string, FieldOption> options={fieldOptions(numericFields)} value={draft.field || undefined} disabled={disabled} showSearch
          notFoundContent={numericFields.length ? undefined : '此来源暂无可汇总的数值字段'}
          filterOption={matchesField} placeholder="选择数值字段" onSelect={field => edit({...draft, field})} />
      </PropertyRow>
      <PropertyRow label="汇总方式">
        <Select value={draft.aggregate} options={numericAggregates} disabled={disabled}
          onSelect={aggregate => edit({...draft, aggregate})} />
      </PropertyRow>
    </>}
    {draft.mode === 'distinct' && <PropertyRow label="去重字段" hint="按字段原值去重，空值跳过。统计产线等业务对象时优先选唯一编号。">
      <Select<string, FieldOption> options={fieldOptions(fields)} value={draft.field || undefined} disabled={disabled} showSearch
        filterOption={matchesField} placeholder="选择去重字段" onSelect={field => edit({...draft, field})} />
    </PropertyRow>}
    {draft.mode === 'conditional' && <>
      <PropertyRow label="条件字段">
        <Select<string, FieldOption> options={fieldOptions(fields.filter(canCompareMetricField))} value={draft.field || undefined}
          disabled={disabled} showSearch filterOption={matchesField} placeholder="选择条件字段"
          onSelect={field => edit(field === draft.field ? draft : {...draft, field, operator: '==', value: ''})} />
      </PropertyRow>
      <PropertyRow label="比较方式" hint={draft.operator === '!=' ? '未填写此字段的记录也计入不等于。' : undefined}>
        <Select value={draft.operator} options={metricComparisonOptions(conditionalField)} disabled={disabled || !conditionalField}
          onSelect={operator => edit({...draft, operator})} />
      </PropertyRow>
      <PropertyRow label="比较值" hint={invalidConditionValue ? '请输入有效数值。' : undefined}>
        {conditionalField?.field_type === 'boolean'
          ? <Select value={draft.value || undefined} disabled={disabled} placeholder="选择是或否"
            options={[{value: 'True', label: '是'}, {value: 'False', label: '否'}]} onSelect={value => edit({...draft, value})} />
          : <Input value={draft.value} maxLength={128} disabled={disabled || !conditionalField}
            status={invalidConditionValue ? 'error' : undefined}
            inputMode={numericCondition ? 'decimal' : undefined}
            placeholder={numericCondition ? '输入数值' : '输入比较值'}
            onChange={event => edit({...draft, value: event.target.value}, false)}
            onBlur={event => edit({...draft, value: event.target.value})} />}
      </PropertyRow>
    </>}
    {draft.mode === 'ratio' && <>
      <OperandFields label="分子" operand={draft.numerator} fields={fields} disabled={disabled}
        onChange={numerator => edit({...draft, numerator})} />
      <OperandFields label="分母" operand={draft.denominator} fields={fields} disabled={disabled}
        onChange={denominator => edit({...draft, denominator})} />
    </>}
  </>;
}

function CalculationDraft({
  widget, fields, disabled = false, renderSharedPicker, onApply, renderSections, saved,
}: Props & {saved: MetricCalculation}) {
  const initialCategory = saved.mode === 'advanced' || saved.mode === 'shared' ? saved.mode : 'common';
  const [category, setCategory] = useState<Category>(initialCategory);
  const [commonMode, setCommonMode] = useState<CommonMode>(initialCategory === 'common' ? saved.mode as CommonMode : 'count');
  const [commonEdits, setCommonEdits] = useState<Partial<Record<CommonMode, CommonCalculation>>>({});
  const [advanced, setAdvanced] = useState<AdvancedCalculation>();

  const visibleFields = fields.filter(canUseMetricField);
  function commonDraft(mode: CommonMode): CommonCalculation {
    return commonEdits[mode] ?? (saved.mode === mode ? saved : newMetricCalculation(mode)) as CommonCalculation;
  }
  const common = commonDraft(commonMode);
  const savedExpression = widget.expression || metricCalculationExpression(saved, fields) || '';
  const formula: AdvancedCalculation = advanced ?? {mode: 'advanced', expression: savedExpression};
  const sameAsSaved = (calculation: CommonCalculation) => JSON.stringify(calculation) === JSON.stringify(saved);
  const commonCandidate = sameAsSaved(common) ? {} : metricCalculationPatch(common, widget, saved, fields);
  const formulaChanged = formula.expression.trim() !== savedExpression.trim();
  const formulaCandidate = formulaChanged ? metricCalculationPatch(formula, widget, saved, fields) : {};

  let candidate: Partial<PageWidget> | null;
  if (category === 'shared') {
    candidate = widget.sharedMetricId ? {} : null;
  } else if (category === 'advanced') {
    candidate = formulaCandidate;
  } else {
    candidate = commonCandidate;
  }

  function changeCategory(next: Category) {
    if (next === 'advanced' && !advanced && saved.mode !== 'advanced') {
      const copyShared = category === 'shared' && Boolean(widget.sharedMetricId);
      const commonExpression = sameAsSaved(common) ? savedExpression : metricCalculationExpression(common, fields);
      setAdvanced({
        mode: 'advanced',
        expression: (copyShared ? widget.expression : commonExpression) ?? '',
      });
    }
    setCategory(next);
  }

  function commitCommon(value: CommonCalculation) {
    if (disabled || sameAsSaved(value)) return;
    const patch = metricCalculationPatch(value, widget, saved, fields);
    if (patch) onApply(patch);
  }

  function editCommon(value: CommonCalculation, commit = true) {
    setCommonEdits(current => ({...current, [value.mode]: value}));
    if (commit) commitCommon(value);
  }

  const configuration = <section className="metric-calculation-workspace" aria-label="编辑指标口径" data-editor-escape-handled="">
    <div className="metric-calculation-configuration">
      <Segmented<Category> block className="metric-calculation-mode" aria-label="口径类别"
        value={category} options={categoryOptions.filter(option => option.value !== 'shared' || renderSharedPicker || saved.mode === 'shared')}
        disabled={disabled} onChange={changeCategory} />
      <div className="metric-calculation-fields">
        {category === 'common' && <CommonCalculationFields draft={common} fields={visibleFields} disabled={disabled}
          onModeChange={next => {setCommonMode(next); commitCommon(commonDraft(next));}} edit={editCommon} />}
        {category === 'advanced' && <AdvancedFormula expression={formula.expression} fields={visibleFields} disabled={disabled}
          onChange={expression => setAdvanced({...formula, expression})}
          onCommit={() => {if (!disabled && formulaChanged && formulaCandidate) onApply(formulaCandidate);}} />}
        {category === 'shared' && renderSharedPicker?.(widget, onApply)}
      </div>
      {widget.sharedMetricId && category !== 'shared' &&
        <p className="metric-calculation-summary">修改口径后，此组件使用独立指标。</p>}
    </div>
  </section>;
  return renderSections ? renderSections(configuration, candidate) : configuration;
}

function metricBaseline(widget: PageWidget): string {
  const {id, aggregate, measure, expression, sharedMetricId, sharedMetricVersion, sharedFields} = widget;
  return JSON.stringify([id, aggregate, measure, expression, sharedMetricId, sharedMetricVersion, sharedFields]);
}

export default function MetricCalculationEditor(props: Props) {
  const {widget, fields, disabled} = props;
  const saved = readMetricCalculation(widget, fields);
  const baseline = metricBaseline(widget);
  const previousBaseline = useRef(baseline);
  const expectedBaseline = useRef<string>();
  const [workspaceKey, setWorkspaceKey] = useState(0);
  useIsomorphicLayoutEffect(() => {
    if (baseline === previousBaseline.current) return;
    if (baseline !== expectedBaseline.current) setWorkspaceKey(key => key + 1);
    previousBaseline.current = baseline;
    expectedBaseline.current = undefined;
  }, [baseline]);

  function commit(patch: Partial<PageWidget>) {
    if (disabled) return;
    const next = metricBaseline({...widget, ...patch});
    if (next === baseline || next === expectedBaseline.current) return;
    expectedBaseline.current = next;
    props.onApply(patch);
  }

  return <CalculationDraft key={workspaceKey} {...props} saved={saved} onApply={commit} />;
}
