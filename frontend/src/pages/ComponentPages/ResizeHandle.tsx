import React, {useCallback, useLayoutEffect, useRef} from 'react';
import type {PageWidget} from './model';

type ResizePatch = Partial<Pick<PageWidget, 'customWidth' | 'customHeight'>>;
type ResizeEvent = React.PointerEvent<HTMLButtonElement>;
interface ResizeSession {
  handle: HTMLButtonElement;
  pointerId: number;
  card: HTMLElement;
  column: HTMLElement;
  x: number;
  y: number;
  width: number;
  height: number;
  scale: number;
  initial: {flex: string; maxWidth: string; height: string};
  size?: ResizePatch;
}

export default function ResizeHandle({title, onCommit}: {title: string; onCommit: (size: ResizePatch) => void}) {
  const drag = useRef<ResizeSession>();

  const reset = useCallback(() => {
    const state = drag.current;
    if (!state) return;
    drag.current = undefined;
    const {handle, pointerId, column, card, initial} = state;
    window.removeEventListener('blur', reset);
    delete handle.dataset.editorEscapeHandled;
    delete card.dataset.resizeSize;
    column.style.flex = initial.flex;
    column.style.maxWidth = initial.maxWidth;
    card.style.height = initial.height;
    if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId);
  }, []);
  useLayoutEffect(() => reset, [reset]);

  const start = (event: ResizeEvent) => {
    if (event.button !== 0 || drag.current) return;
    event.preventDefault();
    event.stopPropagation();
    const handle = event.currentTarget;
    const card = handle.closest<HTMLElement>('[data-component-widget-id]');
    const column = card?.parentElement;
    if (!card || !column) return;
    const width = column.offsetWidth;
    const height = card.offsetHeight;
    drag.current = {
      handle, pointerId: event.pointerId, card, column, width, height,
      x: event.clientX, y: event.clientY, scale: card.getBoundingClientRect().width / card.offsetWidth || 1,
      initial: {flex: column.style.flex, maxWidth: column.style.maxWidth, height: card.style.height},
    };
    // The editor listens for Escape in the capture phase. Keep this gesture local.
    handle.dataset.editorEscapeHandled = '';
    handle.focus({preventScroll: true});
    handle.setPointerCapture(event.pointerId);
    window.addEventListener('blur', reset);
    card.dataset.resizeSize = `${width} × ${height} px`;
  };

  const move = (event: ResizeEvent) => {
    const state = drag.current;
    if (!state || state.pointerId !== event.pointerId) return;
    const {column, card, initial} = state;
    const available = column.parentElement?.clientWidth ?? 3840;
    const dx = Math.round((event.clientX - state.x) / state.scale);
    const dy = Math.round((event.clientY - state.y) / state.scale);
    const width = Math.min(3840, available, Math.max(160, state.width + dx));
    const height = Math.min(3000, Math.max(120, state.height + dy));
    const size: ResizePatch = {};
    if (dx && width >= 160 && width !== state.width) {
      size.customWidth = width;
      column.style.flex = `0 0 ${width}px`;
      column.style.maxWidth = '100%';
    } else if (state.size?.customWidth != null) {
      column.style.flex = initial.flex;
      column.style.maxWidth = initial.maxWidth;
    }
    if (dy && height !== state.height) {
      size.customHeight = height;
      card.style.height = `${height}px`;
    } else if (state.size?.customHeight != null) {
      card.style.height = initial.height;
    }
    state.size = Object.keys(size).length ? size : undefined;
    card.dataset.resizeSize = `${size.customWidth ?? state.width} × ${size.customHeight ?? state.height} px`;
  };

  const finish = (event: ResizeEvent, commit = false) => {
    const state = drag.current;
    if (!state || state.pointerId !== event.pointerId) return;
    reset();
    if (commit && state.size) onCommit(state.size);
  };

  return <button type="button" className="component-resize-handle" aria-label={`调整${title}大小`}
    title="拖拽调整宽度和高度，Esc 取消" onClick={event => event.stopPropagation()}
    onPointerDown={start} onPointerMove={move} onPointerUp={event => finish(event, true)}
    onPointerCancel={event => finish(event)} onLostPointerCapture={event => finish(event)}
    onKeyDown={event => {
      if (event.key !== 'Escape' || !drag.current) return;
      event.preventDefault();
      event.stopPropagation();
      reset();
    }} />;
}
