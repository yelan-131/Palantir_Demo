type Values = Record<string, unknown>;
type Policies = Record<string, {visible?: boolean; masked?: boolean; readonly?: boolean}>;

export interface RecordEditSource {
  data: Values;
  field_states?: Policies;
  row_version?: number;
  detail_row_ids?: Record<string, number[]>;
}

export interface RecordRevision {
  expected_row_version: number;
  detail_row_ids?: Record<string, Array<number | null>>;
  deleted_detail_row_ids?: Record<string, number[]>;
}

const unavailable = (state?: Policies[string]) => state?.visible === false || state?.masked;
const validId = (id: unknown): id is number => typeof id === 'number' && Number.isSafeInteger(id) && id > 0;
const invalidRows = () => new Error('明细行标识不完整，请重新打开记录后再编辑');

// Keep identity outside Ant Form. Each table operation supplies the *previous*
// position of every surviving row, even when two rows have identical values.
export type RowOrderChange = (order: Array<number | null>) => void;

function trackRows(original: unknown, initial: number[]) {
  const rows = original ?? [];
  if (!Array.isArray(rows) || !Array.isArray(initial) || initial.length !== rows.length
      || !initial.every(validId) || new Set(initial).size !== initial.length) throw invalidRows();
  let ids: Array<number | null> = [...initial];
  let edited = false;
  const onOrderChange: RowOrderChange = order => {
    const existing = order.filter(index => index !== null);
    if (new Set(existing).size !== existing.length
        || existing.some(index => !Number.isInteger(index) || index < 0 || index >= ids.length)) throw invalidRows();
    ids = order.map(index => index === null ? null : ids[index]);
    edited = true;
  };
  return {
    onOrderChange,
    changes(value: unknown) {
      if (!edited) return;
      if (!Array.isArray(value) || value.length !== ids.length) throw invalidRows();
      if (ids.length === initial.length && ids.every((id, index) => id === initial[index])
          && JSON.stringify(value) === JSON.stringify(rows)) return;
      const retained = new Set(ids);
      return {ids: [...ids], removed: initial.filter(id => !retained.has(id))};
    },
  };
}

type EditField = {field_name: string; controlType?: string; ui_config?: Record<string, unknown> | null};

export function beginRecordEdit(source: RecordEditSource, fields: EditField[] = []) {
  const version = source.row_version;
  if (version == null && !Object.keys(source.detail_row_ids ?? {}).length) return undefined;
  if (!validId(version)) throw invalidRows();
  const details = new Map<string, ReturnType<typeof trackRows>>();
  for (const [name, ids] of Object.entries(source.detail_row_ids ?? {})) {
    if (!unavailable(source.field_states?.[name])) details.set(name, trackRows(source.data[name], ids));
  }
  // A hidden detail can be absent from both data and field_states. Only a
  // projected ID list (including []) establishes that its rows can be edited.
  const withheld = new Set(fields.filter(field =>
    (field.controlType ?? field.ui_config?.controlType) === 'editable-table' && !details.has(field.field_name)
  ).map(field => field.field_name));

  function visible(values: Values, states?: Policies) {
    return Object.fromEntries(Object.entries(values).filter(([name]) =>
      !withheld.has(name) && !unavailable(source.field_states?.[name]) && !unavailable(states?.[name])));
  }

  return {
    details,
    withheld,
    visible,
    // Preview responses have no row identities. Never replace in-progress
    // editable tables with anonymous arrays copied back from rule evaluation.
    previewResult(values: Values) {
      return Object.fromEntries(Object.entries(values).filter(([name]) => !details.has(name) && !withheld.has(name)));
    },
    update(values: Values, states?: Policies) {
      const data = visible(values, states);
      const revision: RecordRevision = {expected_row_version: version};
      for (const name of Object.keys(data)) {
        if (states?.[name]?.readonly ?? source.field_states?.[name]?.readonly) {
          delete data[name];
          continue;
        }
        const field = details.get(name);
        if (!field) continue;
        const changes = field.changes(data[name]);
        if (!changes) {
          delete data[name];
          continue;
        }
        (revision.detail_row_ids ??= {})[name] = changes.ids;
        (revision.deleted_detail_row_ids ??= {})[name] = changes.removed;
      }
      return {data, revision};
    },
  };
}

export type RecordEditor = ReturnType<typeof beginRecordEdit>;
