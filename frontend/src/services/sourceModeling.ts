import api from './api';

export type ModelingRow = Record<string, unknown>;

export type ModelingFieldProfile = {
  name: string;
  label: string;
  type: string;
  primary_key?: boolean;
  nullable?: boolean;
  non_null?: number | null;
  distinct?: number | null;
  sample_values?: unknown[];
};

export type ModelingSourceProfile = {
  source_id: number;
  entity_name: string;
  entity_label: string;
  row_count?: number | null;
  sample_count: number;
  fields: ModelingFieldProfile[];
  sample_rows: ModelingRow[];
  relationships?: Array<{
    name?: string;
    source_entity?: string;
    source_field?: string;
    target_entity?: string;
    target_field?: string;
    relation_type?: string;
    description?: string;
  }>;
  allow_ai: boolean;
  restricted?: boolean;
};

export type ModelingField = {
  source_field: string;
  code: string;
  name: string;
  type: string;
  unit?: string;
  comparable?: boolean;
};

export type ModelingRelation = {
  name: string;
  source_field: string;
  target_object_code: string;
  target_field: string;
};

export type ModelingDraft = {
  mode: 'new' | 'reuse';
  object_code: string;
  object_name: string;
  description?: string;
  identity_field?: string;
  fields: ModelingField[];
  relations: ModelingRelation[];
};

export type ModelingSuggestion = {
  draft: ModelingDraft;
  evidence: string[];
  method: 'metadata' | 'ai';
};

export type ModelingValidation = {
  valid: boolean;
  errors: string[];
  warnings: string[];
  preview_rows: ModelingRow[];
  relation_checks?: Array<{ name: string; matched: number; total: number }>;
};

export type ModelingReceipt = { id: number; status: 'pending_review' | 'pending_publish' | 'published' };

type ModelingSource = { source_id: number; entity_name: string };
type ModelingSubmission = ModelingSource & { draft: ModelingDraft };
const path = '/semantic-assets/source-modeling';

export async function getModelingProfile(source: ModelingSource) {
  const response = await api.get<{ data: ModelingSourceProfile }>(`${path}/profile`, { params: source });
  return response.data.data;
}

export async function suggestModelingDraft(source: ModelingSource, useAi = false) {
  const response = await api.post<{ data: ModelingSuggestion }>(`${path}/suggest`, { ...source, use_ai: useAi },
    useAi ? { timeout: 120_000 } : undefined);
  return response.data.data;
}

export async function validateModelingDraft(submission: ModelingSubmission) {
  const response = await api.post<{ data: ModelingValidation }>(`${path}/validate`, submission);
  return response.data.data;
}

export async function submitModelingDraft(submission: ModelingSubmission) {
  const response = await api.post<{ data: ModelingReceipt }>(`${path}/submit`, submission);
  return response.data.data;
}
