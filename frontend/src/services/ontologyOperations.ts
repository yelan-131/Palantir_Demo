import api from './api';
import type { ObjectRecord, RelationshipFilter, RuntimeObjectType, RuntimeRelationType } from './objectRuntime';

export interface RelationStep {
  relation_id: number;
  direction: 'incoming' | 'outgoing';
}

export interface NamedObjectSet {
  name: string;
  steps: RelationStep[];
}

export interface BusinessInterface {
  role: string | null;
  fields: Record<string, string>;
  sets: NamedObjectSet[];
  action: { enabled: boolean; submit_role_id?: number | null; review_role_id?: number | null };
}

export interface InterfaceCatalog {
  interfaces: {
    name: string; role: string; action_type?: ActionKind;
    fields: { name: string; code: string; unit?: string; optional: boolean }[];
  }[];
  roles: { id: number; label: string }[];
}

export type Cardinality = 'many_to_many' | 'many_to_one' | 'one_to_many' | 'one_to_one';
export interface LinkProof {
  valid_from?: string;
  valid_until?: string;
  evidence?: string;
}
export interface LinkProposal extends LinkProof {
  relation_id: number;
  source_instance_id: string;
  target_instance_id: string;
  evidence: string;
}
export interface PendingLink extends LinkProposal {
  id: number;
  stale: boolean;
  source_key?: string;
  target_key?: string;
}

export interface ManualLink {
  id: number;
  source_key: string;
  target_key: string;
  origin: 'reviewed' | 'manual';
  valid_from?: string;
  valid_until?: string;
  active: boolean;
  evidence_note?: string;
  review_note?: string;
}

export type ObjectAddress = { object_id: number } & ({ instance_id: string } | { key: string });
export interface AnalysisRequest {
  kind: 'trace' | 'match' | 'set';
  roots: ObjectAddress[];
  as_of?: string;
  fit?: ObjectAddress;
  material?: ObjectAddress;
  steps?: RelationStep[];
  filters?: RelationshipFilter[];
}

export interface ObjectReference {
  instance_id: string;
  object_id: number;
  object_code: string;
  object_name: string;
  key: string;
  label: string;
  via?: RelationStep & {
    name: string; origin: 'manual' | 'reviewed' | 'rule';
    source_field?: string; target_field?: string; valid_from?: string; valid_until?: string;
  };
}

export interface SetMember extends ObjectReference {
  paths: ObjectReference[][];
}

export type ServiceState = 'active' | 'retired' | 'not_started' | 'unknown';
export interface ProductInstance extends SetMember {
  state: ServiceState;
  commissioned_on?: string;
  retired_on?: string;
  retirement?: ObjectReference;
}
export type ActionKind = 'quality_review' | 'material_substitution';
export interface ActionEvent {
  id: number;
  status: 'pending' | 'approved' | 'rejected' | 'cancelled' | 'completed';
  kind: ActionKind;
  participant: boolean;
  view?: 'initiated' | 'pending' | 'processed';
  can_complete: boolean;
  created_at: string;
  completed_at?: string;
  outcome?: string;
}

export interface ActionOffer {
  kind: ActionKind;
  target: ObjectReference;
  reason?: string;
  token?: string;
  history: ActionEvent[];
}

interface Result {
  roots: ObjectReference[];
  as_of: string;
  today: string;
  complete: boolean;
  warnings: string[];
  actions: ActionOffer[];
}
export interface TraceResult extends Result {
  kind: 'trace';
  total: number;
  counts: Record<ServiceState, number>;
  items: ProductInstance[];
  batches: SetMember[];
  orders: SetMember[];
  sales_orders: SetMember[];
  customers: { name: string; paths: ObjectReference[][] }[];
}

export interface MatchResult extends Result {
  kind: 'match';
  fits: ObjectReference[];
  fit?: ObjectReference;
  product_spec?: ObjectReference;
  process_version?: ObjectReference;
  material_grade?: ObjectReference;
  material?: ObjectReference;
  substitution?: boolean;
  trial_count?: number;
  trials?: ObjectReference[];
  selected_trial?: ObjectReference;
  status: 'candidate' | 'pending' | 'rejected';
  checks: {
    code: 'condition' | 'strength' | 'operation' | 'product-temperature' | 'material-temperature';
    label: string; status: 'pass' | 'pending' | 'fail'; explanation: string;
  }[];
}

export interface ObjectSetResult extends Result {
  kind: 'set';
  items: SetMember[];
  total: number;
}
export type AnalysisResult = TraceResult | MatchResult | ObjectSetResult;

export interface GraphMatch {
  fit: ObjectReference;
  participants: Record<'product_spec' | 'material_grade' | 'process_version', ObjectReference>;
  status: MatchResult['status'];
  checks: MatchResult['checks'];
  selected_trial_id: string | null;
  trials: ObjectRecord[];
}

const base = '/semantic-assets/ontology-';
export const loadInterfaces = (signal?: AbortSignal) =>
  api.get<{ data: InterfaceCatalog }>(base + 'interfaces', { signal });
export const setBusinessInterface = (id: number, body: BusinessInterface) =>
  api.put<{ data: RuntimeObjectType }>(base + 'objects/' + id + '/interface', body);
export const setRelationPolicy = (id: number, cardinality: Cardinality) =>
  api.put<{ data: RuntimeRelationType }>(base + 'relations/' + id + '/policy', { cardinality });
export const proposeLink = (body: LinkProposal) =>
  api.post<{ data: { id: number } }>(base + 'links/proposals', body);
export const manualLinks = (id: number, page: number, signal?: AbortSignal) =>
  api.get<{ data: { items: ManualLink[]; more: boolean } }>(base + 'relations/' + id + '/manual-links', { params: { page }, signal });
export const pendingLinks = (relation_id?: number, signal?: AbortSignal) =>
  api.get<{ data: PendingLink[] }>(base + 'links/proposals', { params: { relation_id }, signal });
export const decideLink = (id: number, decision: 'approve' | 'reject', note: string) =>
  api.post(base + 'links/proposals/' + id + '/review', { decision, note });
export const analyzeObjects = (body: AnalysisRequest, signal?: AbortSignal) =>
  api.post<{ data: AnalysisResult }>(base + 'analysis', body, { signal });
export const graphMatches = (fits: ObjectAddress[], signal?: AbortSignal) =>
  api.post<{ data: GraphMatch[] }>(base + 'analysis/match-evidence', { fits }, { signal });
export const submitObjectAction = (analysis: AnalysisRequest, target_instance_id: string, token: string, reason: string) =>
  api.post<{ data: Pick<ActionEvent, 'id' | 'status' | 'kind'> }>(base + 'actions', { analysis, target_instance_id, token, reason });
export const completeObjectAction = (id: number, outcome: string) =>
  api.post(base + 'actions/' + id + '/complete', { outcome });
