import { useSyncExternalStore } from 'react';

const compact = typeof window === 'undefined' ? undefined : window.matchMedia('(max-width: 1100px)');

function subscribe(notify: () => void) {
  compact?.addEventListener('change', notify);
  return () => compact?.removeEventListener('change', notify);
}

export function useCompactWorkspace() {
  return useSyncExternalStore(subscribe, () => compact?.matches ?? false, () => false);
}
