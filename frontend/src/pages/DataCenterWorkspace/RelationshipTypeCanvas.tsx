import 'reactflow/dist/style.css';
import { useMemo } from 'react';
import { Boxes, Maximize, Minus, Plus } from 'lucide-react';
import ReactFlow, {
  Background, BackgroundVariant, BaseEdge, ControlButton, Controls, EdgeLabelRenderer, Handle, MarkerType, Position,
  getSmoothStepPath, useReactFlow, useStore,
  type Edge, type EdgeProps, type Node, type NodeProps,
} from 'reactflow';
import { Icon } from '../../components/Icon';
import type { RelationshipTypeGroup, RelationshipRelationGroup } from './relationshipTypeGroups';
import { layoutRelationshipTypes } from './relationshipTypeLayout';
import './relationshipTypeExplorer.css';

export { groupRelationshipGraph, type RelationshipTypeGroup, type RelationshipRelationGroup } from './relationshipTypeGroups';

type TypeNodeData = { group: RelationshipTypeGroup; selected: boolean; root: boolean; onSelect: () => void };
type TypeEdgeData = {
  group: RelationshipRelationGroup;
  selected: boolean;
  highlighted: boolean;
  labelOffset: number;
  labelAnchor?: 'source' | 'target';
  onSelect: () => void;
};

function RelationshipTypeNode({ data: { group, selected, root, onSelect } }: NodeProps<TypeNodeData>) {
  return (
    <>
      <Handle type="target" id="target-left" position={Position.Left} />
      <Handle type="source" id="source-left" position={Position.Left} />
      <Handle type="target" id="target-top" position={Position.Top} />
      <Handle type="source" id="source-top" position={Position.Top} />
      <button type="button" className={`relationship-type-flow-node nodrag nopan${selected ? ' is-selected' : ''}`}
        aria-pressed={selected} onClick={onSelect}>
        <Icon icon={Boxes} size={20} />
        <span>
          <strong title={group.name}>{group.name}</strong>
          <small>{root ? '起点 · ' : ''}{group.records.length} 条记录</small>
        </span>
      </button>
      <Handle type="source" id="source-right" position={Position.Right} />
      <Handle type="target" id="target-right" position={Position.Right} />
      <Handle type="source" id="source-bottom" position={Position.Bottom} />
      <Handle type="target" id="target-bottom" position={Position.Bottom} />
    </>
  );
}

function RelationshipTypeEdge(props: EdgeProps<TypeEdgeData>) {
  const { id, source, target, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, markerEnd, data } = props;
  if (!data) return null;
  const { group, selected, highlighted, labelOffset, labelAnchor, onSelect } = data;
  const sameType = source === target;
  const sharedLane = sourcePosition === targetPosition;
  const vertical = sourcePosition === Position.Top || sourcePosition === Position.Bottom;
  const [path, labelX, labelY] = sameType
    ? [`M ${sourceX} ${sourceY} C ${sourceX + 112} ${sourceY - 65}, ${sourceX + 112} ${sourceY + 65}, ${targetX} ${targetY + 6}`, sourceX + 82, sourceY - 28]
    : getSmoothStepPath({ sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition, offset: sharedLane ? 44 : 24 });
  const emphasized = selected || highlighted;
  const anchorX = labelAnchor === 'source' ? sourceX : labelAnchor === 'target' ? targetX : labelX;
  const anchorY = labelAnchor === 'source' ? (sourceY + labelY) / 2 : labelAnchor === 'target' ? (targetY + labelY) / 2 : labelY;
  const x = vertical ? anchorX + labelOffset : labelX;
  const y = vertical ? anchorY : labelY + labelOffset;
  const label = `${group.source.name}${group.symmetric ? '与' : '到'}${group.target.name}，${group.name}，${group.records.length} 条${group.kind === 'candidate' ? '候选' : '关联'}`;
  return (
    <>
      <BaseEdge id={id} path={path} markerEnd={markerEnd}
        style={{
          stroke: emphasized ? 'var(--mf-primary)' : 'var(--mf-muted)',
          strokeWidth: selected ? 2.4 : highlighted ? 2 : 1.4,
          strokeDasharray: group.kind === 'candidate' ? '5 4' : undefined,
        }} />
      <EdgeLabelRenderer>
        <button type="button"
          className={`relationship-type-flow-label nodrag nopan${selected ? ' is-selected' : ''}${highlighted ? ' is-highlighted' : ''}`}
          title={label} aria-label={highlighted ? `${label}，查询依据` : label} aria-pressed={selected} onClick={onSelect}
          style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)` }}>
          <span>{group.name}</span><span className="relationship-type-count">{group.records.length}</span>
        </button>
      </EdgeLabelRenderer>
    </>
  );
}

const nodeTypes = { relationshipType: RelationshipTypeNode };
const edgeTypes = { relationshipGroup: RelationshipTypeEdge };
const fitOptions = { padding: 0.18, maxZoom: 1, minZoom: 0.25 };
const overviewFitOptions = { ...fitOptions, padding: 0.08 };

function RelationshipCanvasControls({ overview }: { overview: boolean }) {
  const { zoomIn, zoomOut, fitView } = useReactFlow();
  const canZoomIn = useStore(state => state.transform[2] < state.maxZoom);
  const canZoomOut = useStore(state => state.transform[2] > state.minZoom);
  return (
    <Controls showZoom={false} showFitView={false} showInteractive={false}>
      <ControlButton title="放大" aria-label="放大" disabled={!canZoomIn} onClick={() => zoomIn()}>
        <Icon icon={Plus} size={14} />
      </ControlButton>
      <ControlButton title="缩小" aria-label="缩小" disabled={!canZoomOut} onClick={() => zoomOut()}>
        <Icon icon={Minus} size={14} />
      </ControlButton>
      <ControlButton title="适应视图" aria-label="适应视图" onClick={() => fitView(overview ? overviewFitOptions : fitOptions)}>
        <Icon icon={Maximize} size={14} />
      </ControlButton>
    </Controls>
  );
}

interface CanvasProps {
  types: readonly RelationshipTypeGroup[];
  relations: readonly RelationshipRelationGroup[];
  selectedTypeId?: number;
  selectedRelationId?: string;
  highlightedEdgeIds?: ReadonlySet<string>;
  overview?: boolean;
  onSelectType: (id: number) => void;
  onSelectRelation: (id: string) => void;
}

export default function RelationshipTypeCanvas({
  types, relations, selectedTypeId, selectedRelationId, highlightedEdgeIds, overview = false, onSelectType, onSelectRelation,
}: CanvasProps) {
  const positions = useMemo(() => layoutRelationshipTypes(types, relations, overview), [types, relations, overview]);
  const nodes: Node<TypeNodeData>[] = types.map(group => ({
    id: String(group.id), type: 'relationshipType', position: positions.get(group.id) ?? { x: 0, y: 0 },
    data: { group, selected: group.id === selectedTypeId, root: !overview && group.level === 0, onSelect: () => onSelectType(group.id) },
  }));
  const edgePairs = new Map<string, RelationshipRelationGroup[]>();
  const outgoing = new Map<number, number>();
  const incoming = new Map<number, number>();
  for (const group of relations) {
    const key = [group.source.id, group.target.id].sort((left, right) => left - right).join(':');
    const pair = edgePairs.get(key) ?? [];
    pair.push(group);
    edgePairs.set(key, pair);
    outgoing.set(group.source.id, (outgoing.get(group.source.id) ?? 0) + 1);
    incoming.set(group.target.id, (incoming.get(group.target.id) ?? 0) + 1);
  }
  const edges: Edge<TypeEdgeData>[] = [...edgePairs.values()].flatMap(pair => pair.map((group, index) => {
    const selected = group.id === selectedRelationId;
    const highlighted = group.records.some(record => highlightedEdgeIds?.has(record.id));
    const source = positions.get(group.source.id) ?? { x: 0, y: 0 };
    const target = positions.get(group.target.id) ?? { x: 0, y: 0 };
    const vertical = overview && source.y !== target.y;
    const sourceSide = vertical ? (source.y < target.y ? 'bottom' : 'top') : (source.x <= target.x ? 'right' : 'left');
    const targetSide = vertical ? (source.y < target.y ? 'top' : 'bottom') : (source.x < target.x ? 'left' : 'right');
    const outgoingCount = outgoing.get(group.source.id) ?? 0;
    const incomingCount = incoming.get(group.target.id) ?? 0;
    const labelAnchor = vertical && Math.max(outgoingCount, incomingCount) > 1
      ? (outgoingCount >= incomingCount ? 'target' : 'source')
      : undefined;
    return {
      id: group.id, source: String(group.source.id), target: String(group.target.id), type: 'relationshipGroup',
      sourceHandle: `source-${sourceSide}`, targetHandle: `target-${targetSide}`,
      markerEnd: group.symmetric ? undefined : {
        type: MarkerType.ArrowClosed, color: selected || highlighted ? 'var(--mf-primary)' : 'var(--mf-muted)', width: 14, height: 14,
      },
      data: {
        group, selected, highlighted, labelOffset: (index - (pair.length - 1) / 2) * (vertical ? 90 : 28),
        labelAnchor, onSelect: () => onSelectRelation(group.id),
      },
    };
  }));
  return (
    <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
      onEdgeClick={(_, edge) => onSelectRelation(edge.id)}
      nodesDraggable={false} nodesConnectable={false} edgesFocusable={false} nodesFocusable={false} elementsSelectable={false}
      fitView fitViewOptions={overview ? overviewFitOptions : fitOptions} minZoom={0.25} maxZoom={1.6}
      zoomOnScroll={false} proOptions={{ hideAttribution: true }}>
      <Background variant={BackgroundVariant.Dots} color="var(--mf-border-strong)" gap={20} size={1} />
      <RelationshipCanvasControls overview={overview} />
    </ReactFlow>
  );
}
