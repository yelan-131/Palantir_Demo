/** A transient outage can keep a previous result. Never fall back on a denied/invalid request. */
export function canKeepPreviousResult(error: unknown): boolean {
  const status = (error as { response?: { status?: number } } | null)?.response?.status;
  return status == null || status === 408 || status === 429 || status >= 500;
}

export interface QueryResult<T> {
  key: string;
  value: T;
}

/** Only reuse data from the same account and query, even before effects run. */
export function currentResult<T>(result: QueryResult<T> | undefined, key: string): T | undefined {
  return result?.key === key ? result.value : undefined;
}

/** Initial focus is not a return. A real return may dispatch both events in either order. */
export function onWindowReturn(refresh: () => void) {
  let away = false;
  const leave = () => { away = true; };
  const resume = () => {
    if (!away || document.hidden) return;
    away = false;
    refresh();
  };
  const visibility = () => document.hidden ? leave() : resume();
  window.addEventListener('blur', leave);
  window.addEventListener('focus', resume);
  document.addEventListener('visibilitychange', visibility);
  return () => {
    window.removeEventListener('blur', leave);
    window.removeEventListener('focus', resume);
    document.removeEventListener('visibilitychange', visibility);
  };
}
