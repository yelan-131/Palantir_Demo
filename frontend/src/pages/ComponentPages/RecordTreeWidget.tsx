import {useEffect, useMemo, useRef, useState, type CSSProperties, type DragEvent, type ReactElement} from 'react';
import {
  CheckOutlined, DeploymentUnitOutlined, EyeOutlined, FileTextOutlined, FolderOutlined, HolderOutlined,
  PlusOutlined, RightOutlined, SearchOutlined, SettingOutlined, SwitcherOutlined, TagOutlined,
} from '@/components/Icon/ant';
import {approvalStatusLabels, type PlatformFormField} from '@/services/api';
import {choiceLabel} from '@/utils/formControls';
import {APPROVAL_STATUS_FIELD, APPROVAL_STATUS_LABEL} from './businessComponents';
import {
  addTreeNode, moveTreeNode, treeMaxNodes, treeOutput, type TreeNode, type TreeSelection, type TreeSettings,
} from './recordTree';
import type {WidgetRendererProps} from './widgetRenderers';
import './record-tree-widget.css';

export interface RecordTreeRecord {
  id: number;
  data?: Record<string, unknown>;
  field_states?: Record<string, {visible?: boolean; masked?: boolean}>;
  _approval?: {status: string} | null;
}

export interface TreeControls extends Pick<WidgetRendererProps, 'treeEditor' | 'treeSelection' | 'onTreeSelect'> {
  settings: TreeSettings;
}

interface FieldSource {
  records: readonly RecordTreeRecord[];
  fields: readonly PlatformFormField[];
  groupByFields: readonly string[];
  titleField?: string | null;
}

interface RecordTreeWidgetProps extends TreeControls, FieldSource {
  onOpenRecord?: (recordId: number) => void;
}

interface ViewNode extends TreeNode {
  children: ViewNode[];
  recordIds?: number[];
}

const nodeIcons = {
  folder: FolderOutlined, package: DeploymentUnitOutlined, tag: TagOutlined,
  layers: SwitcherOutlined, settings: SettingOutlined,
};

function manualTree(nodes: TreeNode[]) {
  const byId = new Map<string, ViewNode>();
  const roots: ViewNode[] = [];
  for (const node of nodes) byId.set(node.id, {...node, children: []});
  for (const node of byId.values()) {
    const parent = node.parentId && byId.get(node.parentId);
    (parent ? parent.children : roots).push(node);
  }
  return {byId, roots, pathLabels: [] as string[]};
}

function fieldValue(record: RecordTreeRecord, name: string) {
  const state = record.field_states?.[name];
  return state?.visible === false || state?.masked ? undefined : record.data?.[name];
}

function isBlank(value: unknown) {
  return value == null || (typeof value === 'string' && !value.trim()) || (Array.isArray(value) && !value.length);
}

function valueLabel(value: unknown, field?: PlatformFormField): string {
  const control = field?.ui_config?.controlType ?? field?.control_type;
  if (field?.field_type === 'enum' || control === 'select') return choiceLabel(value, field?.enum_values);
  if (Array.isArray(value)) {
    if (control === 'upload') return value.map(file => file?.name || '附件').join('、');
    return value.map(item => valueLabel(item)).join('、');
  }
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (value && typeof value === 'object') {
    if ((field?.field_type === 'relation' || control === 'relation') && 'label' in value && typeof value.label === 'string') return value.label;
    return JSON.stringify(value);
  }
  return String(value ?? '');
}

function groupValue(record: RecordTreeRecord, name: string, field?: PlatformFormField) {
  if (name === APPROVAL_STATUS_FIELD) {
    const status = record._approval?.status;
    return status
      ? {key: JSON.stringify(status), name: approvalStatusLabels[status] ?? status, value: status}
      : {key: 'missing', name: '无审批记录', value: ''};
  }
  if (record.field_states?.[name]?.masked && record.field_states?.[name]?.visible !== false) {
    return {key: 'masked', name: '受保护', value: ''};
  }
  const value = field && fieldValue(record, name);
  if (isBlank(value)) return {key: 'missing', name: '未填写', value: ''};
  const label = valueLabel(value, field) || '未填写';
  return {key: JSON.stringify(value), name: label, value: typeof value === 'object' ? label : String(value)};
}

function fieldTree({records, fields, groupByFields, titleField}: FieldSource) {
  const usableFields = fields.filter(field => !field.archived);
  const byName = new Map(usableFields.map(field => [field.field_name, field]));
  const automaticTitle = usableFields.find(field => field.visible_in_list && !groupByFields.includes(field.field_name));
  const title = titleField ? byName.get(titleField) : automaticTitle;
  const pathLabels = groupByFields.map(name => name === APPROVAL_STATUS_FIELD
    ? APPROVAL_STATUS_LABEL : byName.get(name)?.label ?? '分组');
  pathLabels.push(title?.label || '记录编号');
  const byId = new Map<string, ViewNode>();
  const roots: ViewNode[] = [];
  for (const record of records) {
    let level = roots;
    let parentId: string | null = null;
    const path: string[] = [];
    for (const field of groupByFields) {
      const {key, name, value} = groupValue(record, field, byName.get(field));
      path.push(field, key);
      const id = JSON.stringify(path);
      let group = byId.get(id);
      if (!group) {
        group = {id, parentId, name, value, children: [], recordIds: []};
        byId.set(id, group);
        level.push(group);
      }
      group.recordIds!.push(record.id);
      parentId = id;
      level = group.children;
    }
    const titleValue = title && fieldValue(record, title.field_name);
    const label = title && !isBlank(titleValue) ? valueLabel(titleValue, title).trim() : '';
    const leaf = {id: String(record.id), parentId, name: label || `记录 #${record.id}`,
      value: String(record.id), children: [], recordIds: [record.id]};
    byId.set(leaf.id, leaf);
    level.push(leaf);
  }
  return {byId, roots, pathLabels};
}

function ancestors(node: ViewNode, byId: Map<string, ViewNode>) {
  const path: ViewNode[] = [];
  let parent = node.parentId && byId.get(node.parentId);
  while (parent && path.length < byId.size) {
    path.unshift(parent);
    parent = parent.parentId && byId.get(parent.parentId);
  }
  return path;
}

function selectionOf(node: ViewNode, byId: Map<string, ViewNode>, settings: TreeSettings): TreeSelection {
  const {id, recordIds} = node;
  if (!recordIds) return {id, output: treeOutput(settings.nodes, id, settings.send)};
  const output = settings.send === 'path'
    ? [...ancestors(node, byId), node].map(item => item.name).join(' / ')
    : node[settings.send];
  return {id, output, recordIds};
}

function findMatches(byId: Map<string, ViewNode>, query: string) {
  if (!query) return;
  const matched = new Set<string>();
  for (const node of byId.values()) {
    if (!node.name.toLowerCase().includes(query) && !node.value.toLowerCase().includes(query)) continue;
    matched.add(node.id);
    for (const parent of ancestors(node, byId)) matched.add(parent.id);
  }
  return matched;
}

type DropPosition = 'before' | 'after' | 'into';

function dropPosition(event: DragEvent<HTMLDivElement>): DropPosition {
  const bounds = event.currentTarget.getBoundingClientRect();
  const fraction = (event.clientY - bounds.top) / bounds.height;
  return fraction < .25 ? 'before' : fraction > .75 ? 'after' : 'into';
}

export default function RecordTreeWidget({
  records, fields, groupByFields, titleField, onOpenRecord, settings,
  treeEditor, treeSelection = [], onTreeSelect,
}: RecordTreeWidgetProps) {
  const manual = settings.mode === 'manual';
  const {roots, byId, pathLabels} = useMemo(() => manual ? manualTree(settings.nodes)
    : fieldTree({records, fields, groupByFields, titleField}), [manual, settings.nodes, records, fields, groupByFields, titleField]);
  const [expansion, setExpansion] = useState<ReadonlyMap<string, boolean>>(() => new Map());
  const [expandAll, setExpandAll] = useState<boolean>();
  const [search, setSearch] = useState('');
  const query = settings.search ? search.trim().toLowerCase() : '';
  const matches = useMemo(() => findMatches(byId, query), [byId, query]);
  const editor = manual ? treeEditor : undefined;
  const canDrag = editor && settings.draggable && !query;
  const dragId = useRef<string>();
  const [drop, setDrop] = useState<{id: string; where: DropPosition}>();
  const selected = new Set(treeSelection.map(item => item.id));
  const active = editor?.selectedId && byId.get(editor.selectedId);
  const parentPath = active ? ancestors(active, byId).map(item => item.id) : [];
  const list = useRef<HTMLUListElement>(null);

  // Adding or moving a node in the inspector reveals its path, including a previously collapsed parent.
  useEffect(() => {
    if (!active) return;
    if (matches && !matches.has(active.id)) setSearch('');
    if (parentPath.length) setExpansion(current => {
      const next = new Map(current);
      parentPath.forEach(id => next.set(id, true));
      return next;
    });
  }, [editor?.selectedId, JSON.stringify(parentPath)]);

  useEffect(() => {
    const host = list.current;
    const row = host?.querySelector('.record-tree-row[data-selected="true"]');
    if (!active || !host || !row) return;
    const frame = host.getBoundingClientRect(), rect = row.getBoundingClientRect();
    if (rect.top < frame.top) host.scrollTop += rect.top - frame.top;
    else if (rect.bottom > frame.bottom) host.scrollTop += rect.bottom - frame.bottom;
  }, [active, expansion]);

  // A selected group includes newly loaded records. Keep the linked list in sync after pagination.
  useEffect(() => {
    if (manual || !onTreeSelect || !treeSelection.length) return;
    const next = treeSelection.flatMap(item => {
      const node = byId.get(item.id);
      return node ? [selectionOf(node, byId, settings)] : [];
    });
    if (JSON.stringify(next) !== JSON.stringify(treeSelection)) onTreeSelect(next);
  }, [records]);

  const depthLimit = {none: 0, one: 1, two: 2, all: Infinity}[settings.level];
  const expanded = (id: string, depth: number) => Boolean(query) || (expansion.get(id) ?? expandAll ?? depth < depthLimit);
  const branches = [...byId.values()].filter(node => node.children.length);
  const allExpanded = branches.every(node => expanded(node.id, ancestors(node, byId).length));
  const canFold = settings.folder && branches.length > 0 && !query;

  function toggle(node: ViewNode, depth: number) {
    if (!query) setExpansion(current => new Map(current).set(node.id, !expanded(node.id, depth)));
  }

  function select(node: ViewNode) {
    if (!onTreeSelect) return;
    if (selected.has(node.id)) onTreeSelect(treeSelection.filter(item => item.id !== node.id));
    else {
      const item = selectionOf(node, byId, settings);
      onTreeSelect(settings.click === 'many' ? [...treeSelection, item] : [item]);
    }
  }

  function endDrag() {
    dragId.current = undefined;
    setDrop(undefined);
  }

  function move(event: DragEvent<HTMLDivElement>, target: ViewNode, commit: boolean) {
    const source = dragId.current;
    if (!source || !canDrag) return;
    event.stopPropagation();
    event.preventDefault();
    const where = dropPosition(event);
    if (!commit && drop?.id === target.id && drop.where === where) return;
    const nodes = moveTreeNode(settings.nodes, source, target.id, where);
    if (commit) {
      endDrag();
      if (nodes !== settings.nodes) editor.onChange(nodes, source);
    } else {
      event.dataTransfer.dropEffect = nodes === settings.nodes ? 'none' : 'move';
      setDrop(nodes === settings.nodes ? undefined : {id: target.id, where});
    }
  }

  function renderLevel(nodes: ViewNode[], depth = 0): ReactElement {
    return <ul className={depth ? 'record-tree-children' : 'record-tree'} role="list" ref={depth ? undefined : list}>
      {nodes.map(node => {
        const {id, name, value, children, recordIds} = node;
        if (matches && !matches.has(id)) return null;
        const branch = children.length > 0;
        const open = branch && expanded(id, depth);
        const label = name.trim() || '未命名节点';
        const Icon = node.icon && node.icon !== 'auto' ? nodeIcons[node.icon]
          : branch ? FolderOutlined : manual ? TagOutlined : FileTextOutlined;
        const chosen = treeEditor ? Boolean(active && active.id === id) : selected.has(id);
        const selectable = onTreeSelect && settings.click !== 'toggle' && (settings.scope !== 'leaf' || !branch);
        const openRecord = !branch && recordIds && onOpenRecord ? () => onOpenRecord(recordIds[0]) : undefined;
        const disabled = !treeEditor && node.disabled;
        const choose = treeEditor ? () => treeEditor.onSelect(id)
          : selectable ? () => select(node)
          : branch ? () => toggle(node, depth)
          : onTreeSelect ? undefined : openRecord;
        return <li key={id} className="record-tree-node">
          <div className={'record-tree-row ' + (branch ? 'record-tree-group' : 'record-tree-leaf')}
            data-selected={chosen} data-disabled={Boolean(disabled)} data-drop={drop?.id === id ? drop.where : undefined}
            onDragOver={event => move(event, node, false)} onDrop={event => move(event, node, true)}
            onDragLeave={event => {
              if (drop?.id === id && !(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) setDrop(undefined);
            }}>
            {canDrag && <button type="button" className="record-tree-grip" draggable
              aria-label={`拖动${label}调整层级`} title="拖到行中成为子节点，拖到行间调整顺序"
              onClick={() => editor.onSelect(id)} onDragStart={event => {
                event.stopPropagation();
                dragId.current = id;
                event.dataTransfer.setData('application/x-record-tree-node', id);
                event.dataTransfer.effectAllowed = 'move';
                event.dataTransfer.setDragImage(event.currentTarget.parentElement!, 12, 14);
              }} onDragEnd={endDrag}><HolderOutlined /></button>}
            {branch ? <button type="button" className="record-tree-toggle" disabled={Boolean(query)}
              aria-expanded={open} aria-label={`${open ? '收起' : '展开'}${label}`} onClick={() => toggle(node, depth)}>
              <RightOutlined className="record-tree-chevron" />
            </button> : <span className="record-tree-spacer" />}
            <button type="button" className="record-tree-name" onClick={disabled ? undefined : choose}
              disabled={disabled || !choose} aria-pressed={treeEditor || selectable ? chosen : undefined}>
              {settings.icons && <Icon className="record-tree-icon" />}
              <span className="record-tree-label" title={label}>{label}</span>
              {settings.keys && value && value !== name && <span className="record-tree-key" title={value}>{value}</span>}
              {chosen && !treeEditor && <CheckOutlined className="record-tree-check" />}
              {branch && settings.counts && <span className="record-tree-count">{recordIds ? recordIds.length : children.length}{recordIds ? ' 条' : ''}</span>}
            </button>
            {openRecord && onTreeSelect && <button type="button" className="record-tree-detail" aria-label={`查看${label}详情`}
              title="查看记录详情" onClick={openRecord}><EyeOutlined /></button>}
          </div>
          {open && renderLevel(children, depth + 1)}
        </li>;
      })}
    </ul>;
  }

  if (!manual && !groupByFields.length) return <p className="record-tree-status">请在组件属性中添加分组字段。</p>;
  if (!manual && !records.length) return <p className="record-tree-status">暂无记录</p>;
  const depth = editor ? branches.reduce((max, node) => Math.max(max, 2 + ancestors(node, byId).length), roots.length ? 1 : 0) : 0;
  const output = treeSelection.map(item => item.output || '（空值）').join('、');
  return <div className="record-tree-panel" data-lines={settings.lines}
    style={{'--record-tree-row-height': settings.height + 'px', '--record-tree-indent': settings.indent + 'px'} as CSSProperties}>
    {pathLabels.length > 0 && <span className="record-tree-path" aria-label="分组层级">{pathLabels.join('  /  ')}</span>}
    {roots.length > 0 && (settings.search || canFold) && <div className="record-tree-tools">
      {settings.search && <label className="record-tree-search">
        <SearchOutlined />
        <input type="search" value={search} onChange={event => setSearch(event.target.value)}
          placeholder="搜索节点" aria-label="搜索节点" />
      </label>}
      {canFold && <button type="button" onClick={() => {
        setExpandAll(!allExpanded);
        setExpansion(new Map());
      }}>{allExpanded ? '全部收起' : '全部展开'}</button>}
    </div>}
    {!roots.length || matches?.size === 0 ? <p className="record-tree-status">{query ? '未找到匹配节点' : '暂无节点'}</p>
      : renderLevel(roots)}
    {editor && <div className="record-tree-footer">
      <button type="button" disabled={settings.nodes.length >= treeMaxNodes} onClick={() => {
        const nodes = addTreeNode(settings.nodes, null);
        const added = nodes.find(item => !byId.has(item.id));
        if (added) {
          setSearch('');
          editor.onChange(nodes, added.id);
        }
      }}><PlusOutlined />添加根节点</button>
      <span>{settings.nodes.length} 个节点 · {depth} 层</span>
    </div>}
    {onTreeSelect && output && <div className="record-tree-footer" aria-live="polite">
      <span className="record-tree-label" title={output}>{treeSelection.length > 1 ? `已选 ${treeSelection.length} 项` : {value:'节点值', name:'节点名称', path:'完整路径'}[settings.send]} · {output}</span>
      <button type="button" onClick={() => onTreeSelect([])}>清除选择</button>
    </div>}
  </div>;
}
