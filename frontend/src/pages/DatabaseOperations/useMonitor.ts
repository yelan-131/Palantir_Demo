import { useEffect, useRef, useState } from 'react';
import api from '@/services/api';

export default function useMonitor<T>(view: 'health' | 'diagnostics' | 'backups' | `monitor?hours=${number}`) {
  const [data, update] = useState<T>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const seq = useRef(0);
  const active = useRef<'read' | 'write' | null>(null);

  async function request(body?: object, silent = false, plan = false) {
    // Manual requests can supersede a background read, never a pending write.
    if (active.current === 'write' || (active.current && silent)) return false;
    const id = ++seq.current;
    active.current = body ? 'write' : 'read';
    if (!silent) setBusy(true);
    try {
      const result = await api.request<T>({
        method: plan ? 'PUT' : body ? 'POST' : 'GET',
        url: '/admin/database-operations/' + view + (plan ? '/plan' : ''), data: body, timeout: 20000,
      });
      if (seq.current !== id) return false;
      update(result.data);
      setError('');
      return true;
    } catch (e) {
      if (seq.current === id) {
        const status = (e as { response?: { status: number } }).response?.status;
        if (status === 401 || status === 403) update(undefined);
        if (status === 409 && silent) return false;
        setError(status === 409 ? '任务状态已变化，请刷新后核对。' : body
          ? '提交结果待确认，请刷新并核对任务记录。' : '暂时无法更新，请检查连接与平台权限。');
      }
      return false;
    } finally {
      if (seq.current === id) {
        active.current = null;
        setBusy(false);
      }
    }
  }
  useEffect(() => {
    void request();
    return () => { ++seq.current; active.current = null; };
  }, [view]);

  return { data, busy, error, request };
}
