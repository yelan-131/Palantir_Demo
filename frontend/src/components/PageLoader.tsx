import { Skeleton } from 'antd';

/** Authentication, route chunks and page configuration share one loading surface. */
export default function PageLoader() {
  return (
    <div className="shell-page-loading" role="status" aria-live="polite">
      <span className="mf-loading-track" aria-hidden="true" />
      <span className="shell-loading-label">正在加载页面…</span>
      <div aria-hidden="true">
        <Skeleton active title={{ width: '36%' }} paragraph={{ rows: 5, width: ['75%', '92%', '84%', '92%', '60%'] }} />
      </div>
    </div>
  );
}
