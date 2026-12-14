import { useLayoutEffect, useRef, type RefObject } from 'react';
import { useReducedMotion } from '@/hooks/useReducedMotion';
import type { PageDefinition } from './model';

const timing = { duration: 180, easing: 'cubic-bezier(.2,.8,.2,1)' };

function widgetPositions(page: HTMLElement) {
  const positions = new Map<string, { node: HTMLElement; x: number; y: number }>();
  page.querySelectorAll<HTMLElement>('.component-page-grid > .ant-row > .ant-col > [data-component-widget-id]').forEach(frame => {
    const node = frame.parentElement!;
    // Layout coordinates ignore scroll, canvas zoom and any unfinished transform.
    positions.set(frame.dataset.componentWidgetId!, { node, x: node.offsetLeft, y: node.offsetTop });
  });
  return positions;
}

export function useEditorMotion(
  page: RefObject<HTMLElement>, draft: PageDefinition | undefined, editing: boolean,
) {
  const reduced = useReducedMotion();
  const enabled = !reduced && editing;
  const previous = useRef<ReturnType<typeof widgetPositions>>();
  const moves = useRef<Animation[]>([]);

  useLayoutEffect(() => () => {
    previous.current = undefined;
    moves.current.forEach(animation => animation.cancel());
    moves.current = [];
  }, [enabled]);

  useLayoutEffect(() => {
    const before = previous.current;
    previous.current = undefined;
    if (!enabled || !before || !page.current) return;
    widgetPositions(page.current).forEach(({ node, x, y }, id) => {
      const old = before.get(id);
      if (!node.animate || (old && old.x === x && old.y === y)) return;
      const dx = old ? old.x - x : 0;
      const dy = old ? old.y - y : 6;
      // Across rows, hint at the direction without flying over unrelated data.
      const distance = Math.hypot(dx, dy);
      const scale = distance > 360 ? 36 / distance : 1;
      moves.current.push(node.animate([
        { transform: `translate(${dx * scale}px, ${dy * scale}px)`, opacity: old && scale === 1 ? 1 : .5 },
        { transform: 'none', opacity: 1 },
      ], timing));
    });
  }, [page, enabled, draft]);

  return (next: PageDefinition) => {
    if (!enabled || !draft || !page.current) return;
    // Text input and live resize never trigger layout measurements.
    if (draft.widgets.length === next.widgets.length && draft.widgets.every((widget, i) => next.widgets[i].id === widget.id)) return;
    moves.current.forEach(animation => animation.cancel());
    moves.current = [];
    previous.current = widgetPositions(page.current);
  };
}
