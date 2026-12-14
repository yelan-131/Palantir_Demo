import { useEffect, useRef, useState } from 'react';
import { previewData } from '@/services/api';

type Source = { id: number; name: string };
type Preview = Source & { open: boolean } & (
  | { status: 'loading' | 'failed' }
  | { status: 'ready'; columns: string[]; rows: Record<string, unknown>[] }
);

export function useSourcePreview() {
  const [preview, setPreview] = useState<Preview>();
  const revision = useRef(0);
  useEffect(() => () => { revision.current++; }, []);

  const show = async ({ id, name }: Source) => {
    const request = ++revision.current;
    const source = { id, name, open: true };
    // Replace the entire snapshot, including both views, before starting the read.
    setPreview({ ...source, status: 'loading' });
    try {
      const { data } = await previewData(id, 50);
      if (request !== revision.current) return;
      const rows = Array.isArray(data) ? data : data?.rows;
      const columns = Array.isArray(data) ? Object.keys(data[0] ?? {}) : data?.columns;
      if (!Array.isArray(rows) || !rows.every(row => row && typeof row === 'object' && !Array.isArray(row)) ||
          !Array.isArray(columns) || !columns.every(key => typeof key === 'string')) {
        setPreview({ ...source, status: 'failed' });
        return;
      }
      setPreview({ ...source, status: 'ready', columns, rows });
    } catch {
      if (request === revision.current) setPreview({ ...source, status: 'failed' });
    }
  };

  return {
    preview,
    show,
    close: () => {
      revision.current++;
      setPreview(current => current && { ...current, open: false });
    },
    afterClose: () => setPreview(current => current?.open ? current : undefined),
  };
}
