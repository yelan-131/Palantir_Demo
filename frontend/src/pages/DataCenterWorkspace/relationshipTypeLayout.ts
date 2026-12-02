import cytoscape from 'cytoscape';
import dagre from 'cytoscape-dagre';
import type { RelationshipRelationGroup, RelationshipTypeGroup } from './relationshipTypeGroups';

const columnGap = 338;
const rowGap = 102;

export function layoutRelationshipTypes(
  types: readonly RelationshipTypeGroup[], relations: readonly RelationshipRelationGroup[], overview: boolean,
) {
  if (overview && relations.length) {
    if (!cytoscape('layout', 'dagre')) cytoscape.use(dagre);
    const width = 162;
    const height = 58;
    const diagram = cytoscape({
      headless: true,
      styleEnabled: true,
      elements: [
        ...types.map(group => ({ data: { id: String(group.id) } })),
        ...relations.map(group => ({
          data: { id: `relation:${group.id}`, source: String(group.source.id), target: String(group.target.id) },
        })),
      ],
      style: [{ selector: 'node', style: { width, height } }],
    });
    try {
      diagram.layout({ name: 'dagre', rankDir: 'TB', nodeSep: 26, rankSep: 68, edgeSep: 14, fit: false } as cytoscape.LayoutOptions).run();
      return new Map(diagram.nodes().map(node => {
        const { x, y } = node.position();
        return [Number(node.id()), { x: x - width / 2, y: y - height / 2 }];
      }));
    } finally {
      diagram.destroy();
    }
  }
  if (overview) {
    const columns = Math.min(3, Math.ceil(Math.sqrt(types.length)) || 1);
    return new Map(types.map((group, index) => {
      const column = index % columns;
      return [group.id, { x: column * columnGap, y: Math.floor(index / columns) * (rowGap + 18) + (column % 2) * 36 }];
    }));
  }
  const lanes = ([0, 1, 2] as const).map(level => types.filter(group => group.level === level));
  const rows = Math.max(1, ...lanes.map(lane => lane.length));
  return new Map(lanes.flatMap((lane, column) => lane.map((group, index) => [
    group.id, { x: column * columnGap, y: ((rows - lane.length) / 2 + index) * rowGap },
  ] as const)));
}
