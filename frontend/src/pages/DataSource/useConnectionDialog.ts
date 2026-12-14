import { useState } from 'react';
import { useLocation } from 'react-router-dom';
import { useEditorExit } from '@/hooks/useEditorExit';

// Only the mounted editor registers a router blocker. Keep it mounted during exit.
export function useConnectionDialog(dirty: boolean, busy: boolean, afterClose: () => void) {
  const [open, setOpen] = useState(true);
  const { search } = useLocation();
  const close = () => setOpen(false);
  const guard = useEditorExit({
    open, dirty, busy, onDiscard: close, onLeave: close,
    changesRecord: next => next !== search,
  });
  const dismissible = !busy && !guard.confirming;
  return {
    ...guard,
    close,
    modalProps: {
      open,
      afterClose,
      onCancel: guard.requestClose,
      closable: { disabled: !dismissible },
      keyboard: dismissible,
      maskClosable: dismissible,
    },
  };
}
