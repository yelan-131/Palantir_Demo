import type { ReadOnlyFormProps, RecordFieldState } from '@/components/RecordDetail/ReadOnlyRecordForm';
import type { FieldDef } from '@/components/RecordDetail/RecordFormFields';
import { choiceLabel } from '@/utils/formControls';

export interface DisplayField {
  value?: unknown;
  enum_values?: unknown;
  ui_config?: Record<string, any> | null;
  value_labels?: Record<string, string>;
}

export function displayWorkflowValue(field: DisplayField, value: unknown): string {
  if (value == null || value === '') return '-';
  if (field.value_labels) {
    if (Array.isArray(value)) return value.map(item => field.value_labels![String(item)] ?? String(item)).join('、');
    if (String(value) in field.value_labels) return field.value_labels[String(value)];
  }
  if (field.enum_values) return choiceLabel(value, field.enum_values);
  if (typeof value === 'boolean') {
    const settings = field.ui_config?.typeSettings || {};
    return value ? settings.checkedText || '是' : settings.uncheckedText || '否';
  }
  if (Array.isArray(value)) return value.map(item => displayWorkflowValue(field, item)).join('、');
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

export type WorkflowAssignee = { id: number; name: string; username?: string | null };

export function currentAssigneeLabel(item: {
  status: string;
  current_assignees?: WorkflowAssignee[];
  workflow?: { current_assignees?: WorkflowAssignee[] } | null;
}) {
  const assignees = item.current_assignees || item.workflow?.current_assignees || [];
  if (!assignees.length) return item.status === 'done' ? '已完成' : '-';
  return assignees.map((assignee) => assignee.name || assignee.username || `用户 #${assignee.id}`).join('、');
}

export type WorkflowBusinessField = {
  field_name: string;
  label: string;
  value?: unknown;
  field_type?: string;
  control_type?: string | null;
  required?: boolean;
  enum_values?: Record<string, unknown> | null;
  ui_config?: Record<string, unknown> | null;
  value_labels?: Record<string, string>;
  visible?: boolean;
  masked?: boolean;
  copyMode?: RecordFieldState['copyMode'];
  copyText?: string;
  changed?: boolean;
  old_value?: unknown;
  previous_value?: unknown;
  before_value?: unknown;
  new_value?: unknown;
};

export function formatValue(value: unknown) {
  if (value === undefined || value === null || value === '') return '-';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

export function fieldOldValue(field: WorkflowBusinessField) {
  if ('old_value' in field) return field.old_value;
  if ('previous_value' in field) return field.previous_value;
  if ('before_value' in field) return field.before_value;
  return undefined;
}

export function fieldNewValue(field: WorkflowBusinessField) {
  if ('new_value' in field) return field.new_value;
  return field.value;
}

export function isChangedField(field: WorkflowBusinessField) {
  const oldValue = fieldOldValue(field);
  if (field.changed) return true;
  if (oldValue === undefined) return false;
  return formatValue(oldValue) !== formatValue(fieldNewValue(field));
}

// The inbox returns the permission-filtered values for each submission. A later
// revision of the same source record must never replace these values in an approval.
export function workflowFormData(
  fields: FieldDef[], submitted: WorkflowBusinessField[], recordId?: number,
): Pick<ReadOnlyFormProps, 'fields' | 'record' | 'labels' | 'previousValues'> {
  const submittedByName = new Map(submitted.map(field => [field.field_name, field]));
  const values: Record<string, unknown> = Object.create(null);
  const states: Record<string, RecordFieldState> = Object.create(null);
  const previousValues: Record<string, string> = Object.create(null);
  const labels: ReadOnlyFormProps['labels'] = Object.create(null);
  const visible: FieldDef[] = [];
  for (const field of fields) {
    const name = field.field_name;
    const entry = submittedByName.get(name);
    if (!entry || entry.visible === false) continue;
    const value = fieldNewValue(entry);
    const masked = isMaskedWorkflowField(entry);
    const copyRule = (entry.ui_config?.rules as { copyable?: {
      enabled?: boolean; conditions?: { strategy?: RecordFieldState['copyMode'] };
    } } | undefined)?.copyable;
    const copyMode = copyRule?.enabled === false ? 'disabled' : copyRule?.conditions?.strategy;
    states[name] = {
      masked, required: entry.required ?? field.required,
      copyMode: entry.copyMode ?? copyMode, copyText: entry.copyText,
    };
    values[name] = value;
    if (!masked) {
      if (entry.value_labels) labels[name] = entry.value_labels;
      if (isChangedField(entry)) previousValues[name] = displayWorkflowValue(entry, fieldOldValue(entry));
    }
    // A read-only table normally follows a live source. Approval shows only the submitted rows.
    visible.push(field.controlType === 'readonly-table' && field.typeSettings?.sourceFormId
      ? { ...field, typeSettings: { ...field.typeSettings, sourceFormId: undefined } }
      : field);
  }
  return { fields: visible, record: { ...values, id: recordId, _fieldStates: states }, labels, previousValues };
}

export function isMaskedWorkflowField(field: WorkflowBusinessField) {
  const value = fieldNewValue(field);
  return field.masked === true || (typeof value === 'string' && /(?:\*{4,}|•{4,})/.test(value));
}
