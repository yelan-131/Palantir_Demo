import type { AnalyticsWidgetData } from '../AppPrograms/analyticsTypes';

function numeric(value: number | string | null) {
  if (value == null || (typeof value === 'string' && !value.trim())) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

/** Rank tables sort by value. Switching a chart to its table preserves plotted order. */
export function seriesRows(series: AnalyticsWidgetData['series'], id: string, rank: 'asc' | 'desc' | undefined) {
  let low = 0;
  let high = 0;
  const rows = series.map((point, rowId) => {
    const value = point[id];
    const number = numeric(value);
    if (number != null) {
      low = Math.min(low, number);
      high = Math.max(high, number);
    }
    return { rowId, name: point.name, value, number };
  });
  if (rank) rows.sort((a, b) => {
    if (a.number == null || b.number == null) return Number(a.number == null) - Number(b.number == null);
    return rank === 'asc' ? a.number - b.number : b.number - a.number;
  });
  // Use one zero and scale across all pages, including negative-only series.
  const span = high - low || 1;
  const zero = -low / span;
  return rows.map(row => {
    const fraction = (row.number ?? 0) / span;
    return { ...row, zero, start: zero + Math.min(fraction, 0), size: Math.abs(fraction) };
  });
}
