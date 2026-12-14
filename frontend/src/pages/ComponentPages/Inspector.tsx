import PresentationSettings from './PresentationSettings';
import {inspectorTabs} from './inspectorCapabilities';
import {resolvePresentation} from './presentation';
import InspectorTabs from '@/components/PropertyInspector/InspectorTabs';
import ToolbarGroups, {PropertySubgroup} from './ToolbarGroups';
import OptionPicker from '@/components/OptionPicker';
import {listWidgets, type WidgetType} from './widgetRegistry';
import BusinessProperties from './BusinessProperties';
import {TreeContent, TreeInteraction, TreeLinks, TreeNodes} from './TreeProperties';
import {treeSettings, type TreeEditor, type TreeSettings} from './recordTree';
import FilterSchemes from './FilterSchemes';
import MetricCalculationEditor from './MetricCalculationEditor';
import MetricTrial, {type MetricTrialContext} from './MetricTrial';
import SharedMetricPicker from './SharedMetricPicker';
import {useListConfigurationPreview} from './ListConfigurationPreview';
import type {ViewConfig} from '@/utils/viewConfig';
import React, {useLayoutEffect, useRef, useState} from 'react';
import {Alert, Button, ConfigProvider, Empty, Input, InputNumber, Modal, Popconfirm, Segmented, Select, Space, Switch, ColorPicker, Typography} from 'antd';
import {ApartmentOutlined, ArrowDownOutlined, ArrowUpOutlined, BarChartOutlined, CopyOutlined, DatabaseOutlined, DeleteOutlined, FilterOutlined, NumberOutlined, PlusOutlined, SkinOutlined, TableOutlined} from '@/components/Icon/ant';
import {PropertyInspectorHeader, PropertyHelp, PropertyGroup, PropertyRow, PropertyAdvanced} from '@/components/PropertyInspector';
import type {PlatformForm, PlatformFormField} from '@/services/api';
import {APPROVAL_STATUS_FIELD, APPROVAL_STATUS_LABEL, isRecordMetadataField, RECORD_METADATA_FIELDS} from './businessComponents';
import {bindWidgetSource, canvasDataDefinition, heightPercentStops, isManualTree, reconcileTreeLinks, setSharedFilterTargets,
  sharedFilterTargetOptions, switchTreeMode, widgetSourceId, type PageDefinition, type PageWidget} from './model';
import {planWidgetSourceChange, widgetSourceChangeImpact} from './widgetSourceImpact';
import {widgetFontOptions, widgetPalettes} from '../AppPrograms/analyticsWidgetAppearance';
import '../AppPrograms/analytics-editor-panel.css';

export type Panel = 'widget' | 'style' | 'filters' | 'add' | 'compatibility';
export type BusinessTab = 'form' | 'flow';
export type WidgetTab = 'basic' | 'data' | BusinessTab;
export type PropertyTarget = {section:'appearance'|'interaction'|'filter-targets'|'global-filters'|'add-filter'|'tree-node';focusName?:boolean};
type SourceChangeRequest = {widgetId:string;formId:number;filterTargets?:string[]} | {widgetId:string;treeMode:'manual'};
const textAlignmentOptions = [
  {value:'left',label:'左对齐'},
  {value:'center',label:'居中'},
  {value:'right',label:'右对齐'},
] as const;

function isRecordQueryWidget(widget: PageWidget) {
  return widget.type==='record-list'||(widget.type==='record-tree'&&!isManualTree(widget));
}

function usesRecordOnlyFilterFields(widget: PageWidget) {
  const settings = widget.filterSettings;
  const selectedFields = settings?.schemes == null
    ? [...(widget.filterFields??[]),...(settings?.requiredFields??[])]
    : settings.schemes.flatMap(scheme=>scheme.groups.flatMap(group=>group.columns??[]));
  return selectedFields.some(field=>field===APPROVAL_STATUS_FIELD||isRecordMetadataField(field));
}
export function pageSections(hasDefaultSource:boolean): Array<{key: Panel; label: string; icon: React.ReactNode}> {
  const items: Array<{key: Panel; label: string; icon: React.ReactNode}> = [{key:'style',label:'页面与布局',icon:<SkinOutlined />}];
  if (hasDefaultSource) items.push({key:'filters',label:'全局筛选',icon:<FilterOutlined />});
  items.push({key:'add',label:'添加组件',icon:<PlusOutlined />});
  return items;
}
const componentIcons = {
  table: TableOutlined,
  number: NumberOutlined,
  chart: BarChartOutlined,
  tree: ApartmentOutlined,
  filter: FilterOutlined,
  database: DatabaseOutlined,
};

interface Props {
  workspace?: boolean;
  panel: Panel;
  tab: WidgetTab;
  definition: PageDefinition;
  selected?: string;
  propertyTarget?: PropertyTarget;
  fields: PlatformFormField[];
  forms: PlatformForm[];
  publishedSource?: {form?:PlatformForm; error?:string};
  treeEditor?: TreeEditor;
  treeTargetSource?: {form?:PlatformForm; error?:string};
  metricTrial?: MetricTrialContext;
  roles: Array<{id:number;name:string;label?:string}>;
  disabled: boolean;
  sourceOpen: boolean;
  sourceSlots?:Record<'properties'|'actions'|'status',React.RefCallback<HTMLDivElement>>;
  sourceAvailable: boolean;
  savedPageSource?: boolean;
  savedPageAccess?: boolean;
  approvalStatusAvailable?: boolean;
  approvalStatusDefaultVisible?: boolean;
  onPanel: (panel: Panel) => void;
  onTab: (tab: WidgetTab) => void;
  onSelect: (id: string) => void;
  onConfigureListFilter?: (widget: PageWidget) => void;
  readWidgetSize: (id: string, axis: 'width' | 'height') => number | undefined;
  onChange: (definition: PageDefinition) => void;
  onAdd: (type: WidgetType) => void;
  onBusiness: (tab: BusinessTab) => void;
  onClose: () => void;
  headerStatus?: React.ReactNode;
  headerActions?: React.ReactNode;
  status?: React.ReactNode;
}

export default function Inspector(props: Props) {
  const {panel:requestedPanel,tab:requestedTab,definition,fields,forms,roles,disabled,sourceOpen,onPanel,onTab,onChange,onAdd,onSelect,propertyTarget} = props;
  const componentTypes = listWidgets(props.workspace);
  const hasPageSource = definition.sourceFormId != null;
  const hasLegacySource = hasPageSource || props.savedPageSource;
  const hasLegacyAccess = Boolean(definition.roleIds?.length) || props.savedPageAccess;
  const panel = requestedPanel==='filters' && !hasPageSource ? 'style' : requestedPanel;
  const widget = definition.widgets.find(item => item.id === props.selected);
  const widgetSource = widgetSourceId(definition, widget);
  const usesPageFilters = hasPageSource && widgetSource === definition.sourceFormId;
  const tabs = inspectorTabs(widget?.type, props.sourceAvailable, sourceOpen);
  const tab = tabs.some(item=>item.key===requestedTab) ? requestedTab : 'basic';
  const recordFilterSources = tab==='data' && widget && isRecordQueryWidget(widget) && widgetSource!=null ?
    canvasDataDefinition(definition).widgets.filter(item=>item.id!==widget.id && item.targetWidgetIds?.includes(widget.id)
      && widgetSourceId(definition,item)===widgetSource && (item.type==='record-filter'
        || item.type==='chart' && item.dimension && (item.interaction??'filter')==='filter')) : [];
  const recordUsesGlobalFilters = widget && isRecordQueryWidget(widget) && usesPageFilters && definition.filterFields.length>0;
  const panelKey = panel==='widget' ? `${widget?.id}:${tab}` : panel;
  const [sourceChangeRequest,setSourceChangeRequest] = useState<SourceChangeRequest>();
  const panelBody = useRef<HTMLDivElement>(null);
  const scrollPositions = useRef(new Map<string, number>());
  const visitedTarget = useRef<Props['propertyTarget']>();
  const preview = useListConfigurationPreview(widget?.id);
  useLayoutEffect(()=>{
    if(panelBody.current)panelBody.current.scrollTop=scrollPositions.current.get(panelKey)??0;
    setSourceChangeRequest(undefined);
  },[panelKey]);
  useLayoutEffect(()=>{
    const body = panelBody.current;
    if (!body || !propertyTarget || visitedTarget.current === propertyTarget) return;
    const match = body.querySelector<HTMLElement>(`[data-property-section="${propertyTarget.section}"]`);
    if (!match) return;
    const group = match instanceof HTMLDetailsElement ? match : match.querySelector('details');
    const target = group ?? match;
    visitedTarget.current = propertyTarget;
    if (group) group.open = true;
    if (propertyTarget.section==='tree-node') {
      const structure = body.querySelector<HTMLDetailsElement>('[data-property-section="tree-structure"]');
      if (structure) structure.open = true;
      const bounds = body.getBoundingClientRect();
      const node = target.getBoundingClientRect();
      if (node.top < bounds.top) body.scrollTop += node.top - bounds.top;
      else if (node.bottom > bounds.bottom) body.scrollTop += node.bottom - bounds.bottom;
      if (propertyTarget.focusName) {
        const input = target.querySelector<HTMLInputElement>('input');
        input?.focus({preventScroll:true});
        input?.select();
      }
      return;
    }
    body.scrollTop += target.getBoundingClientRect().top - body.getBoundingClientRect().top;
    (group?.querySelector('summary') ?? target).focus({preventScroll:true});
  },[panelKey,propertyTarget]);
  const options = fields.map(field => ({label:field.label,value:field.field_name}));
  const sourceView = forms.find(form => form.id === (panel === 'widget' ? widgetSourceId(definition, widget) : definition.sourceFormId))?.config?.viewConfig as ViewConfig | undefined;
  const publishedForm = props.publishedSource?.form;
  const publishedMetricSource = publishedForm?.status === 'published' ? publishedForm : undefined;
  const publishedView = publishedForm?.config?.viewConfig as ViewConfig | undefined;
  const listActionsView = publishedForm ? publishedView?.tabs?.[0] ?? publishedView : sourceView;
  const publishedFields = publishedForm?.fields?.filter(field=>!field.archived) ?? [];
  const listSourceNotice = widgetSource==null ? <Alert type="info" message="请在「列表」页签选择业务来源" />
    : <Alert type={props.publishedSource?.error?'warning':'info'} showIcon message={props.publishedSource?.error?'加载来源表单失败':'正在读取来源表单'}
      description={props.publishedSource?.error} />;
  const update = (value: Partial<PageWidget>) => widget && onChange({...definition,widgets:definition.widgets.map(item=>item.id===widget.id?{...item,...value}:item)});
  const tree = widget?.type==='record-tree' ? {
    settings:treeSettings(widget),
    onChange:(patch:Partial<TreeSettings>)=>update({treeSettings:{...widget.treeSettings,...patch}}),
  } : undefined;
  const manualTree = isManualTree(widget);
  const fixedWidth = widget?.customWidth != null;
  const fixedHeight = widget?.customHeight != null;
  const proportionalHeight = !fixedHeight && widget?.heightPercent != null;
  const setSizeMode = (axis: 'width' | 'height', mode: 'auto' | 'fixed') => {
    if (!widget) return;
    const [field, min, max, fallback] = axis === 'width'
      ? ['customWidth', 160, 3840, 640] as const
      : ['customHeight', 120, 3000, 360] as const;
    const size = props.readWidgetSize(widget.id, axis) || fallback;
    update({[field]: mode === 'fixed' ? Math.max(min, Math.min(max, size)) : null,
      ...(axis === 'height' ? {heightPercent:null} : {})});
  };
  const appearance = widget?.appearance || {};
  const patchAppearance = (value: Partial<NonNullable<PageWidget['appearance']>>) => update({appearance:{...appearance,...value}});
  const updateStyle = (value: Partial<NonNullable<PageDefinition['style']>>) => onChange({...definition,style:{...definition.style,...value}});
  const statistical = widget?.type === 'chart' || widget?.type === 'metric';
  const seriesChart = widget?.type === 'chart' && widget.chartType !== 'rank-table';
  const filterSourceId = widget?.type==='record-filter' ? widgetSourceId(definition, widget) : undefined;
  const filterTargets = widget?.type==='record-filter' ? sharedFilterTargetOptions(definition,widget) : [];
  const linkedFilterTargets = filterTargets.filter(item=>widget?.targetWidgetIds?.includes(item.id)&&widgetSourceId(definition,item)===filterSourceId);
  const recordOnlyFields = widget?.type==='record-filter' && usesRecordOnlyFilterFields(widget);
  const filterTargetSources = new Set(filterTargets.map(item=>widgetSourceId(definition,item)));
  const formName = (formId:number|undefined) => forms.find(form=>form.id===formId)?.name ?? (formId==null?'待选择目标':`来源 ${formId}`);
  const filterTargetOptions = filterTargets.map(item=>{
    const formId = widgetSourceId(definition,item);
    return {
      value:item.id,
      label:filterTargetSources.size>1 ? item.title+' · '+formName(formId) : item.title,
      disabled:recordOnlyFields&&!isRecordQueryWidget(item)&&formId===filterSourceId&&!widget?.targetWidgetIds?.includes(item.id),
    };
  });
  const canChooseAllTargets = filterTargetSources.size===1 && filterTargetOptions.some(option=>!option.disabled);
  const hasBlockedFilterTargets = filterTargetOptions.some(option=>option.disabled);
  const onlyRecordTargets = linkedFilterTargets.length>0 && linkedFilterTargets.every(isRecordQueryWidget);
  const approvalFilter = publishedForm && (publishedForm.runtime_approval_available ?? publishedForm.runtime_submission_available)
    ? [{value:APPROVAL_STATUS_FIELD,label:APPROVAL_STATUS_LABEL,system:true,choice:false}] : [];
  const renderTreeFields = () => {
    if (widget?.type!=='record-tree' || manualTree || widgetSource==null) return null;
    if (publishedForm?.status!=='published') {
      return <Alert type={props.publishedSource?.error?'warning':'info'} showIcon
        message={props.publishedSource?.error?'读取已发布的业务来源失败':publishedForm?'请先发布业务数据来源':'正在读取已发布的业务来源'}
        description={props.publishedSource?.error} />;
    }
    const groups = widget.groupByFields ?? [];
    const titleOptions = publishedFields.map(field=>({value:field.field_name,label:field.label}));
    const groupOptions = [...titleOptions,...approvalFilter];
    const optionsForGroup = (selected?:string) => groupOptions.filter(option=>option.value===selected||!groups.includes(option.value));
    const moveGroup = (index:number, offset:number) => {
      const next = [...groups];
      const [field] = next.splice(index,1);
      next.splice(index+offset,0,field);
      update({groupByFields:next});
    };
    return <PropertyGroup title="树状结构" hint="按此处顺序从外到内分组，最多设置六层。预览时可通过记录旁的按钮查看详情。">
      {groups.map((field,index)=><PropertyRow key={field} label={'第 '+(index+1)+' 层'}>
        <Space.Compact block>
          <Select size="small" showSearch allowClear optionFilterProp="label" value={field} style={{flex:1,minWidth:0}}
            aria-label={'第 '+(index+1)+' 层分组字段'} options={optionsForGroup(field)}
            labelRender={option=>option.label??('（已失效）'+option.value)}
            onChange={value=>update({groupByFields:value==null?groups.filter(item=>item!==field):groups.map(item=>item===field?value:item)})} />
          <Button size="small" type="default" title="上移一层" aria-label={'上移第 '+(index+1)+' 层'} icon={<ArrowUpOutlined />} disabled={disabled||sourceOpen||index===0} onClick={()=>moveGroup(index,-1)} />
          <Button size="small" type="default" title="下移一层" aria-label={'下移第 '+(index+1)+' 层'} icon={<ArrowDownOutlined />} disabled={disabled||sourceOpen||index===groups.length-1} onClick={()=>moveGroup(index,1)} />
        </Space.Compact>
      </PropertyRow>)}
      {groups.length<6&&<PropertyRow label="分组字段" hint={groups.length===0?'发布前至少选择一个分组字段。':undefined}>
        <Select<string | null> showSearch value={null} optionFilterProp="label" placeholder={groups.length?'添加下一层':'选择第一层'}
          options={optionsForGroup()} notFoundContent="暂无可添加的字段" onChange={value=>{if(value!=null)update({groupByFields:[...groups,value]});}} />
      </PropertyRow>}
      <PropertyRow label="记录标题" hint="选择最末层记录显示的字段。留空时使用默认记录名称。">
        <Select showSearch allowClear optionFilterProp="label" placeholder="使用默认名称" value={widget.titleField??undefined} options={titleOptions}
          labelRender={option=>option.label??('（已失效）'+option.value)}
          onChange={titleField=>update({titleField})} />
      </PropertyRow>
    </PropertyGroup>;
  };
  const filterRemovalWarning = linkedFilterTargets.length > 0
    ? `发布页面后，${linkedFilterTargets.length} 个联动组件将不再接收此筛选条件。`
    : undefined;
  const updateFilter = (value: Partial<PageWidget>) => update({...value,standaloneFilter:true});
  const sourceChange = sourceChangeRequest && (() => {
    if ('treeMode' in sourceChangeRequest) {
      const {widgetId,treeMode} = sourceChangeRequest;
      const next = switchTreeMode(definition,widgetId,treeMode);
      return {definition:next,impacts:widgetSourceChangeImpact(definition,next,widgetId)};
    }
    const {widgetId,formId,filterTargets} = sourceChangeRequest;
    if (!filterTargets) return planWidgetSourceChange(definition,widgetId,formId);
    const next = setSharedFilterTargets(definition,widgetId,filterTargets);
    return {definition:next,impacts:widgetSourceChangeImpact(definition,next,widgetId)};
  })();
  const changeTreeMode = (mode:TreeSettings['mode']) => {
    if (!widget || mode===tree?.settings.mode) return;
    const next = switchTreeMode(definition,widget.id,mode);
    if (mode==='manual' && widgetSourceChangeImpact(definition,next,widget.id).length) {
      setSourceChangeRequest({widgetId:widget.id,treeMode:mode});
    } else onChange(next);
  };
  const changeWidgetSource = (formId:number) => {
    if (!widget) return;
    const plan = planWidgetSourceChange(definition,widget.id,formId);
    if (plan.impacts.length) setSourceChangeRequest({widgetId:widget.id,formId});
    else onChange(plan.definition);
  };
  const changeFilterTargets = (targetIds:string[]) => {
    if (!widget) return;
    const next = setSharedFilterTargets(definition,widget.id,targetIds);
    const nextSource = widgetSourceId(next,next.widgets.find(item=>item.id===widget.id));
    if (nextSource!=null && nextSource!==filterSourceId && widgetSourceChangeImpact(definition,next,widget.id).length) {
      setSourceChangeRequest({widgetId:widget.id,formId:nextSource,filterTargets:targetIds});
    } else onChange(next);
  };
  const copyWidget = () => {
    if (!widget) return;
    const id = `widget-${Date.now()}-${Math.random().toString(36).slice(2,8)}`;
    const copy = {...structuredClone(widget),id,title:widget.title+' 副本',...(widget.type==='record-filter'?{standaloneFilter:true}:{})};
    onChange({...definition,widgets:definition.widgets.flatMap(item=>item.id===widget.id?[item,copy]:[item])});
    onSelect(id);
  };
  const removeWidget = (id:string) => {
    const widgets = definition.widgets.filter(item=>item.id!==id).map(item=>{
      if (!item.targetWidgetIds?.includes(id)) return item;
      const targetWidgetIds = item.targetWidgetIds.filter(target=>target!==id);
      return {...item,targetWidgetIds,...(item.type==='record-filter'&&item.targetWidgetIds.length>1?{standaloneFilter:true}:{})};
    });
    onChange(reconcileTreeLinks({...definition,widgets}));
  };
  const paletteNames = {manufacturing:'制造蓝绿', business:'经营彩色', warning:'风险预警', mono:'单色专业'};
  const paletteSetting = <PropertyRow label="组件配色">
    <OptionPicker value={appearance.palette||'inherit'}
      options={[{value:'inherit',label:'跟随页面主题'},...Object.keys(widgetPalettes).map(value=>({value,label:paletteNames[value as keyof typeof paletteNames]}))]}
      onChange={value=>patchAppearance({palette:value==='inherit'?undefined:value as keyof typeof paletteNames})} />
  </PropertyRow>;
  const renderMetricSections = (calculation: React.ReactNode, candidate?: Partial<PageWidget> | null) => {
    if (!widget) return null;
    const format = widget.format ?? 'number';
    const percent = format === 'percent';
    const card = widget.type === 'metric';
    const displayDisabled = disabled || sourceOpen;
    const locked = displayDisabled || Boolean(widget.sharedMetricId);
    const trial = props.metricTrial;
    return <>
      <PropertyGroup title="指标口径">{calculation}</PropertyGroup>
      {widget.type==='chart' && <PropertyGroup title="分组">
        <PropertyRow label="分组字段"><Select showSearch optionFilterProp="label" value={widget.dimension}
          disabled={displayDisabled||!publishedMetricSource} placeholder="选择分组字段"
          options={publishedMetricSource ? publishedFields.map(field=>({value:field.field_name,label:field.label})) : []}
          onChange={dimension=>update({dimension})} /></PropertyRow>
      </PropertyGroup>}
      <PropertyGroup title="数值展示" hint={widget.sharedMetricId ? '显示格式沿用共享指标的发布版本。小数位和进度条仅作用于此组件。' : undefined}>
        <PropertyRow label="显示格式" hint={percent ? '公式返回比例，例如 0.9412 显示为 94.12%。' : undefined}>
          <Select<NonNullable<PageWidget['format']>> value={format} disabled={locked}
            options={[{label:'数值',value:'number'},{label:'百分比',value:'percent'},{label:'金额（¥）',value:'currency'},{label:'时长（秒）',value:'duration'}]}
            onChange={value=>update({format:value})} />
        </PropertyRow>
        {percent && <PropertyRow label="小数位">
          <Select<number|'auto'> value={widget.decimalPlaces ?? 'auto'} disabled={displayDisabled}
            options={[{label:'自动（最多 2 位）',value:'auto' as const},...[0,1,2,3,4].map(value=>({label:`${value} 位`,value}))]}
            onChange={value=>update({decimalPlaces:value==='auto'?null:value})} />
        </PropertyRow>}
        {percent && card && <>
          <PropertyRow label="呈现方式">
            <Select<NonNullable<PageWidget['percentDisplay']>> value={widget.percentDisplay ?? 'number'} disabled={displayDisabled}
              options={[{label:'仅数字',value:'number'},{label:'数字与进度条',value:'progress'}]}
              onChange={percentDisplay=>update({percentDisplay})} />
          </PropertyRow>
          {widget.percentDisplay==='progress' && <PropertyRow label="进度目标" hint="进度条在达到目标时填满。留空使用 100%。">
            <InputNumber<number> min={0.01} max={10000} precision={2} suffix="%" placeholder="100" value={widget.percentTarget ?? null}
              disabled={displayDisabled} onChange={percentTarget=>update({percentTarget})} />
          </PropertyRow>}
        </>}
        {format==='number' && <PropertyRow label="显示单位"><Input value={widget.unit} disabled={locked}
          maxLength={30} placeholder="如件、万元" onChange={event=>update({unit:event.target.value})} /></PropertyRow>}
        {card && <PropertyRow label="阈值颜色" hint={percent ? '阈值按显示的百分比比较。' : undefined}>
          <Input value={widget.threshold} disabled={locked} maxLength={200} placeholder={percent?'如绿色 >= 95%':'如红色 > 100'}
            onChange={event=>update({threshold:event.target.value})} />
        </PropertyRow>}
      </PropertyGroup>
      {trial && candidate !== undefined && <PropertyGroup title="试算与预览">
        <MetricTrial widget={widget} candidate={candidate} context={trial} disabled={displayDisabled} />
      </PropertyGroup>}
    </>;
  };
  let content: React.ReactNode;
  if (panel === 'widget' && (tab === 'form' || tab === 'flow')) content = <div className="component-source-properties form-designer-embedded" ref={props.sourceSlots?.properties}/>;
  else if (panel === 'widget') content = widget ? <>

    {tab === 'basic' && <>
      <PropertyGroup title="基本信息"><PropertyRow label="组件名称" hint="同时用作画布标题；在标题与操作区设置是否显示及文字样式。"><Input maxLength={100} value={widget.title} onChange={event=>update({title:event.target.value})} /></PropertyRow><PropertyRow label="组件类型"><OptionPicker value={widget.type} disabled options={componentTypes.map(item=>({value:item.type,label:item.title}))} onChange={()=>{}} /></PropertyRow></PropertyGroup>
      <PresentationSettings value={widget.presentation} resolved={resolvePresentation(definition,widget)} onChange={presentation=>update({presentation})} recordList={widget.type==='record-list'} layout={<>
        <PropertyRow label="宽度模式">
          <Segmented<'auto' | 'fixed'> block size="small" disabled={disabled||sourceOpen} value={fixedWidth?'fixed':'auto'}
            options={[{value:'auto',label:'按占比'},{value:'fixed',label:'固定'}]} onChange={mode=>setSizeMode('width',mode)} />
        </PropertyRow>
        <PropertyRow label="固定宽度" hint="在固定模式下按像素设置，最大为画布可用宽度。">
          <InputNumber min={160} max={3840} precision={0} suffix="px" placeholder="按占比" disabled={!fixedWidth}
            value={widget.customWidth??null} onChange={customWidth=>{if(customWidth!==null)update({customWidth});}} />
        </PropertyRow>
        <PropertyRow label="布局占比" hint="选择「按占比」后可调整。画布较窄时，按占比布局自动切为整行。">
          <OptionPicker numericValues={[25,33.33,50,75,100]} value={String(widget.width)} disabled={fixedWidth}
            options={[{value:'6',label:'25%'},{value:'8',label:'33%'},{value:'12',label:'50%'},{value:'18',label:'75%'},{value:'24',label:'整行'}]}
            onChange={value=>update({width:Number(value) as PageWidget['width']})} />
        </PropertyRow>
        <PropertyRow label="高度模式">
          <Segmented<'auto' | 'percent' | 'fixed'> className="component-height-mode" block size="small" disabled={disabled||sourceOpen} value={fixedHeight?'fixed':proportionalHeight?'percent':'auto'}
            options={[{value:'auto',label:'随内容'},{value:'percent',label:'按占比'},{value:'fixed',label:'固定'}]}
            onChange={mode=>mode==='percent' ? update({customHeight:null,heightPercent:100}) : setSizeMode('height',mode)} />
        </PropertyRow>
        <PropertyRow label="固定高度" hint="选择「固定」后可按像素设置组件高度。">
          <InputNumber min={120} max={3000} precision={0} suffix="px" placeholder={proportionalHeight?'按占比':'随内容'} disabled={!fixedHeight}
            value={widget.customHeight??null} onChange={customHeight=>{if(customHeight!==null)update({customHeight});}} />
        </PropertyRow>
        {proportionalHeight&&<PropertyRow label="高度占比" hint="以当前画布的可用高度为基准。窗口变化时，高度随之调整。">
          <OptionPicker numericValues={[...heightPercentStops]} value={String(widget.heightPercent)}
            options={heightPercentStops.map(value=>({value:String(value),label:`${value}%`}))}
            onChange={value=>update({heightPercent:Number(value) as NonNullable<PageWidget['heightPercent']>})} />
        </PropertyRow>}
      </>} titleSettings={<>
            <PropertyRow label="标题字号">
              <InputNumber min={10} max={24} precision={0} suffix="px" value={appearance.titleFontSize??12} onChange={value=>patchAppearance({titleFontSize:value??12})} />
            </PropertyRow>
            <PropertyRow label="标题字体">
              <Select value={appearance.titleFontFamily??'inherit'} options={widgetFontOptions} onChange={titleFontFamily=>patchAppearance({titleFontFamily})} />
            </PropertyRow>
            <PropertyRow label="标题颜色">
              <ColorPicker value={appearance.titleColor??''} disabledAlpha allowClear showText onClear={()=>patchAppearance({titleColor:undefined})}
                onChange={color=>patchAppearance({titleColor:color.toHexString()})} />
            </PropertyRow>
            <PropertyRow label="标题字重">
              <Select<'inherit' | 'normal' | 'bold'> value={appearance.titleWeight??'inherit'} options={[{value:'inherit',label:'跟随主题'},{value:'normal',label:'常规'},{value:'bold',label:'加粗'}]}
                onChange={value=>patchAppearance({titleWeight:value==='normal'||value==='bold'?value:undefined})} />
            </PropertyRow>
            <PropertyRow label="标题斜体">
              <Switch size="small" checked={appearance.titleItalic===true} onChange={titleItalic=>patchAppearance({titleItalic})} />
            </PropertyRow>
            <PropertyRow label="标题对齐">
              <Select value={appearance.titleAlign??'left'} options={[...textAlignmentOptions]} onChange={titleAlign=>patchAppearance({titleAlign})} />
            </PropertyRow>
            <PropertyRow label="标题下间距">
              <InputNumber min={0} max={40} precision={0} suffix="px" value={appearance.titleGap??0} onChange={value=>patchAppearance({titleGap:value??0})} />
            </PropertyRow>
      </>} descriptionSettings={<>
          <PropertyRow label="组件说明">
            <Input.TextArea value={appearance.subtitle} maxLength={160} placeholder="填写组件用途或数据范围" autoSize={{minRows:2,maxRows:4}}
              onChange={event=>patchAppearance({subtitle:event.target.value})} />
          </PropertyRow>
            <PropertyRow label="说明字号">
              <InputNumber min={10} max={24} precision={0} suffix="px" value={appearance.subtitleFontSize??12} onChange={value=>patchAppearance({subtitleFontSize:value??12})} />
            </PropertyRow>
            <PropertyRow label="说明颜色">
              <ColorPicker value={appearance.subtitleColor??''} disabledAlpha allowClear showText onClear={()=>patchAppearance({subtitleColor:undefined})}
                onChange={color=>patchAppearance({subtitleColor:color.toHexString()})} />
            </PropertyRow>
            <PropertyRow label="说明对齐">
              <Select value={appearance.subtitleAlign??'left'} options={[...textAlignmentOptions]} onChange={subtitleAlign=>patchAppearance({subtitleAlign})} />
            </PropertyRow>
      </>} actionSettings={widget.type==='record-list'&&(publishedForm ? <BusinessProperties roles={roles} widget={widget} tab="toolbar"
        fields={publishedFields} view={listActionsView} onChange={update} disabled={disabled||sourceOpen} /> : listSourceNotice)} contentSettings={<>
        {tree&&<TreeContent {...tree} />}
        {widget.type==='chart'&&<PropertySubgroup title="图表展示">
          <PropertyRow label="图表类型"><Select value={widget.chartType??'bar'} options={[{label:'对比柱状图',value:'bar'},{label:'趋势折线图',value:'line'},{label:'占比环形图',value:'pie'},{label:'排行表',value:'rank-table'}]} onChange={chartType=>update({chartType})} /></PropertyRow>
          {seriesChart&&<>
            <PropertyRow label="图表高度" hint="设置图表内容的高度。组件整体尺寸在「布局与容器」中设置。">
              <InputNumber min={160} max={600} step={20} suffix="px" value={widget.height??280} onChange={height=>update({height:height??280})} />
            </PropertyRow>
            {paletteSetting}
            <PropertyRow label="显示图例"><Switch size="small" checked={appearance.showLegend!==false} onChange={showLegend=>patchAppearance({showLegend})} /></PropertyRow>
            <PropertyRow label="数值标签"><Switch size="small" checked={appearance.showLabels===true} onChange={showLabels=>patchAppearance({showLabels})} /></PropertyRow>
            {widget.chartType==='line'&&<PropertyRow label="平滑曲线"><Switch size="small" checked={appearance.smooth===true} onChange={smooth=>patchAppearance({smooth})} /></PropertyRow>}
          </>}
        </PropertySubgroup>}
        {widget.type==='metric'&&<PropertySubgroup title="数值样式">{paletteSetting}</PropertySubgroup>}
        {widget.type==='workspace'&&<PropertySubgroup title="工作台模块" hint="按当前登录账号的业务权限加载内容。">
          <PropertyRow label="展示模块">
            <Select value={widget.workspaceModule||'overview'} options={[{value:'overview',label:'工作概览'},{value:'continuation',label:'未完成工作'},{value:'recent',label:'最近工作'},{value:'support',label:'待办与申请'},{value:'forms',label:'业务表单'}]} onChange={workspaceModule=>update({workspaceModule})} />
          </PropertyRow>
        </PropertySubgroup>}
      </>}/>
      {widget.type==='record-list'&&<div data-property-section="interaction"><BusinessProperties roles={roles} widget={widget} tab="interaction"
        fields={publishedFields} view={publishedView} onChange={update} disabled={disabled||sourceOpen||!publishedForm} /></div>}
      {tree&&<TreeInteraction {...tree} />}
      {widget.type==='chart'&&<PropertyGroup title="图表交互" section="interaction" hint="图表可联动使用同一业务来源的列表、树状视图、指标和其他图表。">
        <PropertyRow label="点击图表">
          <Select value={widget.interaction??'filter'} options={[{label:'筛选数据',value:'filter'},{label:'打开业务明细',value:'drilldown'},{label:'进入来源表单',value:'navigate'},{label:'不触发联动',value:'none'}]} onChange={interaction=>update({interaction})} />
        </PropertyRow>
        {(!widget.interaction||widget.interaction==='filter')&&<>
          <PropertyRow label="目标组件" hint={usesPageFilters?'可以指定同源组件。留空时使用本页的全局筛选。':'选择使用同一业务来源的组件。'}>
            <Select mode="multiple" value={widget.targetWidgetIds||[]} options={definition.widgets
              .filter(item=>item.id!==widget.id&&item.type!=='record-filter'&&!isManualTree(item)&&widgetSourceId(definition,item)===widgetSource)
              .map(item=>({label:item.title,value:item.id}))} onChange={targetWidgetIds=>update({targetWidgetIds})} />
          </PropertyRow>
          {usesPageFilters&&widget.dimension&&!widget.targetWidgetIds?.length&&!definition.filterFields.includes(widget.dimension)&&
            <Alert type="info" showIcon message="请将分组字段加入全局筛选" action={<Button size="small" onClick={()=>onPanel('filters')}>配置</Button>} />}
        </>}
      </PropertyGroup>}
      <PropertyGroup title="组件访问" defaultOpen={false} hint={<>匹配任一权限组即可访问组件。未配置适用对象时继承页面访问范围；删除全部权限组后仅管理员可见。服务端不返回无权访问的组件配置与统计数据。</>}>
        <ToolbarGroups scope="access" groups={widget.accessGroups??[{id:'default-access',name:'默认权限组',roleIds:widget.roleIds||[],actions:[]}]} roles={roles} disabled={disabled||sourceOpen} onChange={accessGroups=>update({accessGroups})} renderGroup={()=>null}/>

      </PropertyGroup>

    </>}
    {tab === 'data' && widget.type !== 'workspace' && <>
      {widget.type!=='record-filter'&&<PropertyGroup title="数据来源" hint={tree?'自定义节点无需绑定表单。切换方式时保留已配置的节点和分组字段。':undefined}>
        {tree&&<div className="component-tree-source-mode">
          <Segmented<TreeSettings['mode']> block aria-label="树状视图数据来源" value={tree.settings.mode}
            options={[{value:'manual',label:'自定义节点'},{value:'fields',label:'按字段生成'}]} onChange={changeTreeMode} />
        </div>}
        {!manualTree&&<PropertyRow label="业务来源" hint="来源统一在「应用配置 → 业务数据」中管理。也可右键组件，选择「业务配置 → 字段与录入」打开当前来源。">
          <Select showSearch optionFilterProp="label" placeholder="选择业务数据来源" value={widgetSource}
            options={forms.map(form=>({label:form.name,value:form.id}))} onChange={changeWidgetSource} />
        </PropertyRow>}
        {(recordUsesGlobalFilters || recordFilterSources.length>0)&&<PropertyRow label="筛选联动" hint={widget.type==='record-list'?'这些筛选会限制本列表的记录范围。列表内的查询条件可在下方单独配置。':'这些筛选会限制树状视图中的记录范围。'}>
          <div className="component-list-filter-links">
            {recordUsesGlobalFilters&&<Button type="link" size="small" disabled={disabled||sourceOpen} onClick={()=>onPanel('filters')}>全局筛选</Button>}
            {recordFilterSources.map(item=><Button key={item.id} type="link" size="small" disabled={disabled||sourceOpen||!props.onConfigureListFilter}
              title={item.title} aria-label={`配置联动 ${item.title}`} onClick={()=>props.onConfigureListFilter?.(item)}>{item.title}</Button>)}
          </div>
        </PropertyRow>}
      </PropertyGroup>}
      {tree&&manualTree&&<TreeNodes {...tree} editor={props.treeEditor} disabled={disabled||sourceOpen} />}
      {renderTreeFields()}
      {tree&&<TreeLinks {...tree} definition={definition} sourceId={widgetSource} targetSource={props.treeTargetSource} />}
      {statistical && (!widgetSourceId(definition,widget) ? renderMetricSections(<Alert type="info" message="请先选择业务来源" />)
        : !publishedMetricSource ? renderMetricSections(<Alert type={props.publishedSource?.error?'warning':'info'} showIcon
          message={props.publishedSource?.error?'读取已发布的业务来源失败':publishedForm?'请先发布业务数据来源':'正在读取已发布的业务来源'} description={props.publishedSource?.error} />)
        : <MetricCalculationEditor key={`${widget.id}:${publishedMetricSource.id}`} widget={widget} fields={publishedFields}
          disabled={disabled||sourceOpen} onApply={update} renderSections={renderMetricSections}
          renderSharedPicker={(binding,onSelect) => <SharedMetricPicker sourceId={widgetSourceId(definition,widget)} value={binding.sharedMetricId}
            version={binding.sharedMetricVersion} expression={binding.expression} disabled={disabled||sourceOpen} onChange={onSelect} />} />)}

      {widget.type==='record-filter' ? <>
        <PropertyGroup title={linkedFilterTargets.length?`联动组件（${linkedFilterTargets.length}）`:'联动组件'} section="filter-targets"
          hint="首个目标决定业务来源。清空目标后可以选择其他来源。">
          <PropertyRow label="目标组件" stacked hint={hasBlockedFilterTargets?'当前筛选含审批状态或记录系统字段。移除这些字段后可联动指标卡和图表。':undefined}>
            <Select mode="multiple" showSearch optionFilterProp="label" value={widget.targetWidgetIds??[]}
              disabled={disabled||sourceOpen}
              notFoundContent="请先在画布上为目标组件配置业务来源"
              placeholder="选择画布上的组件" options={filterTargetOptions} onChange={changeFilterTargets} />
          </PropertyRow>
          {canChooseAllTargets&&<PropertyRow label="批量选择">
            <Button size="small" disabled={disabled||sourceOpen||filterTargetOptions.every(option=>option.disabled||widget.targetWidgetIds?.includes(option.value))}
              onClick={()=>changeFilterTargets(filterTargetOptions.filter(option=>!option.disabled).map(option=>option.value))}>
              全选同源组件
            </Button>
          </PropertyRow>}
          {linkedFilterTargets.length>0&&<PropertyRow label="业务来源" hint="由选中的联动组件自动确定。">
            <Typography.Text ellipsis={{tooltip:formName(filterSourceId)}}>{formName(filterSourceId)}</Typography.Text>
          </PropertyRow>}
        </PropertyGroup>
        {linkedFilterTargets.length>0&&<PropertyGroup title="筛选条件">
          {publishedForm ? widget.filterSettings?.schemes != null ?
            <FilterSchemes settings={widget.filterSettings} names={widget.filterFields??[]}
              options={[
                ...publishedFields.map(field=>({value:field.field_name,label:field.label,available:Boolean(field.searchable||field.sortable),choice:false})),
                ...(onlyRecordTargets ? [
                  ...RECORD_METADATA_FIELDS.map(field=>({value:field.fieldName,label:field.label,system:true,choice:false,controlLabel:field.controlLabel})),
                  ...approvalFilter,
                ] : []),
              ]}
              roles={roles} disabled={disabled||sourceOpen} selected={preview?.filterScheme.id} onSelect={preview?.filterScheme.onSelect}
              onChange={settings=>updateFilter({filterSettings:{...widget.filterSettings,...settings}})}>{null}</FilterSchemes> :
            <PropertyRow label="筛选字段" hint="选择的字段会显示在画布上。业务字段需在来源中启用搜索或排序。">
              <Select mode="multiple" maxCount={30} showSearch optionFilterProp="label" placeholder="选择筛选字段"
                value={widget.filterFields ?? (listActionsView?.filters?.filter(field=>field.enabled!==false).map(field=>field.fieldName)
                  ?? publishedFields.filter(field=>field.searchable).map(field=>field.field_name))}
                options={[
                  ...publishedFields.filter(field=>field.searchable||field.sortable||widget.filterFields?.includes(field.field_name))
                    .map(field=>({value:field.field_name,label:field.label})),
                  ...(onlyRecordTargets?approvalFilter:[]),
                ]}
                onChange={filterFields=>updateFilter({filterFields,filterSettings:{...widget.filterSettings,
                  requiredFields:widget.filterSettings?.requiredFields?.filter(field=>filterFields.includes(field))}})} />
            </PropertyRow> : <Alert type={props.publishedSource?.error?'warning':'info'} showIcon
              message={props.publishedSource?.error?'读取已发布的业务来源失败':'正在读取已发布的业务来源'} description={props.publishedSource?.error} />}
        </PropertyGroup>}
      </> : widget.type !== 'record-list' ? null : publishedForm ? <BusinessProperties roles={roles} widget={widget} tab="data" fields={publishedFields} view={publishedView} onChange={update} disabled={disabled||sourceOpen}
        approvalStatusAvailable={publishedForm.runtime_approval_available ?? props.approvalStatusAvailable}
        approvalStatusDefaultVisible={publishedForm.runtime_submission_available ?? props.approvalStatusDefaultVisible}
        selectedDisplayGroup={preview?.displayGroup.id}
        onSelectDisplayGroup={preview?.displayGroup.onSelect}
        selectedFilterScheme={preview?.filterScheme.id}
        onSelectFilterScheme={preview?.filterScheme.onSelect} /> : widgetSourceId(definition, widget) ? <Alert type={props.publishedSource?.error ? 'warning' : 'info'} showIcon message={props.publishedSource?.error ? '加载来源表单失败' : '正在读取来源表单'} description={props.publishedSource?.error} /> : null}
    </>}
  </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="点击左侧组件配置属性" />;
  else if (panel==='style'||panel==='compatibility') content=<>
    <PropertyGroup title="基本信息">
      <PropertyRow label="页面名称">
        <Input value={definition.title} maxLength={100} onChange={event=>onChange({...definition,title:event.target.value})} />
      </PropertyRow>
    </PropertyGroup>
    <PropertyGroup title="页面布局" defaultOpen={false}>
      <PropertyRow label="组件间距">
        <InputNumber min={0} max={32} suffix="px" value={definition.style?.componentGap??12} onChange={componentGap=>updateStyle({componentGap:componentGap??12})} />
      </PropertyRow>
      <PropertyRow label="方格尺寸">
        <InputNumber min={16} max={88} suffix="px" value={definition.style?.gridSize??44} onChange={value=>updateStyle({gridSize:value??44})} />
      </PropertyRow>
      {definition.filterFields.length>0&&<PropertyRow label="筛选器布局" hint="用于页面级全局筛选。独立筛选组件随画布布局。"><Select value={definition.style?.filterTheme??'toolbar'} options={[{label:'顶部工具栏',value:'toolbar'},{label:'嵌入画布',value:'inline'},{label:'侧边筛选面板',value:'panel'}]} onChange={filterTheme=>updateStyle({filterTheme})} /></PropertyRow>}
      <PropertyAdvanced title="刷新设置">
        <PropertyRow label="刷新间隔" hint="0 表示关闭。仅在浏览页面且页面可见时刷新，同页多个来源采用最短间隔。">
          <InputNumber min={0} max={86400} step={10} value={definition.style?.refreshInterval??0} suffix="秒" onChange={value=>updateStyle({refreshInterval:value??0})} />
        </PropertyRow>
      </PropertyAdvanced>
    </PropertyGroup>
    <PropertyGroup title="页面主题" defaultOpen={false}>
      <PropertyRow label="主题预设" stacked>
        <div role="group" className="analytics-editor-presets">
          {([
            {value:'clean',label:'简洁',background:'#f6f8fa',palette:'manufacturing'},
            {value:'factory',label:'制造',background:'#edf4f5',palette:'manufacturing'},
            {value:'executive',label:'经营',background:'#f1f3f8',palette:'business'},
          ] as const).map(preset=><button key={preset.value} type="button" disabled={disabled||sourceOpen}
            className="analytics-editor-preset" aria-pressed={(definition.style?.preset??'clean')===preset.value}
            onClick={()=>updateStyle({preset:preset.value,background:preset.background,chartPalette:preset.palette,cardBorder:preset.value==='executive'?'strong':'light'})}>
            <span className="analytics-editor-preset-sample" style={{background:preset.background}}>{widgetPalettes[preset.palette].map(color=><i key={color} style={{background:color}} />)}</span>
            <span>{preset.label}</span>
          </button>)}
        </div>
      </PropertyRow>
      <PropertyRow label="画布背景"><ColorPicker value={definition.style?.background||'#f6f8fa'} disabledAlpha showText onChange={color=>updateStyle({background:color.toHexString()})} /></PropertyRow>
      <PropertyRow label="图表配色"><Select value={definition.style?.chartPalette??'manufacturing'} options={Object.entries(paletteNames).map(([value,label])=>({value,label}))} onChange={chartPalette=>updateStyle({chartPalette})} /></PropertyRow>
    </PropertyGroup>
    <PresentationSettings page value={definition.style?.componentDefaults} resolved={resolvePresentation(definition,{type:props.workspace?'workspace':undefined})}
      onChange={componentDefaults=>updateStyle({componentDefaults})} />
    {(hasLegacySource||hasLegacyAccess)&&<PropertyGroup title="兼容设置" defaultOpen={panel==='compatibility'} hint="维护当前页面已有的来源与访问规则。">
      {hasLegacySource&&<PropertyRow label="默认业务来源" hint="供继承页面来源的组件和全局筛选使用。更换时会重置这些组件的字段设置。">
        <Select allowClear placeholder="选择业务来源" showSearch optionFilterProp="label" value={definition.sourceFormId}
          options={forms.map(form=>({label:form.name,value:form.id}))} onChange={sourceFormId=>{
            let next:PageDefinition={...definition,sourceFormId,filterFields:[]};
            for (const item of definition.widgets.filter(item=>!item.dataBinding)) next=bindWidgetSource(next,item.id);
            onChange(next);
          }} />
      </PropertyRow>}
      {hasPageSource&&<PropertyRow label="全局筛选">
        <Button size="small" onClick={()=>onPanel('filters')}>配置全局筛选</Button>
      </PropertyRow>}
      {hasLegacyAccess&&<PropertyRow label="页面访问角色" hint="此规则同时检查页面链接访问。留空时允许当前租户的登录用户进入，宿主表单和业务数据权限另行校验。">
        <Select mode="multiple" value={definition.roleIds} options={roles.map(role=>({label:role.label||role.name,value:role.id}))}
          onChange={roleIds=>onChange({...definition,roleIds})} />
      </PropertyRow>}
    </PropertyGroup>}
  </>;
  else if(panel==='filters') content=<PropertyGroup title="全局筛选" section="global-filters" hint="在画布上可以验证筛选结果。">
    <PropertyRow label="筛选字段" hint="作用于使用页面默认业务来源的组件。">
      <Select mode="multiple" maxCount={12} value={definition.filterFields} options={options} onChange={filterFields=>onChange({...definition,filterFields})} />
    </PropertyRow>
  </PropertyGroup>;
  else content=<>
    <div className="analytics-editor-section-title"><strong>组件类型</strong><span>已有 {definition.widgets.length} 个组件</span></div>
    <PropertyHelp>添加后在左侧画布中选中组件，配置数据、样式与交互。</PropertyHelp>
    <div className="analytics-editor-library">{componentTypes.map(({type, title, description, icon}) => {
      const ComponentIcon = componentIcons[icon];
      return <button key={type} aria-label={`添加${title}`} data-property-section={type==='record-filter'?'add-filter':undefined}
        disabled={disabled||definition.widgets.length>=30} onClick={()=>onAdd(type)}>
        <span className="analytics-editor-library-icon"><ComponentIcon /></span>
        <strong>{title}</strong><small>{description}</small><PlusOutlined className="analytics-editor-library-plus" />
      </button>;
    })}</div>
  </>;
  return <section className="property-inspector analytics-editor-panel analytics-editor-form-inspector analytics-editor-panel-embedded" aria-label="页面配置">
    <div className="analytics-editor-heading">
    <PropertyInspectorHeader className="property-inspector-header-compact"
      title={sourceOpen ? (tab === 'form' ? '录入设计' : '流程设计') : panel === 'widget' ? '组件属性' : panel === 'add' ? '添加组件' : '页面与布局'}
      context={panel === 'widget' ? widget?.title : undefined}
      titleAccessory={sourceOpen ? <div ref={props.sourceSlots?.status}/> : props.headerStatus} actions={<>
      {!sourceOpen&&panel==='widget'&&widget&&<><Button type="text" aria-label="复制组件" title="复制组件" size="small" icon={<CopyOutlined />} disabled={disabled||definition.widgets.length>=30} onClick={copyWidget} />
        <Popconfirm title="移除此组件？" description={filterRemovalWarning} onConfirm={()=>removeWidget(widget.id)}>
          <Button type="text" danger size="small" aria-label="删除组件" title="删除组件" disabled={disabled} icon={<DeleteOutlined />} />
        </Popconfirm>
      </>}
      {sourceOpen?<div className="component-source-actions" ref={props.sourceSlots?.actions}/>:props.headerActions}
    </>} />
    {props.status&&<div className="analytics-editor-heading-status">{props.status}</div>}
    </div>
    {panel==='widget'&&(sourceOpen||widget)&&<InspectorTabs activeKey={tab} onChange={value=>onTab(value as WidgetTab)} items={tabs.map(item=>({...item,disabled}))} />}
    {panel!=='widget'&&panel!=='add'&&<InspectorTabs aria-label="页面设置分类" activeKey={panel==='filters'?'filters':'style'} onChange={value=>onPanel(value as Panel)} items={[
      {key:'style',label:'基本'},
      ...(hasPageSource&&(definition.filterFields.length>0||panel==='filters')?[{key:'filters',label:'筛选'}]:[]),
    ].map(item=>({...item,disabled:disabled||sourceOpen}))} />}
    <ConfigProvider componentDisabled={disabled||sourceOpen}><div className="analytics-editor-panel-body property-inspector-compact-body" key={panelKey}
      ref={panelBody} role="region" aria-label="属性内容" tabIndex={0}
      onScroll={event=>scrollPositions.current.set(panelKey,event.currentTarget.scrollTop)}>
      <div className="analytics-widget-properties">{content}</div>
    </div></ConfigProvider>
    <Modal title={sourceChangeRequest&&'treeMode' in sourceChangeRequest?'切换到自定义节点':'更换业务来源'}
      open={Boolean(sourceChangeRequest&&sourceChange)} okText="确认更换" cancelText="取消"
      okButtonProps={{disabled:disabled||sourceOpen}}
      onCancel={()=>setSourceChangeRequest(undefined)} onOk={()=>{
        if (!sourceChange || disabled || sourceOpen) return;
        onChange(sourceChange.definition);
        setSourceChangeRequest(undefined);
      }}>
      {sourceChangeRequest&&sourceChange&&<>
        <Typography.Paragraph>{'treeMode' in sourceChangeRequest
          ? '自定义节点不接收筛选和图表条件。切换后会移除以下联动，若筛选组件没有其他目标，发布前需重新指定。'
          : `「${widget?.title}」将使用「${formName(sourceChangeRequest.formId)}」，并更新以下配置。`}</Typography.Paragraph>
        <ul>{sourceChange.impacts.map(impact=><li key={impact}>{impact}</li>)}</ul>
      </>}
    </Modal>
  </section>;
}
