import { isAxiosError } from 'axios';
import type { ControlSettings } from '../utils/formControls';
import type { BusinessInterface, Cardinality, LinkProof, NamedObjectSet } from './ontologyOperations';
import api, { type OntologyObjectInfo, type OntologyRelationInfo } from './api';

export interface ObjectRecordBinding {
  mode?: 'union' | 'supplement';
  form_id: number;
  key_field: string;
  property_fields: Record<string, string>;
}

export interface ObjectRecordLink {
  source_field: string;
  target_field: string;
}

export interface ObjectRecordSource extends ObjectRecordBinding {
  id: number;
}

export interface RuntimeObjectType extends OntologyObjectInfo {
  business_role?: string | null;
  business_interface?: BusinessInterface;
  object_sets?: NamedObjectSet[];
  record_bound?: boolean;
  record_binding?: ObjectRecordBinding | null;
  record_sources?: ObjectRecordSource[];
}

export interface RuntimeRelationType extends OntologyRelationInfo {
  cardinality?: Cardinality;
  record_link?: ObjectRecordLink | null;
}

export interface ObjectBindingForm {
  id: number;
  name: string;
  code: string;
}

export interface RelationshipRecordMetadata {
  tags: string[] | null;
  properties: { id: string; name: string; value: string }[];
  property_labels?: Record<string, string>;
  hidden_property_codes?: string[];
  note_markdown?: string;
}

export const relationshipRecordMetadataLimits = {
  tags: 30, tagLength: 60, properties: 60, nameLength: 120, valueLength: 4096, markdownLength: 100_000,
} as const;

export interface ObjectRecord {
  instance_id: string;
  key: string;
  values: Record<string, unknown>;
  masked_fields?: string[];
  updated_at?: string | null;
  record_metadata?: RelationshipRecordMetadata;
  binding_form?: ObjectBindingForm;
}

export interface ObjectRecordPage {
  items: ObjectRecord[];
  total: number;
  page: number;
  page_size: number;
  binding_form?: ObjectBindingForm;
  binding_forms?: ObjectBindingForm[];
}

export interface RelationshipFilter {
  field: string;
  operator: 'eq' | 'contains' | 'gte' | 'lte';
  value: string;
}

export interface ObjectPropertySource {
  source_id?: number;
  source_name?: string;
  source_entity?: string;
  source_field?: string;
}

export type ObjectMatchEvidence = ObjectRecordLink & { source_value: string; target_value: string };

export interface ObjectRelationRecords {
  id: number | string;
  code: string;
  name: string;
  direction: 'outgoing' | 'incoming';
  related_object_id: number;
  related_object_name: string;
  state: 'matched' | 'missing' | 'ambiguous' | 'unbound' | 'restricted';
  total: number;
  records: (ObjectRecord & {
    link_id?: number; origin?: 'manual' | 'reviewed' | 'property_match'; evidence?: ObjectMatchEvidence;
    valid_from?: string; valid_until?: string; evidence_note?: string; review_note?: string;
  })[];
  evidence?: ObjectMatchEvidence;
}

export interface ObjectRecordDetail extends ObjectRecord {
  binding_form?: ObjectBindingForm;
  sources?: Record<string, ObjectPropertySource | ObjectPropertySource[]>;
  relations: ObjectRelationRecords[];
}

export interface RelationshipObjectEditSnapshot {
  fields: {
    code: string;
    label: string;
    field_type: string;
    required: boolean;
    control_type?: string;
    type_settings?: ControlSettings;
    options?: unknown;
  }[];
  values: Record<string, unknown>;
  token: string;
  record_metadata?: RelationshipRecordMetadata;
  can_edit_note_markdown?: boolean;
}

export const objectTypeId = (entry: { id: string; db_id?: number }) => entry.db_id ?? Number(entry.id);

export const loadObjectTypes = (signal?: AbortSignal) =>
  api.get<{ data: RuntimeObjectType[] }>('/semantic-assets/ontology-objects', { signal });

export const loadRelationTypes = (signal?: AbortSignal) =>
  api.get<{ data: RuntimeRelationType[] }>('/semantic-assets/ontology-relations', { signal });

export const bindObjectRecords = (id: number, binding: ObjectRecordBinding) =>
  api.put<{ data: RuntimeObjectType }>(`/semantic-assets/ontology-objects/${id}/record-binding`, binding);

export const addObjectRecordSource = (id: number, binding: ObjectRecordBinding) =>
  api.post<{ data: RuntimeObjectType }>(`/semantic-assets/ontology-objects/${id}/record-sources`, binding);

export const updateObjectRecordSource = (id: number, sourceId: number, binding: ObjectRecordBinding) =>
  api.put<{ data: RuntimeObjectType }>(`/semantic-assets/ontology-objects/${id}/record-sources/${sourceId}`, binding);

export const deleteObjectRecordSource = (id: number, sourceId: number) =>
  api.delete<{ data: RuntimeObjectType }>(`/semantic-assets/ontology-objects/${id}/record-sources/${sourceId}`);

export const bindRelationRecords = (id: number, link: ObjectRecordLink) =>
  api.put<{ data: RuntimeRelationType }>(`/semantic-assets/ontology-relations/${id}/record-link`, link);

export const listObjectRecords = (id: number, params: { q?: string; page: number; page_size: number }, signal?: AbortSignal) =>
  api.get<{ data: ObjectRecordPage }>(`/semantic-assets/ontology-objects/${id}/records`, { params, signal });

export const searchObjectRecords = (id: number, body: { filters: RelationshipFilter[]; page: number; page_size: number }, signal?: AbortSignal) =>
  api.post<{ data: ObjectRecordPage }>(`/semantic-assets/ontology-objects/${id}/records/search`, body, { signal });

export const addObjectRecordLink = (body: {
  relation_id: number; source_key: string; target_key: string; source_instance_id?: string; target_instance_id?: string;
} & LinkProof) =>
  api.post<{ data: { id: number } }>('/semantic-assets/ontology-links', body);

export const deleteObjectRecordLink = (id: number) => api.delete(`/semantic-assets/ontology-links/${id}`);

export const readObjectRecord = (id: number, key: string, signal?: AbortSignal) =>
  api.get<{ data: ObjectRecordDetail }>(`/semantic-assets/ontology-objects/${id}/record`, { params: { key }, signal });

export const readObjectInstance = (id: number, instance_id: string, signal?: AbortSignal) =>
  api.get<{ data: ObjectRecordDetail }>(`/semantic-assets/ontology-objects/${id}/record`, { params: { instance_id }, signal });

export const MAX_RECORD_BATCH = 150;

export interface ObjectRecordBatchResult {
  object_id: number;
  key: string;
  status: number;
  data?: ObjectRecordDetail;
  detail?: unknown;
}

export const readObjectRecords = (items: readonly { object_id: number; key: string }[], signal?: AbortSignal) =>
  api.post<{ data: ObjectRecordBatchResult[] }>('/semantic-assets/ontology-records/batch', { items }, { signal });

export const readObjectRecordAttachment = (id: number, key: string, property: string, fileId: string, signal?: AbortSignal) =>
  api.get<Blob>(`/semantic-assets/ontology-objects/${id}/attachments/${encodeURIComponent(property)}/${encodeURIComponent(fileId)}`,
    { params: { key }, responseType: 'blob', signal });

export const readObjectRecordForEdit = (id: number, key: string, signal?: AbortSignal) =>
  api.get<{ data: RelationshipObjectEditSnapshot }>(`/semantic-assets/ontology-objects/${id}/record-edit`, { params: { key }, signal });

export const updateObjectRecord = (id: number, key: string, token: string, data: Record<string, unknown>, expectedValues: Record<string, unknown>,
  metadata?: { record_metadata: RelationshipRecordMetadata; expected_record_metadata: RelationshipRecordMetadata }) =>
  api.put<{ data: { key: string } }>(`/semantic-assets/ontology-objects/${id}/record-edit`,
    { token, data, expected_values: expectedValues, ...metadata }, { params: { key } });

export function objectRuntimeError(error: unknown, fallback: string) {
  if (!isAxiosError(error)) return fallback;
  if (error.response?.status === 403) return '没有查看或配置此对象的权限。';
  if (typeof error.response?.data?.detail === 'string') return error.response.data.detail;
  return fallback;
}
