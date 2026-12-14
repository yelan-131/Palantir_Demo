import { Button, Modal, theme } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';

interface GuardOptions {
  open: boolean;
  dirty: boolean;
  busy: boolean;
  onDiscard: () => void;
  onContinue?: () => void;
}

interface ExitRequest {
  action?: () => void;
  description?: string;
}

export function DiscardChangesDialog({ open, busy, description, onContinue, onDiscard, onResume }: {
  open: boolean;
  busy?: boolean;
  description?: string;
  onContinue: () => void;
  onDiscard: () => void;
  onResume: () => void;
}) {
  const { token } = theme.useToken();
  const continueButton = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  return <Modal
    open={open} centered width={400} zIndex={token.zIndexPopupBase + 200}
    title="还有未保存的修改" onCancel={onContinue} focusTriggerAfterClose={false}
    afterOpenChange={visible => {
      if (visible) continueButton.current?.focus({ preventScroll: true });
      else onResume();
    }}
    footer={<>
      <Button danger disabled={busy} onClick={onDiscard}>放弃修改</Button>
      <Button type="primary" ref={continueButton} onClick={onContinue}>继续编辑</Button>
    </>}
  >
    <p>{description || '放弃后，本次填写的内容将丢失。'}</p>
  </Modal>;
}

export function useDiscardChanges({ open, dirty, busy, onDiscard, onContinue }: GuardOptions) {
  const [pending, setPending] = useState<ExitRequest>();
  const confirming = open && !!pending;
  const lastField = useRef<HTMLElement | null>(null);
  const resume = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!open) {
      setPending(undefined);
      lastField.current = resume.current = null;
      return;
    }
    if (confirming) return;
    function remember(event?: Event) {
      const el = event?.target ?? document.activeElement;
      if (el && el instanceof HTMLElement && el.matches('input, textarea, [role="combobox"], [role="switch"], [contenteditable="true"]')) {
        lastField.current = el;
      }
    }
    // A field with autoFocus may already have focus before this effect subscribes.
    remember();
    document.addEventListener('focusin', remember);
    document.addEventListener('input', remember);
    return () => {
      document.removeEventListener('focusin', remember);
      document.removeEventListener('input', remember);
    };
  }, [open, confirming]);

  useEffect(() => {
    if (!open || (!dirty && !busy)) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [open, dirty, busy]);

  function requestDiscard(action?: () => void, description?: string) {
    if (busy || confirming) return;
    if (!open || !dirty) (action ?? onDiscard)();
    else setPending({ action, description });
  }

  return {
    confirming,
    requestClose: () => requestDiscard(),
    requestDiscard,
    discardDialog: <DiscardChangesDialog open={confirming} busy={busy} description={pending?.description}
      onContinue={() => {
        resume.current = lastField.current;
        setPending(undefined);
        onContinue?.();
      }}
      onResume={() => {
        const field = resume.current;
        if (open && field?.isConnected) {
          // A sibling tab may now be active in the same preserved form.
          const target = field.getClientRects().length ? field : field.closest('.ant-tabs')
            ?.querySelector<HTMLElement>('.ant-tabs-tabpane-active [data-edit-entry], [role="tab"][aria-selected="true"]');
          target?.focus({ preventScroll: true });
        }
        resume.current = null;
      }}
      onDiscard={() => {
        if (!pending || busy || !open) return;
        setPending(undefined);
        (pending.action ?? onDiscard)();
      }}
    />,
  };
}

// Snapshot plain form values after defaults and dependent fields have been applied.
export function formSnapshot(values: object) {
  return JSON.stringify(values, (_, value) => {
    if (value == null || value === '' || (Array.isArray(value) && !value.length)) return undefined;
    if (typeof value === 'object' && !Array.isArray(value)) {
      return Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]]));
    }
    return value;
  });
}

export function useFormChanges() {
  const baseline = useRef('');
  const [dirty, setDirty] = useState(false);
  const capture = useCallback((values: object) => {
    baseline.current = formSnapshot(values);
    setDirty(false);
  }, []);
  const track = useCallback((values: object) => setDirty(formSnapshot(values) !== baseline.current), []);
  return { dirty, capture, track };
}
