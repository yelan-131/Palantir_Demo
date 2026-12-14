/**
 * Start I/O after this commit's effect cleanups have run. An effect immediately
 * discarded by StrictMode or a route change never starts a request. No caching
 * across mounts, accounts or explicit refreshes.
 */
export function deferEffect(start: () => void | (() => void)): () => void {
  let cancelled = false;
  let cleanup: void | (() => void);
  queueMicrotask(() => {
    if (!cancelled) cleanup = start();
  });
  return () => {
    cancelled = true;
    cleanup?.();
  };
}
