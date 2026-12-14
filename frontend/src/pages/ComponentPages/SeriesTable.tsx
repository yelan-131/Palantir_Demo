import { Table } from 'antd';
import type { AnalyticsWidgetData } from '../AppPrograms/analyticsTypes';
import type { widgetAppearance } from '../AppPrograms/analyticsWidgetAppearance';
import type { PageWidget } from './model';
import { seriesRows } from './seriesRows';

interface Props {
  widget: PageWidget;
  series: AnalyticsWidgetData['series'];
  appearance: ReturnType<typeof widgetAppearance>;
  dimension: string;
  valueLabel?: string;
  format: (value: unknown) => string;
  interact?: (name: string) => void;
  activeCategory?: string;
  motion: boolean;
}

export default function SeriesTable({ widget, series, appearance, dimension, valueLabel, format, interact, activeCategory, motion }: Props) {
  const ranked = widget.chartType === 'rank-table';
  const rows = seriesRows(series, widget.id, ranked ? (appearance.rankAscending ? 'asc' : 'desc') : undefined);
  const alignment = widget.appearance?.tableAlign ?? 'right';
  const pageSize = appearance.tablePageSize;
  return <Table className="component-rank-table" data-motion={motion} aria-label={widget.title}
    size={appearance.tableDensity === 'comfortable' ? 'large' : appearance.tableDensity === 'standard' ? 'middle' : 'small'}
    rowKey="rowId" showHeader={!ranked || appearance.showTableHeader} bordered={appearance.tableBordered}
    rowClassName={(record, index) => [
      appearance.tableStriped && index % 2 ? 'component-table-striped' : '',
      record.name === activeCategory ? 'is-linked' : '',
    ].join(' ')}
    dataSource={rows}
    columns={[
      { title: dimension, dataIndex: 'name', align: appearance.tableAlign },
      {
        title: valueLabel || widget.title, dataIndex: 'value', align: alignment, width: '48%',
        render: (value, row) => (
          <div className="series-measure">
            <span className="series-measure-track" aria-hidden>
              {row.zero > 0 && row.zero < 1 && <span className="series-zero" style={{ left: `${row.zero * 100}%` }} />}
              {row.size > 0 && <span className="series-measure-fill" style={{
                left: `${row.start * 100}%`, width: `${row.size * 100}%`, background: appearance.colors[0],
                transformOrigin: (row.number ?? 0) < 0 ? 'right' : 'left',
              }} />}
            </span>
            <span className="series-measure-text">{format(value)}</span>
          </div>
        ),
      },
    ]}
    pagination={{ pageSize, hideOnSinglePage: true, showSizeChanger: false, size: 'small' }}
    onRow={interact ? record => ({
      onClick: () => interact(record.name),
      'aria-selected': activeCategory == null ? undefined : record.name === activeCategory,
      tabIndex: 0,
      onKeyDown: event => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        if (!event.repeat) interact(record.name);
      },
      style: { cursor: 'pointer' },
    }) : undefined} />;
}
