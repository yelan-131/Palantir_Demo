import React from 'react';
import {Empty, Statistic} from 'antd';
import SeriesTable from './SeriesTable';
import ReactECharts from 'echarts-for-react';
import {useReducedMotion} from '@/hooks/useReducedMotion';
import {useThemeCard} from '@/theme/ThemeCardProvider';
import {UI_TYPE} from '@/theme/cards';
import {widgetAppearance} from '../AppPrograms/analyticsWidgetAppearance';
import type {AnalyticsWidgetData} from '../AppPrograms/analyticsTypes';
import {formatWidgetMetricValue, MetricPercentProgress, thresholdColor} from './metricValueDisplay';
import type {PageDefinition, PageWidget} from './model';
import type {MetricField} from './metricCalculation';
import {dateExtent, readingMeasure} from './readingMeasure';

export {thresholdColor} from './metricValueDisplay';

// A numeric delay of zero still staggers line symbols by their position in ECharts.
const simultaneous = () => 0;

export default function StatisticalWidget({widget, result, style, labels, fields, definition, onInteract, visibleTitle, dashboard, chartAsTable, interactive = true, activeCategory}: {
  fields?: MetricField[];
  definition?: PageDefinition;
  visibleTitle?: string;
  dashboard?: boolean;
  chartAsTable?: boolean;
  interactive?: boolean;
  activeCategory?: string;
  widget: PageWidget; result: AnalyticsWidgetData; style: PageDefinition['style']; labels: Record<string,string>; onInteract: (name: string)=>void;
}) {
  const reducedMotion = useReducedMotion();
  const {card: {palette}} = useThemeCard();
  const appearance = widgetAppearance({id:widget.id,title:widget.title,type:widget.chartType??widget.type,appearance:widget.appearance},style);
  const measure = dashboard ? readingMeasure(widget, labels, fields, definition) : undefined;
  const formatAs = measure?.records && !widget.unit ? {...widget, unit:measure.unit} : widget;
  const format = (value: unknown) => formatWidgetMetricValue(value, formatAs);
  const animation = appearance.animate && !reducedMotion;
  if (widget.type === 'metric') {
    const value = result.metricValues[widget.id];
    const color = thresholdColor(value, widget.threshold) || appearance.metricValueColor || (widget.appearance?.palette ? appearance.colors[0] : undefined);
    const label = measure ? (visibleTitle ? undefined : widget.title)
      : widget.expression ? widget.title : widget.aggregate === 'count' ? '当前筛选范围' : labels[widget.measure || ''];
    const text = format(value);
    const method = measure?.reference ? '按' + measure.reference + ' 统计'
      : measure?.label === widget.title ? undefined : measure?.label === '记录数' ? '按记录计数' : measure?.label;
    const unit = text.match(/(%|\s.+)$/)?.[0] ?? '';
    // Only replace the number when its displayed value changes. Never interpolate business data.
    const amount = <span className="metric-amount" key={text}>{text.slice(0, text.length - unit.length)}
      {unit && <span className="metric-unit">{unit}</span>}</span>;
    return <div className="component-metric-value" data-motion={animation} style={{textAlign:appearance.contentAlign,padding:appearance.contentPadding}}>
      <Statistic title={appearance.showMetricLabel && label !== visibleTitle ? label : undefined} value={value ?? '—'} formatter={dashboard ? () => amount : format}
        valueStyle={{fontSize:appearance.valueFontSize,color}} />
      <MetricPercentProgress widget={widget} value={value} color={color} />
      {method && appearance.showMetricInfo && <div className="dashboard-metric-method">{method}</div>}
    </div>;
  }
  if (!result.series.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选下没有数据" />;
  const type = widget.chartType??'bar';
  const table = <SeriesTable widget={widget} appearance={appearance} series={result.series} motion={animation}
    dimension={labels[widget.dimension || ''] || '分类'} format={format}
    valueLabel={measure?.label === '数值' ? measure.withUnit : measure?.label}
    interact={interactive ? onInteract : undefined} activeCategory={activeCategory} />;
  if (type === 'rank-table') return table;
  const pie = type === 'pie';
  const extent = dashboard && !pie ? dateExtent(result.series) : undefined;
  const horizontal = !pie && appearance.horizontal;
  const axisLabel = {
    show: appearance.showAxisLabels,
    color: palette.muted,
    fontSize: Math.max(UI_TYPE.minSize, appearance.axisLabelFontSize),
  };
  const categoryAxis = {
    type: 'category',
    axisLine: {lineStyle: {color: palette.borderStrong}},
    axisTick: {show: false},
    axisLabel: {...axisLabel, rotate: appearance.axisLabelRotate, hideOverlap: true},
    nameTextStyle: {color: palette.muted},
    name: extent ? undefined : labels[widget.dimension || ''],
    nameLocation: 'middle', nameGap: 30,
    data: result.series.map(point => point.name),
  };
  const valueName = measure?.unit || widget.unit || (widget.format === 'percent' ? '百分比（%）'
    : widget.expression ? widget.title : widget.aggregate === 'count' ? '记录数（条）' : labels[widget.measure || '']);
  const axisValue = (value: unknown) => {
    const text = format(value);
    // A visible unit on the axis only needs to be read once.
    const suffix = formatAs.unit && valueName !== visibleTitle ? ` ${formatAs.unit}` : '';
    return suffix && text.endsWith(suffix) ? text.slice(0, -suffix.length) : text;
  };
  const valueAxis = {
    type: 'value',
    minInterval: (measure?.records || (!widget.expression && widget.aggregate === 'count')) && widget.format !== 'percent' ? 1 : undefined,
    axisLabel: {...axisLabel, formatter: axisValue},
    nameTextStyle: {color: palette.muted},
    splitLine: {show: appearance.showGrid, lineStyle: {color: palette.borderSoft, type: appearance.gridLineType}},
    name: valueName === visibleTitle ? undefined : valueName,
  };
  const legendVertical=appearance.legendOrient==='vertical'||(appearance.legendOrient==='auto'&&['left','right'].includes(appearance.legendPosition));
  const seriesName = !pie && measure && (measure.reference || widget.title === visibleTitle) ? measure.withUnit : widget.title;
  const showLegend = appearance.showLegend && (pie || widget.title !== visibleTitle ||
    (widget.appearance?.showLegend === true && measure?.label !== visibleTitle && seriesName !== visibleTitle));
  const legendPosition = appearance.legendPosition;
  const sideLegend = legendPosition === 'left' || legendPosition === 'right';
  const legendPlacement = sideLegend ? { [legendPosition]: 0, top: 'middle' } : { [legendPosition]: 0, left: 'center' };
  const compactLabels = pie && appearance.labelPosition === 'outside' && appearance.showLabels && appearance.showTooltip && showLegend;
  const motion = {
    animation,
    animationDuration: animation ? 180 : 0,
    animationDurationUpdate: animation ? 120 : 0,
    animationEasing: 'cubicOut',
    animationEasingUpdate: 'cubicOut',
  };
  // Merge value updates, rebuilding only when the coordinate system or legend layout changes.
  const chartKey = [widget.id, type, horizontal, legendPosition, compactLabels].join(':');
  const chartHeight = widget.height ?? appearance.height;
  const selectedIndex = result.series.findIndex(point => point.name === activeCategory);
  const selectedStyle = {color:palette.accent, borderColor:palette.text, borderWidth:2};
  const chart = <ReactECharts key={chartKey} style={{height:chartHeight - (extent ? 24 : 0)}} option={{
    ...motion,
    stateAnimation: {duration: motion.animationDurationUpdate, easing: motion.animationEasingUpdate},
    backgroundColor:'transparent',color:appearance.colors,
    textStyle:{fontFamily:UI_TYPE.family.sans,color:palette.text},
    tooltip:{show:appearance.showTooltip,trigger:pie?'item':'axis',confine:true,valueFormatter:format,
      transitionDuration: motion.animationDurationUpdate / 1000,
      axisPointer: {
        type: type === 'bar' ? 'shadow' : 'line', snap: true,
        shadowStyle: {color:appearance.colors[0], opacity:.06},
        lineStyle: {color:appearance.colors[0], opacity:.46, type:'dashed'},
        animation: animation ? 'auto' : false, animationDurationUpdate: motion.animationDurationUpdate,
      },
      padding:[8,12],borderWidth:1,borderRadius:6,backgroundColor:palette.surface,borderColor:palette.border,
      textStyle:{color:palette.text,fontSize:13,fontFamily:UI_TYPE.family.sans}},
    legend:{
      ...motion, ...legendPlacement, show:showLegend, type:pie?'scroll':'plain',
      orient:legendVertical?'vertical':'horizontal', selectedMode:appearance.legendSelectable,
      itemGap:appearance.legendItemGap, icon:'roundRect', itemWidth:12, itemHeight:8,
      pageIconSize:12, pageIconColor:palette.text2, pageIconInactiveColor:palette.disabled, pageTextStyle:{color:palette.text2},
      textStyle:{color:palette.text2,fontSize:Math.max(UI_TYPE.minSize,appearance.legendFontSize),
        ...(pie ? {width:sideLegend ? 86 : 142, overflow:'truncate'} : {})},
      data:pie?result.series.map(point=>point.name):[seriesName],
    },
    grid:{left:showLegend&&legendPosition==='left'?100:16,right:showLegend&&legendPosition==='right'?100:20,
      bottom:showLegend&&legendPosition==='bottom'?65:40,top:showLegend&&legendPosition==='top'?44:30,containLabel:true},
    // ECharts media queries follow the actual canvas, including split panes on desktop.
    ...(compactLabels ? {
      media: [
        { query:{maxWidth:sideLegend ? 540 : 385}, option:{
          legend:{textStyle:{width:sideLegend ? 72 : 104}},
          series:[{label:{show:false}, labelLine:{show:false}}],
        }},
        { option:{legend:{textStyle:{width:sideLegend ? 86 : 142}},series:[{label:{show:true},labelLine:{show:true}}]} },
      ],
    } : {}),
    ...(pie?{}:{xAxis:horizontal?valueAxis:categoryAxis,yAxis:horizontal?categoryAxis:valueAxis}),
    // Series-specific defaults (notably pie duration) take precedence over chart defaults.
    series: pie ? [{
      ...motion, name: widget.title, type: 'pie', animationType: 'scale',
      cursor: interactive ? 'pointer' : 'default',
      emphasis: { scale: animation, scaleSize: 5 },
      top:showLegend && legendPosition==='top'?28:0, bottom:showLegend && legendPosition==='bottom'?28:0,
      left:showLegend && legendPosition==='left'?118:0, right:showLegend && legendPosition==='right'?118:0,
      radius: [`${appearance.pieInnerRadius}%`, `${appearance.pieOuterRadius}%`],
      center: [`${appearance.pieCenterX}%`, `${widget.appearance?.pieCenterY == null ? 50 : appearance.pieCenterY}%`],
      labelLayout: {hideOverlap: true},
      label: {
        show: appearance.showLabels, fontSize: Math.max(UI_TYPE.minSize, appearance.labelFontSize),
        position: appearance.labelPosition,
        formatter: (point: {name: string; value: unknown}) => `${point.name}\n${format(point.value)}`,
      },
      itemStyle: {borderRadius: 4, borderColor: palette.surface, borderWidth: 2},
      data: result.series.map((point,index) => ({name: point.name, value: point[widget.id],
        ...(index === selectedIndex ? {itemStyle:selectedStyle} : {})})),
    }] : [{
      ...motion, name: seriesName, type: type === 'line' ? 'line' : 'bar', animationDelay: simultaneous,
      cursor: interactive ? 'pointer' : 'default',
      emphasis: type === 'line' ? { scale: animation ? 1.6 : false } : { focus: 'self', blurScope: 'series' },
      blur: { itemStyle: { opacity: .62 } },
      smooth: appearance.smooth, connectNulls: false, barMaxWidth: appearance.barWidth,
      showSymbol: appearance.showSymbol,
      symbolSize: appearance.symbolSize, lineStyle: {width: appearance.lineWidth, type: appearance.lineType},
      itemStyle: {borderRadius: type === 'line' ? 0 : horizontal ? [0,4,4,0] : [4, 4, 0, 0]},
      label: {
        show: appearance.showLabels, fontSize: Math.max(UI_TYPE.minSize, appearance.labelFontSize),
        position: appearance.labelPosition === 'outside' ? 'top' : appearance.labelPosition,
        formatter: (point: {value: unknown}) => format(point.value),
      },
      ...(type === 'line' ? {markPoint:{
        symbol:'circle', symbolSize:Math.max(10, appearance.symbolSize + 3), itemStyle:selectedStyle, label:{show:false},
        silent:true, animation:false, data:selectedIndex === -1 ? [] : [{
          coord:horizontal ? [result.series[selectedIndex][widget.id],selectedIndex] : [selectedIndex,result.series[selectedIndex][widget.id]],
        }],
      }} : {}),
      data: result.series.map((point,index) => index === selectedIndex
        ? {name:point.name, value:point[widget.id], itemStyle:selectedStyle} : point[widget.id]),
    }],
  }} onEvents={interactive ? {click:(event:{name:string})=>onInteract(event.name)} : {}} />;
  if (!dashboard) return chart;
  return <div className="chart-reading" style={{height:chartHeight}} data-motion={animation} data-table={Boolean(chartAsTable)} data-dates={extent ? true : undefined}>
    <div className="chart-plot" aria-hidden={chartAsTable}>{chart}</div>
    {chartAsTable && <div className="chart-rows">{table}</div>}
    {extent && <div className="dashboard-date-range" title={extent.text + (extent.gap ? ' · 仅列有记录的日期' : '')}>
      {extent.text}{extent.gap && <span>仅列有记录的日期</span>}
    </div>}
  </div>;
}
