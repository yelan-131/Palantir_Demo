import {useEffect, useState} from 'react';
import {Alert, Button, Spin} from 'antd';
import {listPlatformDynamicRecords, type PlatformForm} from '@/services/api';
import {diagnosticReference} from '@/services/errorDiagnostics';
import DynamicPage from '../DynamicPage';
import RecordTreeWidget, {type RecordTreeRecord, type TreeControls} from './RecordTreeWidget';
import {treeSettings} from './recordTree';
import type {PageWidget} from './model';
import type {WidgetRendererProps} from './widgetRenderers';

interface RecordsPage {
  data: RecordTreeRecord[];
  total: number;
  has_more?: boolean;
}

const pageSize = 100;
const emptySource = {records: [], fields: [], groupByFields: []};

function TreeRecords({widget, source, search, filters, controls, viewKey, onOpenRecord}: {
  widget: PageWidget;
  source: PlatformForm;
  controls: TreeControls;
  viewKey: string;
  search?: string;
  filters?: string;
  onOpenRecord?: (id: number) => void;
}) {
  const [page, setPage] = useState(1);
  const [retry, setRetry] = useState(0);
  const [result, setResult] = useState<RecordsPage>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const requestPage = (next: number) => {
    setLoading(true);
    setError('');
    if (page === next) setRetry(value => value + 1);
    else setPage(next);
  };

  useEffect(() => {
    const controller = new AbortController();
    listPlatformDynamicRecords(source.id, {page, page_size: pageSize, search, filters}, controller.signal)
      .then(({data}: {data: RecordsPage}) => {
        if (controller.signal.aborted) return;
        // Some record sources return only the total, or always set has_more to false.
        const has_more = data.has_more || page * pageSize < data.total;
        setResult(previous => {
          if (page === 1 || !previous) return {...data, has_more};
          const records = new Map(previous.data.map(record => [record.id, record]));
          for (const record of data.data) records.set(record.id, record);
          return {...data, has_more, data: [...records.values()]};
        });
      }).catch((failure: {response?: {data?: {detail?: unknown}; headers?: Record<string, unknown>}}) => {
        if (controller.signal.aborted) return;
        const detail = failure.response?.data?.detail;
        const diagnostic = diagnosticReference(failure.response?.headers);
        const message = typeof detail === 'string' ? detail : '请稍后重试';
        setError(diagnostic ? `${message}（${diagnostic}）` : message);
      }).finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [source.id, page, retry, search, filters]);

  return <>
    {loading && !result && <div className="component-widget-preview"><Spin /></div>}
    {result && <RecordTreeWidget key={viewKey} {...controls} records={result.data} fields={source.fields ?? []}
      groupByFields={widget.groupByFields ?? []} titleField={widget.titleField} onOpenRecord={onOpenRecord} />}
    {error && <Alert type="warning" showIcon message="树状视图数据加载失败" description={error}
      action={<Button size="small" onClick={() => requestPage(page)}>重试</Button>} />}
    {result?.has_more && !error && <div className="component-record-tree-pagination">
      <span>已加载 {result.data.length} / {result.total} 条记录</span>
      <Button size="small" loading={loading} onClick={() => requestPage(page + 1)}>加载更多</Button>
    </div>}
  </>;
}

export default function RecordTreeRenderer({
  widget, source, query, pageFilters, editingCanvas, previewCanvas, refreshKey, onMutated,
  treeEditor, treeSelection, onTreeSelect,
}: WidgetRendererProps) {
  const [openRecord, setOpenRecord] = useState<{sourceId: number; id: number}>();
  const settings = treeSettings(widget);
  const controls = editingCanvas ? {settings, treeEditor} : {settings, treeSelection, onTreeSelect};
  // Preview starts with the configured expansion, not a search or collapse left open by the designer.
  const viewKey = `${editingCanvas ? 'edit' : 'view'}:${settings.level}`;
  if (settings.mode === 'manual') {
    return <RecordTreeWidget key={viewKey} {...controls} {...emptySource} />;
  }
  if (source?.status !== 'published' || !query) {
    return <Alert type="info" showIcon message="请先发布来源业务表单" />;
  }
  if (!widget.groupByFields?.length) {
    return <Alert type="info" showIcon message="请选择分组字段" />;
  }

  const search = query.search || undefined;
  const conditions = [...pageFilters, ...query.filters];
  const filters = conditions.length ? JSON.stringify(conditions) : undefined;
  const recordId = openRecord?.sourceId === source.id ? openRecord.id : undefined;
  return <>
    <TreeRecords key={JSON.stringify([source.id, search, filters, refreshKey])} widget={widget} source={source}
      search={search} filters={filters} controls={controls} viewKey={viewKey}
      onOpenRecord={editingCanvas ? undefined : id => setOpenRecord({sourceId: source.id, id})} />
    {!editingCanvas && recordId && <DynamicPage key={`${source.id}:${recordId}`} formSlug={String(source.id)}
      embedded display="record" recordLinkId={recordId} onCloseRecordLink={() => setOpenRecord(undefined)}
      readOnly={previewCanvas} onMutated={onMutated} />}
  </>;
}
