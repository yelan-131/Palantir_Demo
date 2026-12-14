import {useCallback, useLayoutEffect, useRef, type DragEvent} from 'react';
import './dragMotion.css';

/** Keep transient drag feedback out of the draft and avoid re-rendering charts on dragover. */
export function useComponentDrag(enabled: boolean) {
  const source = useRef<HTMLElement>();
  const target = useRef<HTMLElement>();

  const clearTarget = useCallback(() => {
    if (target.current) delete target.current.dataset.componentDrop;
    target.current = undefined;
  }, []);

  const finish = useCallback(() => {
    clearTarget();
    if (source.current) {
      delete source.current.dataset.componentDragging;
      delete source.current.dataset.editorEscapeHandled;
    }
    source.current = undefined;
  }, [clearTarget]);

  useLayoutEffect(() => {
    if (!enabled) return;
    window.addEventListener('blur', finish);
    return () => {
      window.removeEventListener('blur', finish);
      finish();
    };
  }, [enabled, finish]);

  const start = (event: DragEvent<HTMLButtonElement>, id: string) => {
    finish();
    event.dataTransfer.setData('component/id', id);
    event.dataTransfer.effectAllowed = 'move';
    const frame = event.currentTarget.closest<HTMLElement>('[data-component-widget-id]');
    if (!frame) return;
    source.current = frame;
    frame.dataset.componentDragging = '';
    frame.dataset.editorEscapeHandled = '';
  };

  const over = (event: DragEvent<HTMLElement>) => {
    if (!enabled) return;
    event.preventDefault();
    const frame = event.currentTarget;
    if (!source.current || frame === target.current) return;
    clearTarget();
    if (frame === source.current) return;
    // moveWidget inserts at the target's original index after removing the source.
    const forward = source.current.compareDocumentPosition(frame) & Node.DOCUMENT_POSITION_FOLLOWING;
    frame.dataset.componentDrop = forward ? 'after' : 'before';
    target.current = frame;
  };

  const leave = (event: DragEvent<HTMLElement>) => {
    if (event.currentTarget !== target.current) return;
    if (event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget)) return;
    clearTarget();
  };

  return {start, over, leave, finish};
}
