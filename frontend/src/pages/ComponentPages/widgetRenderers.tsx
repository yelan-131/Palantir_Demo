import type {ReactNode} from 'react';
import {Alert, Spin} from 'antd';
import type {PlatformForm} from '@/services/api';
import type {RuntimeAnalyticsData} from '../AppPrograms/analyticsTypes';
import FilterWidget from './FilterWidget';
import RecordListWidget from './RecordListWidget';
import StatisticalWidget from './StatisticalWidget';
import type {FilterContribution, PageDefinition, PageWidget} from './model';
import {resolvePresentation} from './presentation';

export type ComponentPageAnalyticsData = RuntimeAnalyticsData & {
  widgetErrors?: Record<string, string[]>;
  diagnostic?: string;
};

export interface WidgetRendererProps {
  widget: PageWidget;
  definition?: PageDefinition;
  source?: PlatformForm;
  query?: FilterContribution;
  pageFilters: FilterContribution['filters'];
  fitTableHeight: boolean;
  editing: boolean;
  editingCanvas: boolean;
  previewCanvas: boolean;
  publishedVersion?: number;
  refreshKey: number;
  loadingData: boolean;
  data?: ComponentPageAnalyticsData;
  dataError: string;
  onFilterChange: (query: FilterContribution) => void;
  onChartInteract: (value: string) => void;
  onMutated: () => void;
  renderWorkspaceWidget?: (widget: PageWidget) => ReactNode;
}

export function WorkspaceRenderer({widget, renderWorkspaceWidget}: WidgetRendererProps) {
  return renderWorkspaceWidget
    ? renderWorkspaceWidget(widget)
    : <Alert type="info" message="此组件用于我的工作台" />;
}

export function FilterRenderer({widget, source, editing, publishedVersion, onFilterChange}: WidgetRendererProps) {
  if (source?.status !== 'published') return <Alert type="info" showIcon message="请先发布来源业务表单" />;
  return <FilterWidget key={`${source.id}:${widget.id}:${editing ? 'edit' : 'view'}:${publishedVersion ?? 0}`}
    widget={widget} sourceId={source.id} onChange={onFilterChange} />;
}

export function RecordListRenderer({
  widget, definition, source, query, pageFilters, fitTableHeight, editingCanvas, previewCanvas, refreshKey, onMutated,
}: WidgetRendererProps) {
  if (source?.status !== 'published' || !query) {
    return <Alert type="info" showIcon message="业务列表等待数据配置" description="通过右键菜单配置并发布来源表单的字段与列表，即可预览真实数据。" />;
  }
  return <RecordListWidget key={`${widget.id}:${source.id}:${widget.showFilters !== false}`}
    widget={widget} sourceId={source.id} embedded fitTableHeight={fitTableHeight}
    toolbarTargetId={`component-toolbar-${widget.id}`} listSettings={widget.listSettings}
    readOnly={editingCanvas || previewCanvas} disableRowAction={editingCanvas}
    externalSearch={query.search} externalFilters={[...pageFilters, ...query.filters]}
    tableDensity={resolvePresentation(definition || {}, widget).content.density}
    refreshKey={refreshKey} onMutated={onMutated} />;
}

export function StatisticalRenderer({
  widget, definition, source, loadingData, data, dataError, onChartInteract,
}: WidgetRendererProps) {
  if (loadingData) return <div className="component-widget-preview"><Spin /></div>;
  const widgetErrors = data?.widgetErrors?.[widget.id] ?? data?.errors;
  if (dataError || widgetErrors?.length) {
    return <Alert type="warning" showIcon message="统计暂不可用"
      description={dataError || <>{widgetErrors?.join('；')}{data?.diagnostic && <div>{data.diagnostic}</div>}</>} />;
  }
  const result = data?.widgets?.[widget.id];
  if (!result) return <Alert type="info" message="暂无统计结果" />;
  const labels = Object.fromEntries((source?.fields ?? [])
    .filter(field => !field.archived)
    .map(field => [field.field_name, field.label]));
  const style = {...definition?.style, tableDensity: resolvePresentation(definition || {}, widget).content.density};
  return <StatisticalWidget widget={widget} result={result} style={style} labels={labels} onInteract={onChartInteract} />;
}
