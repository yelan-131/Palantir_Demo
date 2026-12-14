import dayjs from 'dayjs';
import type { FormLayoutNode } from './formLayout';
import type { RecordEditor, RecordEditSource } from './recordEdit';

type Field = {
  field_name: string;
  field_type?: string;
  controlType?: string;
  typeSettings?: { dateMode?: string };
  visible_in_form?: boolean;
  generated_code?: boolean;
};
type States = RecordEditSource['field_states'];
type Values = Record<string, unknown>;

const wideControls = new Set([
  'editabletable', 'readonlytable', 'table', 'subtable', 'detailtable',
  'upload', 'attachment', 'fileupload', 'richtext',
]);
const needsWidth = (type?: string) => wideControls.has(type?.toLowerCase().replace(/[-_]/g, '') ?? '');

function editable(field: Field, states: States) {
  const state = states?.[field.field_name];
  return field.visible_in_form !== false && !field.field_name.startsWith('_')
    && !field.generated_code && field.controlType !== 'readonly-text' && field.controlType !== 'readonly-table'
    && state?.visible !== false && !state?.masked && !state?.readonly;
}

/** Decide once when opening the editor. A rule preview should never move an open form. */
export function recordFormPresentation(
  fields: readonly Field[], layout?: readonly FormLayoutNode[] | null,
  states?: States, withheld?: ReadonlySet<string>,
): 'drawer' | 'modal' {
  if (layout?.some(node => node.kind !== 'field' && node.kind !== 'divider')) return 'modal';
  const placements = layout && new Map(layout.filter(node => node.kind === 'field').map(node => [node.fieldName, node]));
  const inputs = new Set<string>();
  for (const field of fields) {
    const name = field.field_name;
    if (withheld?.has(name) || (placements && !placements.has(name)) || field.visible_in_form === false) continue;
    // A conditional table may become visible later. Reserve its space from the start.
    if (needsWidth(field.controlType) || needsWidth(field.field_type) || (!field.controlType && field.field_type === 'json')) return 'modal';
    if (editable(field, states) && !(states?.[name]?.readonly ?? placements?.get(name)?.readonly)) inputs.add(name);
  }
  return inputs.size <= 8 ? 'drawer' : 'modal';
}

// Compare the same local calendar values the form submits, before JSON can turn Dayjs into UTC.
function normalized(value: unknown, field: Field): unknown {
  if (value == null || value === '') return null;
  if (Array.isArray(value)) return value.length ? value.map(item => normalized(item, field)) : null;
  const mode = field.typeSettings?.dateMode;
  const dateField = field.field_type === 'date' || field.field_type === 'datetime' || field.controlType === 'datetime';
  if (dayjs.isDayjs(value) || (dateField && typeof value === 'string' && /^\d{4}-\d\d-\d\d/.test(value))) {
    const date = dayjs(value);
    const withTime = mode ? mode === 'datetime' : field.field_type === 'datetime';
    return date.isValid() ? date.format(withTime ? 'YYYY-MM-DDTHH:mm:ss' : 'YYYY-MM-DD') : String(value);
  }
  if (typeof value === 'object') {
    const object = value as Values;
    return Object.fromEntries(Object.keys(object).sort().flatMap(key => {
      const item = normalized(object[key], field);
      return item == null ? [] : [[key, item]];
    }));
  }
  return value;
}

/** Capture a detached baseline even if a control later mutates its rows in place. */
export function recordFormSnapshot(values: Values, fields: readonly Field[]): string {
  return JSON.stringify(Object.fromEntries(fields.map(field => [
    field.field_name, normalized(values[field.field_name], field),
  ])));
}

export function changedRecordFieldNames(
  baseline: string, values: Values, fields: readonly Field[], states?: States, editor?: RecordEditor,
  typed?: ReadonlySet<string>,
): string[] {
  if (!baseline) return [];
  const original = JSON.parse(baseline) as Values;
  const visible = editor?.visible(original, states) ?? original;
  const changed = new Set<string>();
  for (const field of fields) {
    const name = field.field_name;
    // Only the discard guard supplies typed keys. A rule may lock or temporarily
    // hide a control while Ant still retains its value for the next reveal.
    const retained = typed?.has(name) && !states?.[name]?.masked && !editor?.withheld.has(name)
      && Object.prototype.hasOwnProperty.call(values, name);
    if (!retained && (!editable(field, states) || !Object.prototype.hasOwnProperty.call(visible, name))) continue;
    if (JSON.stringify(original[name]) !== JSON.stringify(normalized(values[name], field))) {
      changed.add(name);
      continue;
    }
    // Deleting and re-adding identical rows changes their persisted identities.
    const detail = editor?.details.get(name);
    if (detail) {
      try {
        if (detail.changes(values[name])) changed.add(name);
      } catch {
        // Leave malformed row identities to save-time validation, without discarding the edit.
        changed.add(name);
      }
    }
  }
  return [...changed];
}

export function hasRecordFormChanges(
  baseline: string, values: Values, fields: readonly Field[], states?: States, editor?: RecordEditor,
  typed?: ReadonlySet<string>,
): boolean {
  return changedRecordFieldNames(baseline, values, fields, states, editor, typed).length > 0;
}
