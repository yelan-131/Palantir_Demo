import { useSyncExternalStore } from 'react';

const media = typeof window === 'undefined' ? undefined : window.matchMedia?.('(prefers-reduced-motion: reduce)');

function subscribe(notify: () => void) {
  media?.addEventListener?.('change', notify);
  return () => media?.removeEventListener?.('change', notify);
}

const readPreference = () => media?.matches ?? false;
const serverPreference = () => true;

/** Keep JavaScript transitions in sync with changes to the operating system's motion setting. */
export function useReducedMotion() {
  return useSyncExternalStore(subscribe, readPreference, serverPreference);
}
