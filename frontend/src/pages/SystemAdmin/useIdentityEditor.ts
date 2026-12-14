import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { formSnapshot } from '@/hooks/useDiscardChanges';
import { useEditorExit } from '@/hooks/useEditorExit';

interface IdentityEditorOptions {
  tab: 'users' | 'roles' | 'orgs';
  open: boolean;
  busy: boolean;
  onDiscard: () => void;
}

// Compare only editable values. Ignore empty optional fields and changes reverted before leaving.
function changedFields(original: object, current: object) {
  const before = original as Record<string, unknown>;
  const after = current as Record<string, unknown>;
  return Object.keys({ ...before, ...after }).filter(key =>
    formSnapshot({ value: before[key] }) !== formSnapshot({ value: after[key] }));
}

// A directory has one active form. Use one blocker for row changes, tab changes and route exits.
export function useIdentityEditor({ tab, ...options }: IdentityEditorOptions) {
  const baseline = useRef<object>({});
  const [fields, setFields] = useState<string[]>([]);
  const dirty = fields.length > 0;
  const capture = (values: object) => {
    baseline.current = values;
    setFields([]);
  };
  const track = (values: object) => {
    const next = changedFields(baseline.current, values);
    setFields(previous => previous.length === next.length && next.every(field => previous.includes(field)) ? previous : next);
  };
  const fieldClass = (name: string) => fields.includes(name) ? 'identity-field-changed' : undefined;
  const guard = useEditorExit({
    ...options,
    dirty,
    changesRecord: search => new URLSearchParams(search).get('tab') !== tab,
  });
  const [updatedId, markUpdated] = useState<number>();
  useEffect(() => {
    if (updatedId === undefined) return;
    const timer = window.setTimeout(() => markUpdated(undefined), 900);
    return () => window.clearTimeout(timer);
  }, [updatedId]);

  return { ...guard, dirty, capture, track, fieldClass, updatedId, markUpdated };
}

export function useInspectorFocus(id: number | undefined, editing: boolean) {
  const panel = useRef<HTMLElement>(null);
  const previousEdit = useRef<number>();
  useLayoutEffect(() => {
    const previous = previousEdit.current;
    previousEdit.current = editing ? id : undefined;
    if (editing) {
      const target = panel.current?.querySelector<HTMLElement>('.ant-tabs-tabpane-active [data-edit-entry]');
      const group = target?.closest('details');
      if (group) group.open = true;
      target?.focus();
    } else if (id !== undefined && previous === id) {
      panel.current?.querySelector<HTMLElement>('[data-edit-trigger]')?.focus({ preventScroll: true });
    }
  }, [id, editing]);
  return panel;
}
