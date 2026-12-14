import { ChartColumn, ChartLine, ChartPie, Table2 } from 'lucide-react';
import type { PageWidget } from './model';

interface Props {
  widget: PageWidget;
  table: boolean;
  onChange: (table: boolean) => void;
}

/** Only changes how the already authorized series is presented. */
export default function ChartViewSwitch({ widget, table, onChange }: Props) {
  const Chart = widget.chartType === 'line' ? ChartLine : widget.chartType === 'pie' ? ChartPie : ChartColumn;
  return <div className="chart-view-switch" role="group" aria-label={`${widget.title}展示方式`} data-table={table}>
    <button type="button" aria-label={`查看${widget.title}图表`} title="图表" aria-pressed={!table}
      onClick={() => { if (table) onChange(false); }}>
      <Chart aria-hidden size={15} strokeWidth={1.75} />
    </button>
    <button type="button" aria-label={`查看${widget.title}数据表`} title="数据表" aria-pressed={table}
      onClick={() => { if (!table) onChange(true); }}>
      <Table2 aria-hidden size={15} strokeWidth={1.75} />
    </button>
  </div>;
}
