import { useLayoutEffect, useState, type RefObject } from 'react';

export function useVisibleElementWidth(ref: RefObject<HTMLElement>): number {
  const [width, setWidth] = useState(0);

  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;

    const measure = () => {
      const nextWidth = element.clientWidth;
      // Inactive tab panels report zero while their contents stay mounted.
      if (nextWidth > 0) setWidth(nextWidth);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);

  return width;
}
