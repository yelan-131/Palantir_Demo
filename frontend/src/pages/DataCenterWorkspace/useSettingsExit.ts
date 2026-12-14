import { createContext, useContext, useLayoutEffect, useState, type Dispatch, type SetStateAction } from 'react';
import { useEditorExit } from '@/hooks/useEditorExit';

type FieldState = { dirty: boolean; busy: boolean };
type States = Record<string, FieldState>;
export const SettingsExit = createContext<{
  setFields: Dispatch<SetStateAction<States>>;
  select: (action: () => void) => void;
} | null>(null);

// One route blocker for the entire modal, including independently saved subforms.
export function useSettingsExit() {
  const [fields, setFields] = useState<States>({});
  const [open, setOpen] = useState(true);
  const busy = Object.values(fields).some(field => field.busy);
  const guard = useEditorExit({
    open, busy, dirty: Object.values(fields).some(field => field.dirty),
    changesRecord: () => true, onDiscard: () => setOpen(false),
  });
  return { ...guard, open, busy, context: { setFields, select: guard.requestDiscard } };
}

export function useSettingState(key: string, dirty: boolean, busy: boolean) {
  const setFields = useContext(SettingsExit)?.setFields;
  useLayoutEffect(() => {
    if (!setFields || (!dirty && !busy)) return;
    setFields(previous => ({ ...previous, [key]: { dirty, busy } }));
    return () => setFields(previous => {
      const next = { ...previous };
      delete next[key];
      return next;
    });
  }, [key, setFields, dirty, busy]);
}

// The standalone mapping page shares the fields but owns its own navigation.
export function useSettingSwitch() {
  return useContext(SettingsExit)?.select ?? ((action: () => void) => action());
}
