import { createContext, useContext, useLayoutEffect, useState, type ReactNode } from 'react';
import { useLocation } from 'react-router-dom';

// Only applied controls and row IDs belong here. Never cache responses or edit drafts.
const ListMemory = createContext<Map<string, unknown> | null>(null);

/** For lists whose schema and permissions must be resolved before restoring controls. */
export function useListSnapshot<T>(key: string | undefined) {
  const memory = useContext(ListMemory);
  return {
    read: () => key ? memory?.get(key) as T | undefined : undefined,
    save: (value: T) => { if (key) memory?.set(key, value); },
    clear: () => { if (key) memory?.delete(key); },
  };
}

export function useListMemory<T>(key: string, initial: T | (() => T)) {
  const memory = useContext(ListMemory);
  const [value, setValue] = useState<T>(() => {
    if (memory?.has(key)) return memory.get(key) as T;
    return typeof initial === 'function' ? (initial as () => T)() : initial;
  });
  useLayoutEffect(() => { memory?.set(key, value); }, [memory, key, value]);
  return [value, setValue] as const;
}

type Offset = { x: number; y: number };
const scrollers = [
  '.content-surface', '.audit-event-table .ant-table-body', '.workflow-approval-list',
  '.identity-access-workspace .ant-tabs-tabpane-active .identity-record-scroll',
  '.mf-list-table .ant-table-body', '.object-browser .ant-table-content',
  '.data-center-workspace .ant-tabs-tabpane-active .ant-table-content',
];

function rememberScroll(main: HTMLElement, offsets: Map<string, Offset>) {
  const pending = new Map(offsets);
  const save = ({ target }: Event) => {
    if (!(target instanceof HTMLElement)) return;
    const selector = scrollers.find(item => target.matches(item));
    if (!selector || pending.has(selector)) return;
    if (target.scrollLeft || target.scrollTop) offsets.set(selector, { x: target.scrollLeft, y: target.scrollTop });
    else offsets.delete(selector);
  };
  main.addEventListener('scroll', save, true);
  // A new source may reuse the previous list DOM. Only reset its own first matching scroller.
  for (const selector of scrollers) {
    if (pending.has(selector)) continue;
    const node = main.querySelector<HTMLElement>(selector);
    if (node && scrollers.find(item => node.matches(item)) === selector) {
      // Browsers report zero for a hidden scroller even if it retained a larger offset.
      if (!node.clientHeight) pending.set(selector, { x: 0, y: 0 });
      else if (node.scrollTop || node.scrollLeft) node.scrollTop = node.scrollLeft = 0;
    }
  }

  // A lazy route and its first page can arrive separately. Never fight a user scroll.
  const observer = new MutationObserver(restore);
  const resize = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(restore);
  const observed = new Map<string, HTMLElement>();
  const stop = () => {
    pending.clear();
    observer.disconnect();
    resize?.disconnect();
    observed.clear();
    for (const event of inputs) main.removeEventListener(event, stop, true);
  };
  const inputs = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
  function restore() {
    if (main.querySelector('.shell-page-loading')) return;
    for (const [selector, offset] of pending) {
      const node = main.querySelector<HTMLElement>(selector);
      if (!node) continue;
      // A retained tab can become visible through CSS alone, without a child mutation.
      const previous = observed.get(selector);
      if (resize && previous !== node) {
        if (previous) resize.unobserve(previous);
        resize.observe(node);
        observed.set(selector, node);
      }
      if (!node.clientHeight) continue;
      node.scrollTop = offset.y;
      node.scrollLeft = offset.x;
      if (Math.abs(node.scrollTop - offset.y) < 1 && Math.abs(node.scrollLeft - offset.x) < 1) pending.delete(selector);
    }
    if (!pending.size) stop();
  }
  if (pending.size) {
    // Tab activation may only change an ancestor class before the scroller can match.
    observer.observe(main, { childList: true, subtree: true, attributeFilter: ['class'] });
    for (const event of inputs) main.addEventListener(event, stop, { capture: true, passive: true });
    // A slow request can outlive a timeout. Disconnect on success, user input or navigation.
    restore();
  }
  return () => {
    stop();
    main.removeEventListener('scroll', save, true);
  };
}

// The shell keys this boundary by tenant, account and effective roles.
export function ListMemoryProvider({ children }: { children: ReactNode }) {
  const [memory] = useState(() => new Map<string, unknown>());
  const [positions] = useState(() => new Map<string, Map<string, Offset>>());
  const { pathname, search } = useLocation();
  const params = new URLSearchParams(search);
  const list = pathname === '/data-center/objects'
    ? [pathname, params.get('view') || 'browse', params.get('objectType'), params.get('objectQuery'), params.get('objectPage'),
      params.has('objectInstance') || params.has('objectKey')]
    : [pathname, params.get('tab'), params.get('view'), params.get('source_form_id'), params.get('source_record_id')];
  const key = JSON.stringify(list);
  useLayoutEffect(() => {
    const main = document.getElementById('workspace-main');
    if (!main) return;
    const offsets = positions.get(key) ?? new Map<string, Offset>();
    positions.delete(key);
    positions.set(key, offsets);
    if (positions.size > 40) positions.delete(positions.keys().next().value!);
    return rememberScroll(main, offsets);
  }, [positions, key]);
  return <ListMemory.Provider value={memory}>{children}</ListMemory.Provider>;
}
