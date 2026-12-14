import { useLayoutEffect, useRef } from 'react';
import type { LibraryApp } from '../components/ShellNavigation';
import { useReducedMotion } from './useReducedMotion';

/** Follow committed selections, including keyboard navigation and changes to pinned apps. */
export function useShellRailMotion(activeKey: string, library: readonly LibraryApp[], isAdmin: boolean) {
  const shellRef = useRef<HTMLElement>(null);
  const reduced = useReducedMotion();

  useLayoutEffect(() => {
    const rail = shellRef.current?.querySelector<HTMLElement>('.shell-rail-scroll');
    if (!rail) return;
    const selected = !reduced && rail.querySelector<HTMLElement>('.shell-rail-button[aria-current="page"]');
    if (!selected || selected.offsetParent !== rail) {
      // The account button lives outside this scroller and has its own selected state.
      rail.removeAttribute('data-rail-marker');
      rail.style.removeProperty('--shell-rail-y');
      return;
    }
    // The marker and button share scroll coordinates. No scroll handler or frame loop.
    rail.style.setProperty('--shell-rail-y', `${selected.offsetTop}px`);
    rail.setAttribute('data-rail-marker', '');
  }, [activeKey, library, isAdmin, reduced]);

  return shellRef;
}
