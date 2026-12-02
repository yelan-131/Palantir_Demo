import type {WidgetType} from './model';

export function defaultInspectorTab(type:WidgetType|undefined):'basic'|'data' {
  return type === 'record-list' ? 'data' : 'basic';
}

/** Source editors opened from the context menu retain their tabs until exited. */
export function inspectorTabs(type:WidgetType|undefined, sourceAvailable:boolean, sourceOpen=false) {
  const hasComponent = Boolean(type) || !sourceOpen;
  const tabs = hasComponent ? [{key:'basic',label:'基本'}] : [];
  if (hasComponent && type !== 'workspace') tabs.push({key:'data',label:type==='record-list'?'列表':'数据'});
  if (sourceOpen || (type === 'record-list' && sourceAvailable)) tabs.push({key:'form',label:'录入'},{key:'flow',label:'流程'});
  return tabs;
}
