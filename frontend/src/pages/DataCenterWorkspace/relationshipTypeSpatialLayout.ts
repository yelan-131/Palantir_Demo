import { relationshipPositions, type Point3 } from './relationshipLayout';
import type { RelationshipRelationGroup, RelationshipTypeGroup } from './relationshipTypeGroups';
import { layoutRelationshipTypes } from './relationshipTypeLayout';

function scopedTypeLevels(types: readonly RelationshipTypeGroup[], relations: readonly RelationshipRelationGroup[]): RelationshipTypeGroup[] {
  const roots = new Set(types.filter(type => type.level === 0).map(type => type.id));
  const firstHop = new Set<number>();
  for (const { source, target } of relations) {
    if (roots.has(source.id)) firstHop.add(target.id);
    if (roots.has(target.id)) firstHop.add(source.id);
  }
  return types.map(type => ({ ...type, level: roots.has(type.id) ? 0 : firstHop.has(type.id) ? 1 : 2 }));
}

export function typeGroupPositions(
  types: readonly RelationshipTypeGroup[], relations: readonly RelationshipRelationGroup[], overview: boolean,
): ReadonlyMap<string, Point3> {
  const orderedTypes = [...types].sort((left, right) => left.id - right.id);
  const positions = relationshipPositions(orderedTypes.map(type => String(type.id)));
  if (!orderedTypes.length) return positions;

  const confirmed = relations.filter(relation => relation.kind !== 'candidate')
    .sort((left, right) => left.id < right.id ? -1 : left.id > right.id ? 1 : 0);
  const confirmedIds = new Set(confirmed.flatMap(relation => [relation.source.id, relation.target.id]));
  // Overview records and the scoped root have level zero. Discovery peers only enter at deeper levels.
  const placedTypes = orderedTypes.filter(type => type.level === 0 || confirmedIds.has(type.id));
  const diagram = layoutRelationshipTypes(overview ? placedTypes : scopedTypeLevels(placedTypes, confirmed), confirmed, overview);
  if (!diagram.size) return positions;

  const points = [...diagram.values()];
  const left = Math.min(...points.map(point => point.x));
  const right = Math.max(...points.map(point => point.x));
  const top = Math.min(...points.map(point => point.y));
  const bottom = Math.max(...points.map(point => point.y));
  const unit = Math.max(110, (right - left) / 2.9, (bottom - top) / 2.6);
  const centerX = (left + right) / 2;
  const centerY = (top + bottom) / 2;

  for (const [id, seed] of positions) {
    const position = diagram.get(Number(id));
    if (!position) continue;
    const x = (position.x - centerX) / unit;
    const y = (position.y - centerY) / unit;
    positions.set(id, { x, y, z: seed.z * 0.43 + (overview ? y : x) * 0.22 });
  }
  return positions;
}
