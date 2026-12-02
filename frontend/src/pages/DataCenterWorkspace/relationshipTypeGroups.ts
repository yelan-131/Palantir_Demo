import type { RelationshipEdge, RelationshipNode } from './relationshipGraph';

export interface RelationshipTypeGroup {
  id: number;
  name: string;
  level: RelationshipNode['level'];
  records: RelationshipNode[];
}

export interface RelationshipRelationGroup {
  id: string;
  name: string;
  source: RelationshipTypeGroup;
  target: RelationshipTypeGroup;
  records: RelationshipEdge[];
  kind?: 'candidate';
  symmetric?: boolean;
}

export function groupRelationshipGraph(
  nodes: readonly RelationshipNode[], edges: readonly RelationshipEdge[],
): { types: RelationshipTypeGroup[]; relations: RelationshipRelationGroup[]; nodes: Map<string, RelationshipNode> } {
  const types = new Map<number, RelationshipTypeGroup>();
  const nodesById = new Map(nodes.map(node => [node.id, node]));
  for (const node of nodesById.values()) {
    const group = types.get(node.typeId);
    if (group) {
      group.records.push(node);
      if (node.level < group.level) group.level = node.level;
    } else {
      types.set(node.typeId, { id: node.typeId, name: node.typeName, level: node.level, records: [node] });
    }
  }
  const relations = new Map<string, RelationshipRelationGroup>();
  for (const edge of new Map(edges.map(record => [record.id, record])).values()) {
    const sourceNode = nodesById.get(edge.source);
    const targetNode = nodesById.get(edge.target);
    if (!sourceNode || !targetNode) continue;
    const sourceType = types.get(sourceNode.typeId);
    const targetType = types.get(targetNode.typeId);
    if (!sourceType || !targetType) continue;
    const [source, target] = edge.symmetric && sourceType.id > targetType.id
      ? [targetType, sourceType]
      : [sourceType, targetType];
    const id = JSON.stringify([String(edge.relationId), source.id, target.id, edge.kind ?? null, Boolean(edge.symmetric)]);
    const group = relations.get(id);
    if (group) group.records.push(edge);
    else relations.set(id, { id, name: edge.label, source, target, records: [edge], kind: edge.kind, symmetric: edge.symmetric });
  }
  return {
    types: [...types.values()].sort((left, right) => left.level - right.level),
    relations: [...relations.values()],
    nodes: nodesById,
  };
}
