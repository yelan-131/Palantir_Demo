import { useEffect, useRef } from 'react';
import { useBlocker } from 'react-router-dom';
import { message } from 'antd';
import { useDiscardChanges } from './useDiscardChanges';

type EditorExitOptions = Omit<Parameters<typeof useDiscardChanges>[0], 'onContinue'> & {
  changesRecord?: (search: string) => boolean;
  onLeave?: () => void;
  confirmingLocally?: boolean;
};

/** Keep the current URL and editor mounted until the user resolves a navigation request. */
export function useEditorExit({ changesRecord, onLeave, confirmingLocally, ...options }: EditorExitOptions) {
  const { open, busy, dirty } = options;
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    open && (busy || dirty) && (currentLocation.pathname !== nextLocation.pathname || Boolean(changesRecord?.(nextLocation.search)))
  );
  const pending = useRef<Extract<typeof blocker, { state: 'blocked' }>>();
  const guard = useDiscardChanges({
    ...options,
    onContinue() {
      pending.current?.reset();
      pending.current = undefined;
    },
  });

  useEffect(() => {
    if (blocker.state !== 'blocked') {
      pending.current = undefined;
      return;
    }
    // Do not turn a close confirmation already on screen into a different action.
    if (busy || confirmingLocally || (guard.confirming && !pending.current)) {
      blocker.reset();
      if (busy) message.info('正在保存，请稍后再切换。');
      return;
    }
    const alreadyAsked = Boolean(pending.current);
    pending.current = blocker;
    if (!alreadyAsked) guard.requestDiscard(() => {
      const next = pending.current;
      pending.current = undefined;
      if (next) {
        onLeave?.();
        next.proceed();
      }
    }, '离开后，本次填写的内容将丢失。');
  }, [blocker]);

  return guard;
}
