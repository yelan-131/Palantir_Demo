import type { ReactNode } from 'react';
import FormLayout from '@/components/FormLayout';
import { normalizeFormAppearance } from '@/components/FormLayout/formAppearance';
import type { PlatformForm, PlatformFormField } from '@/services/api';
import type { FormLayoutNode } from '@/utils/formLayout';
import type { ControlSettings } from '@/utils/formControls';

export interface FieldDef {
  field_name: string;
  label: string;
  field_type: string;
  required: boolean;
  searchable: boolean;
  sortable: boolean;
  visible_in_list: boolean;
  visible_in_form: boolean;
  enum_values?: string | string[] | Record<string, unknown> | null;
  relation_config?: string;
  defaultValue?: unknown;
  generated_code?: boolean;
  skipOnCopy?: boolean;
  controlType?: string;
  typeSettings?: ControlSettings;
  placeholder?: string;
  helpText?: string;
}

export function mapPlatformField(field: PlatformFormField): FieldDef {
  const ui = (field.ui_config || {}) as Record<string, any>;
  const encoding = field.encoding_rule || ui.encodingRule || {};
  const codeField = field.business_type === 'code' || field.control_type === 'code'
    || field.field_type === 'code' || ui.businessType === 'code' || ui.controlType === 'code' || ui.encodingRule;
  const autoNumbered = Boolean(codeField && encoding.enabled !== false && encoding.generationMode !== 'manual');
  return {
    field_name: field.field_name,
    label: field.label,
    field_type: ui.controlType === 'relation' ? 'relation' : field.field_type,
    required: field.required,
    searchable: field.searchable,
    sortable: field.sortable,
    visible_in_list: field.visible_in_list,
    visible_in_form: field.visible_in_form,
    defaultValue: ui.defaultRule?.enabled === false || ui.defaultRule?.conditions?.length ? undefined : field.default_value,
    enum_values: field.enum_values,
    controlType: ui.controlType === 'field' ? undefined : ui.controlType,
    typeSettings: ui.typeSettings,
    placeholder: ui.placeholder,
    helpText: ui.helpText,
    relation_config: typeof ui.relation_config === 'object' ? JSON.stringify(ui.relation_config) : ui.relation_config,
    generated_code: autoNumbered && !(encoding.allowManualOverride || encoding.allow_manual_override),
    skipOnCopy: autoNumbered || Boolean(ui.rules?.unique?.enabled || ui.computed || ui.controlType === 'upload'
      || field.business_type === 'attachment' || ui.businessType === 'attachment'),
  };
}

function isWideFormField(field: FieldDef) {
  return ['text', 'json'].includes(field.field_type) || ['textarea', 'upload', 'editable-table', 'readonly-table'].includes(field.controlType || '')
    || field.field_name.toLowerCase().includes('remark');
}

const defaultWidgetTypes: Record<string, string> = {
  enum: 'select', boolean: 'switch', date: 'datetime', datetime: 'datetime', text: 'textarea',
  int: 'number', integer: 'number', float: 'number', decimal: 'number', number: 'number',
};

export function fieldWidgetType(field: FieldDef) {
  return field.controlType || defaultWidgetTypes[field.field_type] || 'text';
}

export function visibleDetailFields(fields: FieldDef[], states?: Record<string, { visible?: boolean }>) {
  return fields.filter(({ field_name: name, visible_in_form }) =>
    visible_in_form !== false && !name.startsWith('_') &&
    (!states || (Object.prototype.hasOwnProperty.call(states, name) && states[name]?.visible !== false)));
}

export function publishedFormLayout(config: PlatformForm['config']) {
  const tree = config?.formLayout as { version?: number; nodes?: FormLayoutNode[] } | undefined;
  const canvas = config?.canvasSettings as { gap?: number } | undefined;
  return {
    layout: tree?.version === 2 && Array.isArray(tree.nodes) ? tree.nodes : null,
    gap: Number(canvas?.gap) || 12,
    appearance: normalizeFormAppearance(config?.formAppearance),
  };
}

export type PublishedFormLayout = ReturnType<typeof publishedFormLayout>;

interface RecordFormFieldsProps {
  fields: FieldDef[];
  layout: FormLayoutNode[] | null;
  gap: number;
  renderField: (field: FieldDef, node?: FormLayoutNode) => ReactNode;
}

/** Both editing and viewing use the published layout, with the same fallback for older forms. */
export default function RecordFormFields({ fields, layout, gap, renderField }: RecordFormFieldsProps) {
  if (layout) {
    const byName = new Map(fields.map(field => [field.field_name, field]));
    return <FormLayout nodes={layout} gap={gap} isFieldVisible={name => byName.has(name)} renderField={node => {
      const field = node.fieldName && byName.get(node.fieldName);
      return field ? renderField(field, node) : null;
    }} />;
  }
  return <div className="mf-canon-form-grid">
    {fields.map(field => (
      <div key={field.field_name} className={isWideFormField(field) ? 'is-wide' : undefined}>
        {renderField(field)}
      </div>
    ))}
  </div>;
}
