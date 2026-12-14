import type {PageWidget} from './model';
import type {StructuredFilter} from './filterControls';

export const treeMaxNodes = 500;
export const treeMaxDepth = 12;

/** Stable identity and sibling order are independent of the displayed name and business value. */
export interface TreeNode {
  id: string;
  parentId: string | null;
  name: string;
  value: string;
  icon?: 'auto' | 'folder' | 'tag' | 'package' | 'layers' | 'settings';
  disabled?: boolean;
}

export interface TreeSettings {
  mode: 'manual' | 'fields';
  nodes: TreeNode[];
  search: boolean;
  lines: boolean;
  icons: boolean;
  counts: boolean;
  keys: boolean;
  folder: boolean;
  level: 'all' | 'none' | 'one' | 'two';
  click: 'one' | 'many' | 'toggle';
  scope: 'all' | 'leaf';
  draggable: boolean;
  indent: number;
  height: number;
  send: 'value' | 'name' | 'path';
  manualTargetId?: string | null;
  fieldTargetId?: string | null;
  matchField?: string | null;
  include: boolean;
}

export interface TreeSelection {
  id: string;
  output: string;
  recordIds?: number[];
}

export interface TreeEditor {
  selectedId?: string;
  onSelect: (id: string) => void;
  onChange: (nodes: TreeNode[], selectedId?: string) => void;
}

const defaults: TreeSettings = {
  mode: 'fields', nodes: [], search: true, lines: true, icons: true, counts: true, keys: false,
  folder: true, level: 'all', click: 'one', scope: 'all', draggable: true, indent: 22, height: 34,
  send: 'value', include: true,
};

export function treeSettings(widget: PageWidget): TreeSettings {
  return {...defaults, ...widget.treeSettings};
}

export function treePath(nodes: TreeNode[], id: string): TreeNode[] {
  const path: TreeNode[] = [];
  let node = nodes.find(item => item.id === id);
  while (node && path.length < treeMaxDepth) {
    path.unshift(node);
    const parent = node.parentId;
    if (!parent) break;
    node = nodes.find(item => item.id === parent);
  }
  return path;
}

export function treeOutput(nodes: TreeNode[], id: string, send: TreeSettings['send']): string {
  if (send === 'path') return treePath(nodes, id).map(node => node.name).join(' / ');
  return nodes.find(node => node.id === id)?.[send] ?? '';
}

export function addTreeNode(nodes: TreeNode[], parentId: string | null, afterId?: string): TreeNode[] {
  if (nodes.length >= treeMaxNodes) return nodes;
  if (parentId) {
    const path = treePath(nodes, parentId);
    if (!path.length || path.length >= treeMaxDepth) return nodes;
  }
  const at = afterId ? nodes.findIndex(node => node.id === afterId && node.parentId === parentId) + 1 : nodes.length;
  if (afterId && !at) return nodes;
  let serial = nodes.length + 1;
  while (nodes.some(node => node.value === 'NODE_' + serial)) serial++;
  const id = 'node-' + Date.now() + '-' + Math.random().toString(36).slice(2, 10);
  return [...nodes.slice(0, at), {id, parentId, name: '新节点', value: 'NODE_' + serial}, ...nodes.slice(at)];
}

/** Moving a branch must keep all its descendants within the depth limit. */
function branchDepths(nodes: TreeNode[], id: string) {
  const children = new Map<string, string[]>();
  for (const node of nodes) {
    if (!node.parentId) continue;
    const siblings = children.get(node.parentId) ?? [];
    siblings.push(node.id);
    children.set(node.parentId, siblings);
  }
  const depths = new Map([[id, 1]]);
  for (const [parent, depth] of depths) {
    for (const child of children.get(parent) ?? []) {
      if (!depths.has(child)) depths.set(child, depth + 1);
    }
  }
  return depths;
}

export function removeTreeNode(nodes: TreeNode[], id: string): TreeNode[] {
  if (!nodes.some(node => node.id === id)) return nodes;
  const removed = branchDepths(nodes, id);
  return nodes.filter(node => !removed.has(node.id));
}

export function reparentTreeNode(nodes: TreeNode[], id: string, parentId: string | null): TreeNode[] {
  const node = nodes.find(item => item.id === id);
  if (!node || node.parentId === parentId) return nodes;
  if (parentId) {
    const path = treePath(nodes, parentId);
    if (!path.length || path.some(ancestor => ancestor.id === id)) return nodes;
    if (path.length + Math.max(...branchDepths(nodes, id).values()) > treeMaxDepth) return nodes;
  }
  return [...nodes.filter(item => item !== node), {...node, parentId}];
}

export function moveTreeNode(nodes: TreeNode[], id: string, targetId: string, where: 'before' | 'after' | 'into'): TreeNode[] {
  const node = nodes.find(item => item.id === id);
  const target = nodes.find(item => item.id === targetId);
  if (!node || !target || id === targetId) return nodes;
  const parentId = where === 'into' ? target.id : target.parentId;
  const next = reparentTreeNode(nodes, id, parentId);
  if (node.parentId !== parentId && next === nodes) return nodes;
  const siblings = nodes.filter(item => item.id !== id);
  const at = where === 'into' ? siblings.length : siblings.indexOf(target) + Number(where === 'after');
  siblings.splice(at, 0, node.parentId === parentId ? node : {...node, parentId});
  return siblings.every((item, i) => item === nodes[i]) ? nodes : siblings;
}

/** List conditions use the normal record API and combine with the list's own filters. */
export function treeListFilters(widgets: PageWidget[], selections: Record<string, TreeSelection[]>, target: string) {
  const filters: StructuredFilter[] = [];
  for (const widget of widgets) {
    const selected = selections[widget.id];
    if (widget.type !== 'record-tree' || !selected?.length) continue;
    const settings = treeSettings(widget);
    if (settings.click === 'toggle') continue;
    if (settings.mode === 'fields') {
      if (settings.fieldTargetId !== target) continue;
      const ids = [...new Set(selected.flatMap(item => item.recordIds ?? []))];
      if (ids.length > 1000) return {filters, error: '关联记录超过 1000 条，请缩小树状视图的选择范围。'};
      if (ids.length) filters.push({field: '_record_id', op: 'in', value: ids});
    } else if (settings.manualTargetId === target && settings.matchField) {
      const {nodes, include, send} = settings;
      const chosen = new Set(selected.map(item => item.id));
      const values = new Set<string>();
      for (const node of nodes) {
        if (!chosen.has(node.id) && !(include && treePath(nodes, node.id).some(parent => chosen.has(parent.id)))) continue;
        values.add(treeOutput(nodes, node.id, send));
      }
      if (values.size > 100) return {filters, error: '关联节点值超过 100 个，请缩小树状视图的选择范围。'};
      if (values.has('')) return {filters, error: '请先补全所选节点的联动值。'};
      if (values.size) filters.push({field: settings.matchField, op: 'in', value: [...values]});
    }
  }
  return {filters};
}
