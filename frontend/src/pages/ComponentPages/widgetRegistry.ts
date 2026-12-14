import type { ComponentType } from 'react';
import type { FilterSettings } from './businessComponents';
import type { WidgetRendererProps } from './widgetRenderers';
import type { TreeSettings } from './recordTree';

interface WidgetDefaultContext {
  filterFields: readonly string[];
  firstField?: string;
}

interface WidgetDefaults {
  width: 6 | 8 | 12 | 18 | 24;
  showFilters?: boolean;
  dimension?: string;
  groupByFields?: string[];
  treeSettings?: Partial<TreeSettings>;
  standaloneFilter?: boolean;
  filterFields?: string[];
  targetWidgetIds?: string[];
  filterSettings?: FilterSettings;
}

interface WidgetDescriptor {
  title: string;
  description: string;
  icon: string;
  workspaceOnly: boolean;
  requiresForm: boolean;
  usesPageQuery: boolean;
  aiAddable: boolean;
  defaults: (context: WidgetDefaultContext) => WidgetDefaults;
  loadRenderer: () => Promise<{ default: ComponentType<WidgetRendererProps> }>;
}

const fullWidthDefaults = (): WidgetDefaults => ({ width: 24, showFilters: false });

export const widgetRegistry = {
  'record-list': {
    title: '业务列表',
    description: '分页、录入、详情和审批',
    icon: 'table',
    workspaceOnly: false,
    requiresForm: true,
    usesPageQuery: true,
    aiAddable: true,
    defaults: fullWidthDefaults,
    loadRenderer: () => import('./widgetRenderers').then(module => ({ default: module.RecordListRenderer })),
  },
  metric: {
    title: '指标卡',
    description: '展示记录数或数值汇总',
    icon: 'number',
    workspaceOnly: false,
    requiresForm: true,
    usesPageQuery: true,
    aiAddable: true,
    defaults: (): WidgetDefaults => ({ width: 6, showFilters: false }),
    loadRenderer: () => import('./widgetRenderers').then(module => ({ default: module.StatisticalRenderer })),
  },
  chart: {
    title: '分组图表',
    description: '柱状、折线、环形图和排行',
    icon: 'chart',
    workspaceOnly: false,
    requiresForm: true,
    usesPageQuery: true,
    aiAddable: true,
    defaults: ({ filterFields, firstField }: WidgetDefaultContext): WidgetDefaults => ({
      ...fullWidthDefaults(),
      dimension: filterFields[0] || firstField,
    }),
    loadRenderer: () => import('./widgetRenderers').then(module => ({ default: module.StatisticalRenderer })),
  },
  'record-tree': {
    title: '树状视图',
    description: '自定义节点，或按业务字段分层展示记录',
    icon: 'tree',
    workspaceOnly: false,
    requiresForm: true,
    usesPageQuery: true,
    aiAddable: false,
    defaults: ({filterFields, firstField}: WidgetDefaultContext): WidgetDefaults => {
      const group = filterFields[0] || firstField;
      return {
        width: 8, showFilters: false, groupByFields: group ? [group] : [],
        treeSettings: {mode: 'manual', nodes: [
          {id: 'root', parentId: null, name: '根节点', value: 'ROOT'},
          {id: 'first', parentId: 'root', name: '子节点 1', value: 'NODE_1'},
          {id: 'second', parentId: 'root', name: '子节点 2', value: 'NODE_2'},
        ]},
      };
    },
    loadRenderer: () => import('./widgetRenderers').then(module => ({ default: module.RecordTreeRenderer })),
  },
  'record-filter': {
    title: '联动筛选',
    description: '一组查询条件控制多个同源组件',
    icon: 'filter',
    workspaceOnly: false,
    requiresForm: true,
    usesPageQuery: false,
    aiAddable: false,
    defaults: (): WidgetDefaults => ({
      width: 24,
      standaloneFilter: true,
      filterFields: [],
      targetWidgetIds: [],
      filterSettings: { showKeyword: false },
    }),
    loadRenderer: () => import('./widgetRenderers').then(module => ({ default: module.FilterRenderer })),
  },
  workspace: {
    title: '工作台模块',
    description: '概览、未完成工作、待办、最近工作和业务入口',
    icon: 'database',
    workspaceOnly: true,
    requiresForm: false,
    usesPageQuery: false,
    aiAddable: false,
    defaults: fullWidthDefaults,
    loadRenderer: () => import('./widgetRenderers').then(module => ({ default: module.WorkspaceRenderer })),
  },
} as const satisfies Record<string, WidgetDescriptor>;

export type WidgetType = keyof typeof widgetRegistry;
export type AiAddableWidgetType = {
  [Type in WidgetType]: (typeof widgetRegistry)[Type]['aiAddable'] extends true ? Type : never;
}[WidgetType];

function isWidgetType(type: string): type is WidgetType {
  return Object.prototype.hasOwnProperty.call(widgetRegistry, type);
}

export function isWidgetAvailable(type: string, workspace = false): type is WidgetType {
  return isWidgetType(type) && (workspace || !widgetRegistry[type].workspaceOnly);
}

export function isAiAddableWidgetType(type: string): type is AiAddableWidgetType {
  return isWidgetType(type) && widgetRegistry[type].aiAddable;
}

export function listWidgets(workspace = false) {
  return Object.keys(widgetRegistry)
    .filter(type => isWidgetAvailable(type, workspace))
    .map(type => ({ type, ...widgetRegistry[type] }));
}
