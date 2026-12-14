import axios from 'axios';
import { reportApiFailure, streamHttpError } from './errorDiagnostics';
import type { UserInfo } from '../stores/authStore';
import type { RecordRevision } from '@/utils/recordEdit';

const apiBaseURL = import.meta.env.VITE_API_BASE_URL || '/api/v1';

const api = axios.create({
  baseURL: apiBaseURL,
  timeout: 30000,
  withCredentials: true,
});

export interface ReleaseInfo {
  version: string;
  released_at?: string | null;
  title?: string;
  summary?: string;
  highlights?: string[];
  details?: string[];
  records?: ReleaseRecord[];
  history?: ReleaseRecord[];
  show_popup?: boolean;
}

export interface ReleaseRecord {
  version: string;
  released_at?: string | null;
  date?: string | null;
  title?: string;
  summary?: string;
  categories?: {
    added?: string[];
    improved?: string[];
    removed?: string[];
  };
  added?: string[];
  improved?: string[];
  removed?: string[];
}

export interface PublicTenantProfile {
  tenantId?: number;
  tenantName?: string;
  productName: string;
  assistantName: string;
}

const DEFAULT_PRODUCT_NAME = import.meta.env.VITE_PUBLIC_PRODUCT_NAME || 'ManuFoundry';

export const DEFAULT_PUBLIC_TENANT_PROFILE: PublicTenantProfile = {
  productName: DEFAULT_PRODUCT_NAME,
  assistantName: import.meta.env.VITE_PUBLIC_ASSISTANT_NAME || `${DEFAULT_PRODUCT_NAME} AI`,
};

const normalizePublicTenantProfile = (raw: unknown): PublicTenantProfile => {
  const data = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const payload = (data.data && typeof data.data === 'object' ? data.data : data) as Record<string, unknown>;
  const productName = String(payload.productName ?? payload.product_name ?? DEFAULT_PUBLIC_TENANT_PROFILE.productName);
  const assistantName = String(payload.assistantName ?? payload.assistant_name ?? `${productName} AI`);

  return {
    tenantId: typeof payload.tenantId === 'number'
      ? payload.tenantId
      : typeof payload.tenant_id === 'number'
        ? payload.tenant_id
        : undefined,
    tenantName: typeof payload.tenantName === 'string'
      ? payload.tenantName
      : typeof payload.tenant_name === 'string'
        ? payload.tenant_name
        : undefined,
    productName,
    assistantName,
  };
};

export const getPublicTenantProfile = async (): Promise<PublicTenantProfile> => {
  try {
    const res = await axios.get('/tenant/profile/public', {
      baseURL: apiBaseURL,
      timeout: 5000,
      withCredentials: true,
    });
    return normalizePublicTenantProfile(res.data);
  } catch {
    return DEFAULT_PUBLIC_TENANT_PROFILE;
  }
};

export interface KnowledgeOcrBlock {
  id?: string;
  block_id?: string;
  page?: number;
  page_number?: number;
  bbox?: number[] | Record<string, unknown> | null;
  text?: string;
  raw_text?: string;
  corrected_text?: string;
  confidence?: number;
  enhanced?: boolean;
  metadata?: Record<string, unknown> | null;
}

export interface KnowledgeOcrResult {
  document_id?: string;
  blocks?: KnowledgeOcrBlock[];
  average_confidence?: number;
  avg_confidence?: number;
  low_confidence_count?: number;
  enhanced?: boolean;
  status?: string;
}

export interface OntologyFieldInfo {
  id?: number;
  name: string;
  label: string;
  code?: string;
  type: string;
  source_field?: string | null;
  list?: boolean;
  form?: boolean;
  search?: boolean;
  status?: string;
  confidence?: number;
  unit?: string;
}

export interface OntologySimilarityFeature {
  code: string;
  dimension?: string;
  kind: 'number' | 'category';
  tolerance?: number;
  weight?: number;
  scale?: number;
  offset?: number;
}

export interface OntologyObjectInfo {
  id: string;
  db_id?: number;
  name: string;
  code: string;
  domain?: string;
  source: string;
  source_type?: string;
  source_ref?: string | null;
  description: string;
  status?: string;
  version?: number;
  confidence?: number;
  review_status?: string;
  fields: OntologyFieldInfo[];
  similarity_features?: OntologySimilarityFeature[];
}

export interface OntologyRelationInfo {
  id: string;
  db_id?: number;
  code?: string;
  source: string;
  target: string;
  label: string;
  name?: string;
  type: string;
  relation_type?: string;
  source_object_code?: string;
  target_object_code?: string;
  graph?: boolean;
  graph_enabled?: boolean;
  description?: string;
  status?: string;
  version?: number;
  confidence?: number;
  review_status?: string;
  source_type?: string;
  source_ref?: string | null;
  source_model_match?: { source_field: string; target_field: string };
}

export interface OntologyMappingInfo {
  id: number;
  source_system: string;
  source_type: string;
  source_entity: string;
  source_field: string;
  source_field_type?: string | null;
  target_object_code: string;
  target_field_code?: string | null;
  confidence: number;
  status: string;
  evidence?: string | null;
  identity_field?: boolean;
}

export interface OntologyCandidateInfo {
  id: number;
  candidate_key: string;
  candidate_type: 'object' | 'field' | 'relation' | 'mapping' | string;
  title: string;
  payload: Record<string, unknown>;
  source_type: string;
  source_ref?: string | null;
  confidence: number;
  status: string;
  merge_target_id?: number | null;
  review_note?: string | null;
  created_at?: string | null;
}

export interface DataSourceMetadataInfo {
  id: number;
  source_id: number;
  source_type: string;
  entity_name: string;
  entity_label?: string;
  row_count: number;
  fields: Array<Record<string, unknown>>;
  relationships: Array<Record<string, unknown>>;
  sample_rows: Array<Record<string, unknown>>;
  status: string;
  error?: string | null;
}

export interface MappedFormSyncRequest {
  entity_name: string;
  object_code: string;
  form_id: number;
  source_key?: string;
}

export interface MappedFormSyncResult extends Omit<MappedFormSyncRequest, 'source_key'> {
  source_id: number;
  read: number;
  created: number;
  updated: number;
  unchanged: number;
}

export interface DataQualityRuleInfo {
  key?: string;
  name?: string;
  description?: string;
  enabled?: boolean;
  status?: string;
  passRate?: number | null;
  owner?: string;
  updatedAt?: string;
  [key: string]: unknown;
}

export interface SemanticMappingNode {
  id: string;
  type: string;
  label: string;
  data: Record<string, unknown>;
  position: { x: number; y: number };
}

export interface SemanticMappingEdge {
  id: string;
  source: string;
  target: string;
  type: string;
  status: string;
  label?: string;
  data?: Record<string, unknown>;
}

export interface SemanticMappingWorkbenchResponse {
  object_code?: string | null;
  source_id?: number | null;
  nodes: SemanticMappingNode[];
  edges: SemanticMappingEdge[];
  objects: OntologyObjectInfo[];
  metadata: DataSourceMetadataInfo[];
  candidates: OntologyCandidateInfo[];
  mappings: OntologyMappingInfo[];
  layout?: Record<string, unknown>;
}

// ── Request interceptor: attach Authorization: Bearer <token> ─────
api.interceptors.request.use((cfg) => {
  const token = localStorage.getItem('mf_token');
  if (token && !cfg.headers.has('Authorization')) cfg.headers.set('Authorization', `Bearer ${token}`);
  return cfg;
});

// ── Response interceptor: report failures and auto-logout on 401 ──
api.interceptors.response.use(
  (resp) => resp,
  (err) => {
    const status = err?.response?.status;
    const errorCode = err?.response?.headers?.['x-error-code'];
    const requestAuthorization = err.config?.headers?.get?.('Authorization');
    const sessionChanged = typeof requestAuthorization === 'string' && requestAuthorization.startsWith('Bearer ')
      && requestAuthorization !== `Bearer ${localStorage.getItem('mf_token')}`;
    const handlesAuthFailure = [
      '/auth/login',
      '/auth/logout',
      '/auth/invite/accept',
      '/auth/invite/preview',
      '/auth/password-reset/request',
      '/auth/password-reset/confirm',
      '/auth/oidc/login-url',
    ].includes(err.config?.url)
      || (err.config?.url === '/auth/change-password' && errorCode === 'AUTH_CURRENT_PASSWORD_INCORRECT');
    if (!sessionChanged && status === 403 && errorCode === 'AUTH_PASSWORD_CHANGE_REQUIRED' && window.location.pathname !== '/change-password') {
      window.location.replace('/change-password');
    }
    if (!sessionChanged && status === 401 && !handlesAuthFailure) {
      localStorage.removeItem('mf_token');
      localStorage.removeItem('mf_user');
      if (!['/login', '/invite/accept', '/password-reset'].includes(window.location.pathname)) {
        window.location.href = '/login';
      }
    }
    if (axios.isAxiosError(err)) reportApiFailure(err);
    return Promise.reject(err);
  },
);

// Dashboard
export const getCurrentRelease = () => api.get<ReleaseInfo>('/release/current');
export const getOverview = () => api.get('/dashboard/overview');
export const getOEE = (lineId?: number) => api.get('/dashboard/oee', { params: { line_id: lineId } });
export const getProductionStats = (days?: number) => api.get('/dashboard/production', { params: { days } });
export const getAlerts = (limit?: number) => api.get('/dashboard/alerts', { params: { limit } });
export const getAppProgramData = (programId: string, limit?: number, query?: { filters?: string; widget_filters?: string }) =>
  api.get(`/dashboard/programs/${programId}`, { params: { limit, ...query } });

// Data Sources
export const listDataSources = (params?: Record<string, string>) => api.get('/data-sources', { params });
export const createDataSource = (data: Record<string, unknown>) => api.post('/data-sources', data);
export const getDataSource = (id: number) => api.get(`/data-sources/${id}`);
export const updateDataSource = (id: number, data: Record<string, unknown>) => api.put(`/data-sources/${id}`, data);
export const deleteDataSource = (id: number) => api.delete(`/data-sources/${id}`);
export const testConnection = (id: number) => api.post(`/data-sources/${id}/test`);
export const testDataSourceConfig = (data: Record<string, unknown>) => api.post('/data-sources/test-config', data);
export const triggerSync = (id: number) => api.post(`/data-sources/${id}/sync`);
export const syncMappedForm = (id: number, data: MappedFormSyncRequest) =>
  api.post<{ data: MappedFormSyncResult }>(`/data-sources/${id}/mapped-form-sync`, data);
export const getSyncStatus = (id: number) => api.get(`/data-sources/${id}/status`);
export const previewData = (id: number, limit?: number) => api.get(`/data-sources/${id}/preview`, { params: { limit } });
export const scanDataSourceMetadata = (id: number, data?: { limit_tables?: number; sample_limit?: number }) =>
  api.post(`/data-sources/${id}/metadata-scan`, data ?? {});
export const getDataSourceMetadata = (id: number) => api.get<{ data: DataSourceMetadataInfo[] }>(`/data-sources/${id}/metadata`);
export const getDataSourceSyncStatus = (id: number) => api.get(`/data-sources/${id}/sync-status`);
export const sampleDataSourceMetadata = (id: number, entityName?: string) =>
  api.post(`/data-sources/${id}/sample`, null, { params: { entity_name: entityName } });

// Graph
export const getGraphStats = () => api.get('/graph/stats');
export const listGraphAssetNodes = (params?: { search?: string; entity_type?: string }) =>
  api.get('/graph/assets/nodes', { params });
export const listGraphAssetRelationships = (params?: { search?: string; relation_type?: string }) =>
  api.get('/graph/assets/relationships', { params });
export const getGraphAssetQuality = () => api.get('/graph/assets/quality');
export const listGraphAssetEvidence = () => api.get('/graph/assets/evidence');

// Graph — new endpoints (Phase 2)
export const getGraphEntity = (label: string, entityId: number) =>
  api.get(`/graph/entity/${label}/${entityId}`);
export const getGraphRelationships = (label: string, entityId: number, params?: Record<string, unknown>) =>
  api.get(`/graph/entity/${label}/${entityId}/relationships`, { params });
export const getImpactAnalysis = (entityId: number, maxHops?: number) =>
  api.get(`/graph/impact-analysis/${entityId}`, { params: { max_hops: maxHops } });
export const getTraceChain = (entityId: number, maxHops?: number) =>
  api.get(`/graph/trace/${entityId}`, { params: { max_hops: maxHops } });
export const getCentrality = (limit?: number) =>
  api.get('/graph/analytics/centrality', { params: { limit } });
export const syncQualityDemoGraph = () => api.post('/graph/sync/quality-demo');
export const getBusinessImpactAnalysis = (params: {
  object_type: string;
  object_id: string;
  max_hops?: number;
  limit?: number;
}) => api.get('/graph/impact-analysis-by-object', { params, timeout: 6000 });

// Semantic low-code assets
export const listSemanticDataAssets = () => api.get('/semantic-assets/data-assets');
export const scanSemanticDataAssetMetadata = (assetId: number, data?: { limit_tables?: number; sample_limit?: number }) =>
  api.post('/semantic-assets/data-assets/' + assetId + '/metadata-scan', data ?? {});
export const createSemanticDataQualityRule = (data: Partial<DataQualityRuleInfo>) =>
  api.post('/semantic-assets/data-quality-rules', data);
export const updateSemanticDataQualityRule = (ruleId: number | string, data: Partial<DataQualityRuleInfo>) =>
  api.put(`/semantic-assets/data-quality-rules/${ruleId}`, data);
export const deleteSemanticDataQualityRule = (ruleId: number | string) =>
  api.delete(`/semantic-assets/data-quality-rules/${ruleId}`);
export const listSemanticOntologyObjects = () => api.get<{ data: OntologyObjectInfo[]; source?: string }>('/semantic-assets/ontology-objects');
export const listSemanticOntologyRelations = () => api.get<{ data: OntologyRelationInfo[]; source?: string }>('/semantic-assets/ontology-relations');
export const createSemanticOntologyObject = (data: Partial<OntologyObjectInfo> & { fields?: OntologyFieldInfo[] }) =>
  api.post('/semantic-assets/ontology-objects', data);
export const updateSemanticOntologyObject = (objectId: number, data: Partial<OntologyObjectInfo> & { fields?: OntologyFieldInfo[] }) =>
  api.put<{ data: OntologyObjectInfo }>(`/semantic-assets/ontology-objects/${objectId}`, data);
export const updateOntologySimilarityFeatures = (objectId: number, features: OntologySimilarityFeature[]) =>
  api.put<{ data: OntologyObjectInfo }>(`/semantic-assets/ontology-objects/${objectId}/similarity-features`, { features });
export const createSemanticOntologyRelation = (data: Partial<OntologyRelationInfo> & { source_object_code: string; target_object_code: string }) =>
  api.post('/semantic-assets/ontology-relations', data);
export const updateSemanticOntologyRelation = (relationId: number, data: { name: string; relation_type: string; source_object_code: string; target_object_code: string; description?: string }) =>
  api.put<{ data: OntologyRelationInfo }>(`/semantic-assets/ontology-relations/${relationId}`, data);
export const deleteSemanticOntologyRelation = (relationId: number) =>
  api.delete(`/semantic-assets/ontology-relations/${relationId}`);
export const listSemanticOntologyMappings = (params?: { source_type?: string; object_code?: string }) =>
  api.get<{ data: OntologyMappingInfo[] }>('/semantic-assets/ontology-mappings', { params });
export const generateSemanticOntologyCandidates = (data?: { source_id?: number; document_job_id?: string }) =>
  api.post<{ data: OntologyCandidateInfo[]; count: number }>('/semantic-assets/ontology-candidates/generate', data ?? {});
export const listSemanticOntologyCandidates = (params?: { status?: string; candidate_type?: string }) =>
  api.get<{ data: OntologyCandidateInfo[] }>('/semantic-assets/ontology-candidates', { params });
export const getSemanticMappingWorkbench = (params?: { object_code?: string; source_id?: number; status?: string }) =>
  api.get<{ data: SemanticMappingWorkbenchResponse }>('/semantic-assets/semantic-mapping/workbench', { params });
export const createSemanticMappingCandidate = (data: {
  source_node: SemanticMappingNode | Record<string, unknown>;
  target_node: SemanticMappingNode | Record<string, unknown>;
  confidence?: number;
  note?: string;
}) => api.post<{ data: OntologyCandidateInfo }>('/semantic-assets/semantic-mapping/candidates', data);
export const updateSemanticMappingCandidate = (id: number, data: { target_object_code?: string; target_field_code?: string; confidence?: number; note?: string }) =>
  api.put<{ data: OntologyCandidateInfo }>(`/semantic-assets/semantic-mapping/candidates/${id}`, data);
export const approveSemanticMappingCandidate = (id: number, data?: { note?: string }) =>
  api.post(`/semantic-assets/semantic-mapping/candidates/${id}/approve`, data ?? {});
export const rejectSemanticMappingCandidate = (id: number, data?: { note?: string }) =>
  api.post(`/semantic-assets/semantic-mapping/candidates/${id}/reject`, data ?? {});
export const saveSemanticMappingLayout = (data: { object_code?: string | null; source_id?: number | null; layout: Record<string, unknown> }) =>
  api.put('/semantic-assets/semantic-mapping/layout', data);
export const approveSemanticOntologyCandidate = (id: number, data?: { note?: string }) =>
  api.post(`/semantic-assets/ontology-candidates/${id}/approve`, data ?? {});
export const rejectSemanticOntologyCandidate = (id: number, data?: { note?: string }) =>
  api.post(`/semantic-assets/ontology-candidates/${id}/reject`, data ?? {});
export const publishSemanticOntology = (data?: { title?: string }) =>
  api.post<{ data: { version: number; promoted?: { objects: number; fields: number; relations: number; source_models?: number } } }>('/semantic-assets/ontology/publish', data ?? {});
export const listSemanticOntologyVersions = () => api.get('/semantic-assets/ontology/versions');
export const getSemanticOntologyImpact = (params?: { object_code?: string; field_code?: string }) =>
  api.get('/semantic-assets/ontology/impact', { params });
export const listSemanticPageContracts = () => api.get('/semantic-assets/page-contracts');
export const getSemanticPageContract = (route: string) =>
  api.get('/semantic-assets/page-contracts/by-route', { params: { route } });
export const getClosedLoopConfig = () => api.get('/semantic-assets/closed-loop-config');

// Reference data
export const getReferenceData = () => api.get('/admin/reference-data');
export const saveReferenceData = (data: { dictionaries: unknown[]; masterData: unknown[] }) =>
  api.put('/admin/reference-data', data);

// Knowledge base / local RAG MVP
export const listKnowledgeSpaces = () => api.get('/knowledge/spaces');
export const listKnowledgeSources = () => api.get('/knowledge/sources');
export const listKnowledgeDocuments = (sourceId?: string) =>
  api.get('/knowledge/documents', { params: { source_id: sourceId } });
export const listKnowledgeChunks = (documentId: string) =>
  api.get(`/knowledge/documents/${documentId}/chunks`);
export const getKnowledgeDocumentMarkdown = (documentId: string) =>
  api.get(`/knowledge/documents/${documentId}/markdown`);
export const listKnowledgeCards = (params?: { space_id?: string; status?: string }) =>
  api.get('/knowledge/cards', { params });
export const getRelatedKnowledgeCards = (params?: { object_type?: string; object_id?: string; limit?: number }) =>
  api.get('/knowledge/related-cards', { params });
export const getRelatedKnowledge = (params?: { object_type?: string; object_id?: string; limit?: number }) =>
  api.get('/knowledge/related', { params });
export const getKnowledgeOcrPipeline = () => api.get('/knowledge/ocr-pipeline');
export const getKnowledgeDocumentOcr = (documentId: string) =>
  api.get<KnowledgeOcrResult>(`/knowledge/documents/${documentId}/ocr`);
export const saveKnowledgeDocumentOcrCorrections = (
  documentId: string,
  blocks: KnowledgeOcrBlock[],
) => api.put(`/knowledge/documents/${documentId}/ocr/corrections`, { blocks });
export const enhanceKnowledgeDocumentOcr = (documentId: string) =>
  api.post(`/knowledge/documents/${documentId}/ocr/enhance`);
export const uploadKnowledgeAsset = (
  file: File,
  params?: { permission_scope?: string; owner_user_id?: string },
) => {
  const formData = new FormData();
  formData.append('file', file);
  return api.post('/knowledge/assets/upload', formData, {
    params,
    headers: { 'Content-Type': 'multipart/form-data' },
  });
};
export const createKnowledgeExtractionJob = (
  file: File,
  params?: {
    domain?: string;
    prompt_name?: string;
    model_name?: string;
    permission_scope?: string;
    owner_user_id?: string;
  },
) => {
  const formData = new FormData();
  formData.append('file', file);
  Object.entries(params ?? {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null) {
      formData.append(key, String(value));
    }
  });
  return api.post('/knowledge/extraction-jobs', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
};
export const createKnowledgeOntologyIntake = (
  documentId: string,
  data?: { domain_hint?: string; mode?: string },
) => api.post(`/knowledge/documents/${documentId}/ontology-intake`, data ?? {});
export const createKnowledgeDocumentExtractionJob = (
  documentId: string,
  data?: {
    domain?: string;
    prompt_name?: string;
    model_name?: string;
  },
) => api.post(`/knowledge/documents/${documentId}/extraction-jobs`, data ?? {});
export const getKnowledgeExtractionJob = (jobId: string) =>
  api.get(`/knowledge/extraction-jobs/${jobId}`);
export const approveKnowledgeExtractionJob = (jobId: string, approvedResult?: Record<string, unknown>) =>
  api.post(`/knowledge/extraction-jobs/${jobId}/approve`, { approved_result: approvedResult });
export const commitKnowledgeExtractionJobToGraph = (jobId: string) =>
  api.post(`/knowledge/extraction-jobs/${jobId}/commit-to-graph`);
export const exportKnowledgeExtractionJob = (jobId: string, format: string) =>
  api.get(`/knowledge/extraction-jobs/${jobId}/export`, { params: { format }, responseType: 'blob' });
export const searchKnowledge = (data: {
  query: string;
  limit?: number;
  object_type?: string;
  object_id?: string;
}) => api.post('/knowledge/search', data);
export const createKnowledgeAgentConversation = (data: {
  document_id?: string;
  document_title?: string;
  page?: string;
  metadata?: Record<string, unknown>;
}) => api.post('/knowledge/agent/conversations', data);
export const listKnowledgeAgentMessages = (conversationId: string) =>
  api.get(`/knowledge/agent/conversations/${conversationId}/messages`);
export const sendKnowledgeAgentMessage = (conversationId: string, data: {
  content: string;
  context?: Record<string, unknown>;
}) => api.post(`/knowledge/agent/conversations/${conversationId}/messages`, data);

// Pipeline
export const listPipelines = () => api.get('/pipelines');
export const createPipeline = (data: Record<string, unknown>) => api.post('/pipelines', data);
export const getPipeline = (id: number) => api.get(`/pipelines/${id}`);
export const runPipeline = (id: number) => api.post(`/pipelines/${id}/run`);
export const listPipelineRuns = (id: number) => api.get(`/pipelines/${id}/runs`);

// Analytics — Chart Binding (Phase 3)
export const getAggregate = (params: Record<string, unknown>) =>
  api.get('/analytics/aggregate', { params });
export const getTimeseries = (params: Record<string, unknown>) =>
  api.get('/analytics/timeseries', { params });
export const getDistribution = (params: Record<string, unknown>) =>
  api.get('/analytics/distribution', { params });

// Maintenance
export const getEquipmentHealth = () => api.get('/maintenance/equipment-health');
export const getSingleEquipmentHealth = (id: number) => api.get(`/maintenance/equipment/${id}/health`);
export const getFaultPredictions = (params?: Record<string, unknown>) =>
  api.get('/maintenance/predictions', { params });
export const getWorkOrders = (params?: Record<string, string>) =>
  api.get('/maintenance/work-orders', { params });

// Quality
export const getSPCData = (parameter: string, params?: Record<string, unknown>) =>
  api.get(`/quality/spc/${parameter}`, { params });
export const listDefects = (params?: Record<string, unknown>) => api.get('/quality/defects', { params });
export const getDefectPareto = (days?: number) => api.get('/quality/defects/pareto', { params: { days } });
export const getTraceability = (entityId: number, entityType?: string) =>
  api.get(`/quality/traceability/${entityId}`, { params: { entity_type: entityType } });
export const listInspections = (params?: Record<string, unknown>) => api.get('/quality/inspections', { params });
export const listQualityEvents = () => api.get('/quality/events');
export const getQualityEventImpact = (eventId: string | number) => api.get(`/quality/events/${eventId}/impact`);
export const getQualityEventAiSuggestion = (eventId: string | number) => api.post(`/quality/events/${eventId}/ai-suggestion`);
export const executeQualityEventAction = (eventId: string | number, data: Record<string, unknown>) =>
  api.post(`/quality/events/${eventId}/actions`, data);
export const createCapa = (data: Record<string, unknown>) => api.post('/quality/capa', data);

// Supply Chain
export const listSuppliers = (params?: Record<string, unknown>) => api.get('/supply-chain/suppliers', { params });
export const getInventoryOverview = () => api.get('/supply-chain/inventory');
export const listShipments = (params?: Record<string, string>) => api.get('/supply-chain/shipments', { params });
export const getRiskAssessment = () => api.get('/supply-chain/risk-assessment');
export const getSupplyChainAnalytics = () => api.get('/supply-chain/analytics');

// AI Assistant
export const sendChat = (message: string, sessionId?: string) =>
  api.post('/ai/chat', { message, session_id: sessionId });
export const smartAnalyze = (query: string) => api.post('/ai/analyze', { query });
export const sendAgentChat = (data: Record<string, unknown>) => api.post('/ai/agent', data);
export interface AgentStreamEvent {
  event: string;
  data: Record<string, unknown>;
}

const readAgentEventStream = async (
  response: Response,
  onEvent: (event: AgentStreamEvent) => void,
) => {
  if (!response.ok) throw streamHttpError(response);
  if (!response.body) throw new Error('AI 响应为空');

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  const flushBlock = (block: string) => {
    const lines = block.split(/\r?\n/);
    const event = lines.find((line) => line.startsWith('event:'))?.slice(6).trim() || 'message';
    const dataText = lines
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n');
    if (!dataText) return;
    onEvent({ event, data: JSON.parse(dataText) as Record<string, unknown> });
  };

  while (true) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = blocks.pop() || '';
    blocks.forEach(flushBlock);
    if (done) break;
  }
  if (buffer.trim()) flushBlock(buffer);
};

const requestAgentEventStream = async (
  path: string,
  data: Record<string, unknown> | FormData | undefined,
  onEvent: (event: AgentStreamEvent) => void,
  signal?: AbortSignal,
  method = data ? 'POST' : 'GET',
) => {
  const token = localStorage.getItem('mf_token');
  const multipart = typeof FormData !== 'undefined' && data instanceof FormData;
  const response = await fetch(`${apiBaseURL}${path}`, {
    method,
    signal,
    headers: {
      ...(data && !multipart ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    credentials: 'include',
    body: multipart ? data : data && JSON.stringify(data),
  });
  await readAgentEventStream(response, onEvent);
};

export const streamAgentChat = async (
  data: Record<string, unknown>,
  onEvent: (event: AgentStreamEvent) => void,
  signal?: AbortSignal,
  files: File[] = [],
) => {
  let body: Record<string, unknown> | FormData = data;
  if (files.length) {
    const form = new FormData();
    form.set('request', JSON.stringify(data));
    for (const file of files) form.append('files', file);
    body = form;
  }
  let receivedResult = false;
  try {
    await requestAgentEventStream('/ai/agent/stream', body, event => {
      onEvent(event);
      if (event.event === 'answer.completed' || event.event === 'run.failed') receivedResult = true;
    }, signal);
  } catch (error) {
    // The final answer is already available if the connection drops after delivery.
    if (!receivedResult) throw error;
  }
  if (!receivedResult) throw new Error('连接已中断，未收到本轮结果');
};

export const acknowledgePageAction = (actionId: string, data: Record<string, unknown>) =>
  api.post(`/ai/page-actions/${actionId}/result`, data);
export const reviseAgentConfiguration = (runId: string, data: Record<string, unknown>) =>
  api.post(`/ai/agent-runs/${runId}/configuration-review`, data);

export interface RecordReviewField {
  name: string;
  label: string;
  kind: 'text' | 'textarea' | 'number' | 'select' | 'relation' | 'readonly';
  value: unknown;
  display_value?: string | null;
  readonly: boolean;
  required?: boolean;
  multiple?: boolean;
  min?: number;
  max?: number;
  precision?: number;
  unit?: string;
  max_length?: number;
  options?: Array<{ value: string | number; label: string }>;
}

export interface RecordReviewResponse {
  form_id: number;
  form_name: string;
  form_code: string;
  record_id?: number | null;
  context_data?: Record<string, unknown>;
  fields: RecordReviewField[];
}

export interface RecordReviewEdit {
  action_index: number;
  data: Record<string, unknown>;
}

export interface RecordReviewRevision {
  run_id: string;
  items: Array<Record<string, unknown>>;
  requires_confirmation: boolean;
}

const recordReviewPath = (runId: string) => `/ai/agent-runs/${encodeURIComponent(runId)}/record-review`;
export const getAgentRecordReview = (runId: string, data: { confirmation_token: string; action_index: number }, signal?: AbortSignal) =>
  api.post<RecordReviewResponse>(recordReviewPath(runId), data, { signal });
export const reviseAgentRecordReview = (runId: string, data: { confirmation_token: string; edits: RecordReviewEdit[] }) =>
  api.post<RecordReviewRevision>(`${recordReviewPath(runId)}/revise`, data);

export const confirmAgentRun = (runId: string, data: Record<string, unknown>) =>
  api.post(`/ai/agent-runs/${runId}/confirm`, data);
export const streamConfirmAgentRun = async (
  runId: string,
  data: Record<string, unknown>,
  onEvent: (event: AgentStreamEvent) => void,
  signal?: AbortSignal,
) => {
  let finished = false;
  await requestAgentEventStream(`/ai/agent-runs/${runId}/confirm/stream`, data, event => {
    if (['run.completed', 'run.failed', 'run.cancelled'].includes(event.event)) finished = true;
    onEvent(event);
  }, signal);
  if (!finished) throw new Error('连接已中断，正在核实原操作结果');
};
const confirmationResource = (conversationId: string, runId: string) =>
  `/ai/agent/conversations/${encodeURIComponent(conversationId)}/confirmations/${encodeURIComponent(runId)}`;
export const resumeAgentConfirmation = (
  conversationId: string,
  runId: string,
  onEvent: (event: AgentStreamEvent) => void,
  signal: AbortSignal,
) => requestAgentEventStream(`${confirmationResource(conversationId, runId)}/stream`, undefined, onEvent, signal);
export const continueSavedAgentConfirmation = (
  conversationId: string,
  runId: string,
  onEvent: (event: AgentStreamEvent) => void,
  signal: AbortSignal,
) => requestAgentEventStream(`${confirmationResource(conversationId, runId)}/continue`, {}, onEvent, signal);
export const continueSavedDesignerDraft = (
  conversationId: string,
  draftId: string,
  onEvent: (event: AgentStreamEvent) => void,
  signal: AbortSignal,
) => requestAgentEventStream(
  `/ai/agent/conversations/${encodeURIComponent(conversationId)}/designer-drafts/${encodeURIComponent(draftId)}/continue`,
  undefined, onEvent, signal, 'POST',
);
export const stopAgentConfirmation = (conversationId: string, runId: string) =>
  api.post(`${confirmationResource(conversationId, runId)}/stop`);
export const cancelAgentRun = (runId: string) =>
  api.post(`/ai/agent-runs/${runId}/cancel`);
export const listAIDrafts = (params?: Record<string, unknown>) =>
  api.get('/ai/drafts', { params });
export const createAgentConversation = (data: Record<string, unknown>) =>
  api.post('/ai/agent/conversations', data);
export const listAgentConversations = (params?: Record<string, unknown>) =>
  api.get('/ai/agent/conversations', { params });
export const listAgentConversationMessages = (conversationId: string) =>
  api.get(`/ai/agent/conversations/${conversationId}/messages`);
export const updateAgentConversation = (conversationId: string, data: Record<string, unknown>) =>
  api.patch(`/ai/agent/conversations/${conversationId}`, data);
export const closeAgentConversation = (conversationId: string) =>
  api.delete(`/ai/agent/conversations/${conversationId}`);
export const listAIMemories = (params?: Record<string, unknown>) =>
  api.get('/ai/memories', { params });
export const deleteAIMemory = (memoryId: string) =>
  api.delete(`/ai/memories/${memoryId}`);
export const testAIProvider = (providerConfig: Record<string, unknown>) =>
  api.post('/ai/provider/test', { provider_config: providerConfig });
export const previewAISettings = (settings: Record<string, unknown>) => api.post('/ai/settings/effective', { settings });
export const getAISettings = () => api.get('/ai/settings');
export const updateAISettings = (settings: Record<string, unknown>) => api.put('/ai/settings', { settings });
export const testSavedAISettings = (settings?: Record<string, unknown>) => api.post('/ai/settings/test', settings ? { settings } : undefined);

export interface AIModelDiscoveryConnection {
  id: string;
  provider?: string;
  baseUrl: string;
  apiKey?: string;
  organization?: string;
  project?: string;
  timeoutSeconds?: number;
}

export interface DiscoveredAIModel {
  id: string;
  name: string;
  inputTypes: ('text' | 'image')[];
  contextWindow?: number;
  maxTokens?: number;
  reasoningEffort?: string;
}

export const discoverAIServiceModels = (service: AIModelDiscoveryConnection) =>
  api.post<{ data: { models: DiscoveredAIModel[] } }>('/ai/settings/models', { service });
export const getAIAgentRegistry = () => api.get('/ai/agent-registry');
export type RegistrySkillDocument = {
  instructions: string | null;
  source_markdown: string | null;
  package_name: string | null;
  version: string | null;
};
export const getAIRegistrySkillInstructions = (name: string, signal: AbortSignal) =>
  api.get<{ data: RegistrySkillDocument }>(`/ai/agent-registry/skill-instructions/${encodeURIComponent(name)}`, { signal });
export const seedAIAgentRegistry = () => api.post('/ai/agent-registry/seed');
export const updateAIAgentRegistry = (payload: Record<string, unknown>) => api.put('/ai/agent-registry', payload);
export type SkillMarkdown = {
  name: string;
  description: string;
  instructions: string;
  source_markdown: string;
  model_invocable?: boolean;
  user_invocable?: boolean;
};
export const parseAIRegistrySkill = (markdown: string) =>
  api.post<{ data: SkillMarkdown }>('/ai/agent-registry/parse-skill', { markdown });

// Reports
export const listReports = (params?: Record<string, unknown>) => api.get('/reports/', { params });
export const createReport = (data: Record<string, unknown>) => api.post('/reports/', data);
export const getReport = (id: number) => api.get(`/reports/${id}`);
export const updateReport = (id: number, data: Record<string, unknown>) => api.put(`/reports/${id}`, data);
export const deleteReport = (id: number) => api.delete(`/reports/${id}`);
export const createSnapshot = (id: number) => api.post(`/reports/${id}/snapshot`);
export const listSnapshots = (id: number) => api.get(`/reports/${id}/snapshots`);

// Model-Driven (Phase 2)
export const listModels = () => api.get('/model-driven/models');
export const createModel = (data: Record<string, unknown>) => api.post('/model-driven/models', data);
export const updateModel = (id: number, data: Record<string, unknown>) => api.put(`/model-driven/models/${id}`, data);
export const deleteModel = (id: number) => api.delete(`/model-driven/models/${id}`);
export const addField = (modelId: number, data: Record<string, unknown>) => api.post(`/model-driven/models/${modelId}/fields`, data);
export const importFromOntology = () => api.post('/model-driven/models/import-from-ontology');

export const listPages = () => api.get('/model-driven/pages');
export const createPage = (data: Record<string, unknown>) => api.post('/model-driven/pages', data);
export const generatePage = (data: Record<string, unknown>) => api.post('/model-driven/pages/generate', data);
export const deletePage = (id: number) => api.delete(`/model-driven/pages/${id}`);
export const getPageByName = (name: string) => api.get(`/model-driven/pages`).then(res => {
  const pages = res.data?.data || [];
  const page = pages.find((p: any) => p.name === name || p.route_path === `/dynamic/${name}`);
  return { data: page || null };
});

export const getModelData = (modelName: string, params?: Record<string, unknown>) =>
  api.get(`/model-driven/data/${modelName}`, { params });
export const createModelData = (modelName: string, data: Record<string, unknown>) =>
  api.post(`/model-driven/data/${modelName}`, data);
export const updateModelData = (modelName: string, id: number, data: Record<string, unknown>) =>
  api.put(`/model-driven/data/${modelName}/${id}`, data);
export const deleteModelData = (modelName: string, id: number) =>
  api.delete(`/model-driven/data/${modelName}/${id}`);

export const getFieldOptions = (
  modelName: string,
  params?: { label_field?: string; cascade_from?: string; cascade_value?: string | number },
) => api.get(`/model-driven/data/${modelName}/options`, { params });

export const evaluateFormRules = (formId: number, data: Record<string, unknown>, recordId?: number) =>
  api.post(`/forms/${formId}/rules/evaluate`, { data, record_id: recordId });
export interface OptionSearchRequest { query?: string; page?: number; page_size?: number; selected?: string | number }
export const getFormReferenceOptions = (formId: number, field: string, data: Record<string, unknown>, search?: OptionSearchRequest) =>
  api.post(`/forms/${formId}/fields/${field}/options`, { data, ...search });

export const getChildren = (modelName: string, recordId: number, childTable: string) =>
  api.get(`/model-driven/data/${modelName}/${recordId}/children/${childTable}`);

export const listMenus = () => api.get('/model-driven/menus');
export const createMenu = (data: Record<string, unknown>) => api.post('/model-driven/menus', data);
export const updateMenu = (id: number, data: Record<string, unknown>) => api.put(`/model-driven/menus/${id}`, data);
export const deleteMenu = (id: number) => api.delete(`/model-driven/menus/${id}`);

// Auth (Phase 3) — token now travels via Authorization header (interceptor above)
// Applications
export const listApplications = () => api.get('/applications');
export const getApplication = (id: number) => api.get(`/applications/${id}`);
export const listApplicationMenus = (id: number) => api.get(`/applications/${id}/menus`);
export const adminListApplications = () => api.get('/admin/applications');
export const adminReorderApplications = (expected: number[], order: number[]) =>
  api.put('/admin/applications/order', { expected, order });
export const adminCreateApplication = (data: Record<string, unknown>) => api.post('/admin/applications', data);
export const adminUpdateApplication = (id: number, data: Record<string, unknown>) => api.put(`/admin/applications/${id}`, data);
export const adminDeleteApplication = (id: number) => api.delete(`/admin/applications/${id}`);
export const adminUpdateApplicationBindings = (id: number, data: Record<string, unknown>) =>
  api.put(`/admin/applications/${id}/bindings`, data);

export const authLogin = (username: string, password: string) =>
  api.post('/auth/login', { username, password });
export const authLoginWithMfa = (username: string, password: string, mfaCode?: string, tenantSlug?: string) =>
  api.post('/auth/login', { username, password, mfa_code: mfaCode, tenant_slug: tenantSlug });
export const authLogout = () => api.post('/auth/logout', undefined, { timeout: 5000 });
export const authMe = () => api.get<UserInfo>('/auth/me');
export const authUpdateAvatar = (token: string, avatarUrl: string | null, signal?: AbortSignal) =>
  api.put<{ avatar_url: string | null }>('/auth/me/avatar', { avatar_url: avatarUrl }, {
    headers: { Authorization: `Bearer ${token}` },
    signal,
  });
export const changeAuthPassword = (oldPassword: string, newPassword: string) =>
  api.post<{ ok: boolean }>('/auth/change-password', { old_password: oldPassword, new_password: newPassword });
export interface TenantInvitePreview {
  tenantName: string;
  tenantSlug: string;
  email: string;
  expiresAt: string;
}
export const previewTenantInvite = (token: string, signal?: AbortSignal) =>
  api.post<{ data: TenantInvitePreview }>('/auth/invite/preview', { token }, { signal });
export const acceptTenantInvite = (token: string, password: string) =>
  api.post<{ token: string; user: UserInfo }>('/auth/invite/accept', { token, password });
export const requestAuthPasswordReset = (email: string, tenantSlug?: string) =>
  api.post('/auth/password-reset/request', { email, tenant_slug: tenantSlug });
export const confirmAuthPasswordReset = (token: string, password: string) =>
  api.post<{ ok: boolean; data?: { tenantSlug?: string } }>('/auth/password-reset/confirm', { token, new_password: password });
export const getOidcConfig = () => api.get('/auth/oidc/config');
export const getOidcLoginUrl = (redirectUri?: string, options?: { tenantId?: number; tenantSlug?: string; loginHint?: string }) =>
  api.post('/auth/oidc/login-url', {
    redirect_uri: redirectUri,
    tenant_id: options?.tenantId,
    tenant_slug: options?.tenantSlug,
    login_hint: options?.loginHint,
  });
export const completeOidcLogin = (data: Record<string, unknown>) => api.post('/auth/oidc/callback', data);

// Admin (Phase 3)
export const adminListUsers = () => api.get('/admin/users');
export const adminCreateUser = (data: Record<string, unknown>) => api.post('/admin/users', data);
export const adminUpdateUser = (id: number, data: Record<string, unknown>) => api.put(`/admin/users/${id}`, data);
export const adminDeleteUser = (id: number) => api.delete(`/admin/users/${id}`);
export const adminUpdateUserSecurity = (id: number, data: Record<string, unknown>) => api.put(`/admin/users/${id}/security`, data);
export const adminListUserSessions = (id: number) => api.get(`/admin/users/${id}/sessions`);
export const adminRevokeSession = (sessionId: string) => api.post(`/admin/sessions/${sessionId}/revoke`);
export const adminListOrgUnits = () => api.get('/admin/org-units');
export const adminCreateOrgUnit = (data: Record<string, unknown>) => api.post('/admin/org-units', data);
export const adminUpdateOrgUnit = (id: number, data: Record<string, unknown>) => api.put(`/admin/org-units/${id}`, data);
export type OrgMovePlacement = 'before' | 'inside' | 'after';
export const adminMoveOrgUnit = (id: number, targetId: number, placement: OrgMovePlacement) =>
  api.post(`/admin/org-units/${id}/move`, { target_id: targetId, placement });
export const adminDeleteOrgUnit = (id: number) => api.delete(`/admin/org-units/${id}`);
export const adminListRoles = () => api.get('/admin/roles');
export const adminCreateRole = (data: Record<string, unknown>) => api.post('/admin/roles', data);
export const adminUpdateRole = (id: number, data: { label: string; description: string | null }) => api.put(`/admin/roles/${id}`, data);
export const adminDeleteRole = (id: number) => api.delete(`/admin/roles/${id}`);
export const adminSetPermissions = (data: Record<string, unknown>) => api.put('/admin/roles/0/permissions', data);
export const adminListRoleTemplates = () => api.get('/admin/role-templates');
export const adminGetIamSettings = () => api.get('/admin/iam/settings');
export const adminUpdateIamSettings = (data: Record<string, unknown>) => api.put('/admin/iam/settings', data);
export const adminSimulatePermission = (data: Record<string, unknown>) => api.post('/admin/permissions/simulate', data);

// Platform tenant administration
export type TenantStatus = 'active' | 'suspended' | 'archived';

export interface PlatformTenantDomain {
  id: number;
  domain: string;
  status: string;
  isPrimary?: boolean;
}

export interface PlatformTenantUsage {
  users: number;
  applications: number;
  dynamicRecords: number;
  forms?: number;
  reports?: number;
  auditLogs?: number;
}

export interface PlatformTenantInvite {
  id: number;
  email: string;
  role: string;
  inviteUrl?: string;
  emailDelivered?: boolean;
}

export interface PlatformTenantInviteItem {
  id: number;
  tenantId: number;
  email: string;
  role: string;
  status: 'pending' | 'accepted' | 'revoked' | 'replaced' | 'expired';
  expiresAt?: string | null;
  acceptedAt?: string | null;
  revokedAt?: string | null;
  createdAt?: string | null;
  invitedBy?: number | null;
  userId?: number | null;
  replacedByInviteId?: number | null;
  emailDelivered?: boolean | null;
}

export interface PlatformTenantUserSummary {
  id: number;
  username: string;
  displayName?: string | null;
  email?: string | null;
  isActive: boolean;
  isAdmin: boolean;
  lastLoginAt?: string | null;
  lockedUntil?: string | null;
  roles?: Array<{ id: number; name: string; label: string }>;
}

export interface PlatformTenantAuditSummary {
  id: number;
  tenantId?: number | null;
  userId?: number | null;
  action: string;
  resourceType: string;
  resourceId?: number | null;
  timestamp?: string | null;
  oldValues?: string | null;
  newValues?: string | null;
}

export interface PlatformTenantItem {
  id: number;
  name: string;
  slug: string;
  status: TenantStatus;
  onboardingStatus: 'uninvited' | 'pending' | 'ready';
  config?: Record<string, unknown>;
  limits?: Record<string, unknown>;
  effectiveLimits?: Record<'users' | 'applications' | 'dynamicRecords', number | null>;
  domains?: PlatformTenantDomain[];
  usage?: PlatformTenantUsage;
  suspendedReason?: string | null;
  adminInvite?: PlatformTenantInvite;
  adminUsersCount?: number;
  activeUsersCount?: number;
  pendingInvitesCount?: number;
  lastLoginAt?: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
  openedBy?: number | null;
}

export interface PlatformTenantDetail extends PlatformTenantItem {
  latestAdminInvite?: PlatformTenantInviteItem | null;
  adminUsers?: PlatformTenantUserSummary[];
  users?: PlatformTenantUserSummary[];
  recentInvites?: PlatformTenantInviteItem[];
  recentAuditLogs?: PlatformTenantAuditSummary[];
}

export interface PlatformTenantCreatePayload {
  name: string;
  slug: string;
  domains?: string[];
  admin_email: string;
  config?: Record<string, unknown>;
  limits?: Record<string, unknown>;
}

export interface PlatformTenantUpdatePayload {
  name?: string;
  status?: TenantStatus;
  domains?: string[];
  config?: Record<string, unknown>;
  limits?: Record<string, unknown>;
  suspended_reason?: string;
}

export interface PlatformTenantInvitePayload {
  email: string;
  role?: 'admin' | 'member';
}

export const platformListTenants = () => api.get<{ data: PlatformTenantItem[] }>('/platform/tenants');
export const platformGetTenant = (id: number) => api.get<{ data: PlatformTenantDetail }>(`/platform/tenants/${id}`);
export const platformCreateTenant = (data: PlatformTenantCreatePayload) =>
  api.post<{ data: PlatformTenantItem }>('/platform/tenants', data);
export const platformUpdateTenant = (id: number, data: PlatformTenantUpdatePayload) =>
  api.put<{ data: PlatformTenantItem }>(`/platform/tenants/${id}`, data);
export const platformCreateTenantInvite = (id: number, data: PlatformTenantInvitePayload) =>
  api.post<{ data: PlatformTenantInvite }>(`/platform/tenants/${id}/invites`, data);
export const platformListTenantInvites = (id: number) =>
  api.get<{ data: PlatformTenantInviteItem[] }>(`/platform/tenants/${id}/invites`);
export const platformRevokeTenantInvite = (tenantId: number, inviteId: number) =>
  api.post<{ data: PlatformTenantInviteItem }>(`/platform/tenants/${tenantId}/invites/${inviteId}/revoke`);
export const platformResendTenantInvite = (tenantId: number, inviteId: number) =>
  api.post<{ data: PlatformTenantInvite }>(`/platform/tenants/${tenantId}/invites/${inviteId}/resend`);
export const platformCreateTenantPasswordReset = (tenantId: number, userId: number) =>
  api.post<{ data: { resetUrl: string; emailDelivered?: boolean } }>(`/platform/tenants/${tenantId}/users/${userId}/password-reset`);

// Audit Logs
export const listAuditLogs = (params?: Record<string, unknown>) => api.get('/admin/audit-logs', { params });
export const listAuditDetails = (eventId: number, page: number, pageSize: number) =>
  api.get(`/admin/audit-logs/${eventId}/details`, { params: { page, page_size: pageSize } });

// Workflow (Phase 3)
export const wfListDefinitions = () => api.get('/workflow/definitions');
export const wfGetDefinition = (id: number) => api.get(`/workflow/definitions/${id}`);
export const wfCreateDefinition = (data: Record<string, unknown>) => api.post('/workflow/definitions', data);
export const wfUpdateDefinition = (id: number, data: Record<string, unknown>) => api.put(`/workflow/definitions/${id}`, data);
export const wfDeleteDefinition = (id: number) => api.delete(`/workflow/definitions/${id}`);
export const wfStartInstance = (defId: number, data: Record<string, unknown>) =>
  api.post(`/workflow/definitions/${defId}/start`, data);
export const wfListInstances = (params?: Record<string, unknown>) =>
  api.get('/workflow/instances', { params });
export const wfApproveOrReject = (instId: number, data: Record<string, unknown>) =>
  api.post(`/workflow/instances/${instId}/act`, data).then(response => {
    window.dispatchEvent(new CustomEvent('approval-notifications-changed'));
    return response;
  });
export const wfCancelInstance = (instId: number) =>
  api.post(`/workflow/instances/${instId}/cancel`);
export const wfGetStats = () => api.get('/workflow/stats');
export const wfListBusinessItems = (params?: Record<string, unknown>) =>
  api.get('/workflow/business-items', { params });
export const wfListNotifications = (userId: number) =>
  api.get('/workflow/notifications', { params: { user_id: userId } });
export const wfMarkNotificationRead = (id: number) =>
  api.post(`/workflow/notifications/${id}/read`);
export const wfMarkAllRead = (userId: number) =>
  api.post('/workflow/notifications/read-all', null, { params: { user_id: userId } });

// Notifications (Phase 3)
export const listNotifications = (params?: Record<string, unknown>) =>
  api.get('/notifications', { params });
export const createNotification = (data: Record<string, unknown>) =>
  api.post('/notifications', data);
export const markNotificationRead = (id: number) =>
  api.post(`/notifications/${id}/read`);
export const markAllNotificationsRead = (userId: number) =>
  api.post('/notifications/read-all', { user_id: userId });
export const getUnreadCount = (userId: number) =>
  api.get('/notifications/unread-count', { params: { user_id: userId } });
export const deleteNotification = (id: number) =>
  api.delete(`/notifications/${id}`);

// Rules Engine (Phase 3)
export const listRules = (params?: Record<string, unknown>) => api.get('/rules/', { params });
export const createRule = (data: Record<string, unknown>) => api.post('/rules/', data);
export const updateRule = (id: number, data: Record<string, unknown>) => api.put(`/rules/${id}`, data);
export const deleteRule = (id: number) => api.delete(`/rules/${id}`);
export const validateRule = (id: number) => api.post(`/rules/${id}/validate`);

// Template Marketplace (Phase 4)
export const listTemplates = () => api.get('/templates');
export const listApplicationTemplates = () => api.get('/templates/applications');
export const saveApplicationTemplate = (appId: number) => api.post(`/templates/applications/${appId}`);
export const instantiateApplicationTemplate = (templateId: number) =>
  api.post<{ data: { id: number; name: string } }>(`/templates/applications/${templateId}/instantiate`);
export const getTemplate = (id: number) => api.get(`/templates/${id}`);
export const instantiateTemplate = (id: number, data?: Record<string, unknown>) =>
  api.post(`/templates/${id}/instantiate`, data || {});

// Configuration Import/Export (Phase 4)
export const exportConfig = () => api.get('/config/export');
export const exportModelConfig = (modelName: string) => api.get(`/config/export/${modelName}`);
export const importConfig = (config: Record<string, unknown>, mode?: string) =>
  api.post('/config/import', { config, mode: mode || 'merge' });

// Scheduler (Phase 4)
export const listScheduledJobs = () => api.get('/scheduler/jobs');
export const createScheduledJob = (data: Record<string, unknown>) => api.post('/scheduler/jobs', data);
export const updateScheduledJob = (id: number, data: Record<string, unknown>) => api.put(`/scheduler/jobs/${id}`, data);
export const deleteScheduledJob = (id: number) => api.delete(`/scheduler/jobs/${id}`);
export const triggerJob = (id: number) => api.post(`/scheduler/jobs/${id}/trigger`);

// Full-Text Search (Phase 4)
export const crossEntitySearch = (q: string, models?: string) =>
  api.get('/search', { params: { q, models } });

// AI Builder (Phase 4)
export const suggestModel = (description: string) => api.post('/ai-builder/suggest-model', { description });
export const suggestPage = (modelName: string) => api.post('/ai-builder/suggest-page', { model_name: modelName });

// Platform Forms
export type PlatformFormStatus = 'draft' | 'active' | 'published' | 'archived';
export type PlatformFieldType =
  | 'string'
  | 'text'
  | 'number'
  | 'integer'
  | 'decimal'
  | 'boolean'
  | 'date'
  | 'datetime'
  | 'enum'
  | 'code'
  | 'json'
  | 'relation';

export interface PlatformFormField {
  id: number;
  form_id: number;
  field_name: string;
  label: string;
  field_type: PlatformFieldType | string;
  business_type?: string | null;
  control_type?: string | null;
  data_source?: string | null;
  encoding_rule?: Record<string, unknown> | null;
  required: boolean;
  visible_in_list: boolean;
  visible_in_form: boolean;
  searchable: boolean;
  sortable: boolean;
  archived: boolean;
  default_value?: string | null;
  enum_values?: Record<string, unknown> | null;
  validation?: Record<string, unknown> | null;
  ui_config?: Record<string, unknown> | null;
  sort_order: number;
}

export interface PlatformForm {
  edit_token?: string;
  id: number;
  name: string;
  code: string;
  description?: string | null;
  model_id?: number | null;
  table_name?: string | null;
  status: PlatformFormStatus | string;
  config?: Record<string, unknown> | null;
  owner_id?: number | null;
  schema_mode?: 'draft' | 'published';
  published_version?: number | null;
  published_at?: string | null;
  fields?: PlatformFormField[];
  applications?: Array<Record<string, unknown>>;
  permission_design?: Record<string, unknown>;
  runtime_submission_available?: boolean;
  runtime_approval_available?: boolean;
  runtime_permissions?: Record<string, boolean>;
  runtime_field_permissions?: Record<string, { visible: boolean; editable: boolean; exportable: boolean; required?: boolean }>;
}

export interface PlatformFormPublishImpactItem {
  level: 'blocking' | 'warning' | 'info';
  type: string;
  field_name?: string;
  label?: string;
  detail: string;
  affected_count?: number;
}

export interface PlatformFormPublishReport {
  form_id?: number;
  next_version: number;
  latest_version?: number | null;
  record_count: number;
  blocking_count: number;
  warning_count: number;
  items: PlatformFormPublishImpactItem[];
}

export interface PlatformFormVersion {
  id: number;
  form_id: number;
  version: number;
  status: string;
  snapshot?: Record<string, unknown>;
  field_count?: number;
  layout_count?: number;
  impact_report?: PlatformFormPublishReport | Record<string, unknown>;
  published_by?: number | null;
  published_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface PlatformMenuNode {
  edit_token?: string;
  id: number;
  application_id: number;
  parent_id?: number | null;
  node_type: 'group' | 'form' | string;
  title: string;
  icon?: string | null;
  form_id?: number | null;
  page_code?: string | null;
  route_path?: string | null;
  visible: boolean;
  default_entry: boolean;
  sort_order: number;
  config?: Record<string, unknown> | null;
}

export interface PlatformDynamicRecord {
  id: number;
  form_id: number;
  schema_version?: number;
  data: Record<string, unknown>;
  status: string;
  created_by?: number | null;
  updated_by?: number | null;
  created_at?: string;
  updated_at?: string;
}

export interface PlatformApplicationFormBinding {
  id: number;
  application_id: number;
  form_id: number;
  alias?: string | null;
  enabled: boolean;
  default_view: string;
  data_scope?: string | null;
  allow_create: boolean;
  allow_edit: boolean;
  allow_delete: boolean;
  allow_export: boolean;
  sort_order: number;
  form?: PlatformForm | null;
}

export const listPlatformForms = (params?: { application_id?: number }) =>
  api.get('/forms', { params });
export const createPlatformForm = (data: Record<string, unknown>) =>
  api.post('/forms', data);
export const getPlatformForm = (id: number | string, params?: { schema?: 'draft' | 'published'; scope?: 'list' | 'filters' | 'create' | 'edit' | 'designer' }) =>
  api.get(`/forms/${id}`, { params });
export const getPlatformFormByCode = (code: string, params?: { schema?: 'draft' | 'published'; scope?: 'list' | 'filters' | 'create' | 'edit' | 'designer' }) =>
  api.get(`/forms/code/${code}`, { params });
export const updatePlatformForm = (id: number | string, data: Record<string, unknown>) =>
  api.put(`/forms/${id}`, data);
export const deletePlatformForm = (id: number | string) =>
  api.delete(`/forms/${id}`);
export const copyPlatformForm = (id: number | string, data: { name: string; code: string }) =>
  api.post(`/forms/${id}/copy`, data);
export const publishPlatformForm = (
  id: number | string,
  workflowDraftId?: number,
  {sourceFormOnly = false}: {sourceFormOnly?: boolean} = {},
) => api.post<{ data: PlatformFormVersion }>(`/forms/${id}/publish`, workflowDraftId || sourceFormOnly ? {
  ...(workflowDraftId ? {workflow_draft_id: workflowDraftId} : {}),
  ...(sourceFormOnly ? {source_form_only: true} : {}),
} : undefined);
export const listPlatformFormVersions = (id: number | string) =>
  api.get(`/forms/${id}/versions`);
export const getPlatformFormVersion = (id: number | string, version: number | string) =>
  api.get(`/forms/${id}/versions/${version}`);

export const listApplicationFormBindings = (applicationId: number | string) =>
  api.get(`/forms/applications/${applicationId}/forms`);
export const upsertApplicationFormBinding = (applicationId: number | string, data: Record<string, unknown>) =>
  api.put(`/forms/applications/${applicationId}/forms`, data);
export const deleteApplicationFormBinding = (applicationId: number | string, formId: number | string) =>
  api.delete(`/forms/applications/${applicationId}/forms/${formId}`);

export const createPlatformFormField = (formId: number | string, data: Record<string, unknown>) =>
  api.post(`/forms/${formId}/fields`, data);
export const updatePlatformFormField = (
  formId: number | string,
  fieldId: number | string,
  data: Record<string, unknown>,
) => api.put(`/forms/${formId}/fields/${fieldId}`, data);
export const archivePlatformFormField = (formId: number | string, fieldId: number | string) =>
  api.delete(`/forms/${formId}/fields/${fieldId}`);

export const listPlatformFormLayouts = (formId: number | string) =>
  api.get(`/forms/${formId}/layouts`);
export const upsertPlatformFormLayout = (
  formId: number | string,
  layoutType: string,
  data: Record<string, unknown>,
) => api.put(`/forms/${formId}/layouts/${layoutType}`, data);

export const listPlatformFormActions = (formId: number | string) =>
  api.get(`/forms/${formId}/actions`);
export const upsertPlatformFormAction = (formId: number | string, data: Record<string, unknown>) =>
  api.post(`/forms/${formId}/actions`, data);
export const updatePlatformFormAction = (
  formId: number | string,
  actionId: number | string,
  data: Record<string, unknown>,
) => api.put(`/forms/${formId}/actions/${actionId}`, data);
export const deletePlatformFormAction = (formId: number | string, actionId: number | string) =>
  api.delete(`/forms/${formId}/actions/${actionId}`);

export const listPlatformFormPermissions = (formId: number | string) =>
  api.get(`/forms/${formId}/permissions`);
export const upsertPlatformFormPermission = (formId: number | string, data: Record<string, unknown>) =>
  api.post(`/forms/${formId}/permissions`, data);
export const updatePlatformFormPermission = (
  formId: number | string,
  permissionId: number | string,
  data: Record<string, unknown>,
) => api.put(`/forms/${formId}/permissions/${permissionId}`, data);
export const deletePlatformFormPermission = (formId: number | string, permissionId: number | string) =>
  api.delete(`/forms/${formId}/permissions/${permissionId}`);

export const listPlatformDynamicRecords = (formId: number | string, params?: Record<string, unknown>, signal?: AbortSignal) =>
  api.get(`/forms/${formId}/records`, { params, signal });
export const getFormRecordActorOptions = (formId: number, field: '_created_by' | '_updated_by', search: OptionSearchRequest) =>
  api.get<{data: Array<{id: number; label: string}>; has_more: boolean}>(`/forms/${formId}/records/actor-options`, {
    params: {field, ...search},
  });
export const createPlatformDynamicRecord = (formId: number | string, data: Record<string, unknown>) =>
  api.post(`/forms/${formId}/records`, { data });
export const getPlatformDynamicRecord = (formId: number | string, recordId: number | string) =>
  api.get(`/forms/${formId}/records/${recordId}`);
export const getAgentRunState = (runId: string) => api.get(`/ai/agent-runs/${runId}`);
export const updatePlatformDynamicRecord = (
  formId: number | string,
  recordId: number | string,
  data: Record<string, unknown>,
  expectedValues?: Record<string, unknown>,
  revision?: RecordRevision,
) => api.put(`/forms/${formId}/records/${recordId}`, { data, expected_values: expectedValues, ...revision });
export interface RecordApproval {
  status: 'draft' | 'pending' | 'approved' | 'rejected';
  can_edit: boolean;
  can_submit: boolean;
  workflow_id?: number;
  history?: Array<Record<string, unknown>>;
}
export const approvalStatusLabels: Record<string, string> = { draft: '草稿', pending: '审批中', approved: '已通过', rejected: '已驳回' };
export const submitPlatformDynamicRecord = (formId: number | string, recordId: number | string, expectedStatus: string, expectedRowVersion?: number) =>
  api.post(`/forms/${formId}/records/${recordId}/submit`, {
    expected_status: expectedStatus,
    ...(expectedRowVersion != null && { expected_row_version: expectedRowVersion }),
  }).then(response => {
    window.dispatchEvent(new CustomEvent('approval-notifications-changed'));
    return response;
  });

export const deletePlatformDynamicRecord = (formId: number | string, recordId: number | string, expectedRowVersion?: number) =>
  api.delete(`/forms/${formId}/records/${recordId}`, expectedRowVersion == null ? undefined
    : { params: { expected_row_version: expectedRowVersion } });

export const listPlatformMenuNodes = (applicationId: number | string) =>
  api.get(`/forms/applications/${applicationId}/menu-nodes`);
export interface MenuOrderItem { id: number; parent_id: number | null; sort_order: number; }
export const savePlatformMenuOrder = (applicationId: number, expected: MenuOrderItem[], nodes: MenuOrderItem[]) =>
  api.put(`/forms/applications/${applicationId}/menu-order`, { expected, nodes });
export const createPlatformMenuNode = (applicationId: number | string, data: Record<string, unknown>) =>
  api.post(`/forms/applications/${applicationId}/menu-nodes`, data);
export const pastePlatformMenuNodes = (applicationId: number, sourceApplicationId: number, nodeIds: number[], parentId: number | null) =>
  api.post<{ data: PlatformMenuNode[]; root_ids: number[] }>(`/forms/applications/${applicationId}/menu-nodes/paste`, {
    source_application_id: sourceApplicationId,
    node_ids: nodeIds,
    parent_id: parentId,
  });
export const updatePlatformMenuNode = (
  applicationId: number | string,
  nodeId: number | string,
  data: Record<string, unknown>,
) => api.put(`/forms/applications/${applicationId}/menu-nodes/${nodeId}`, data);
export const deletePlatformMenuNode = (applicationId: number | string, nodeId: number | string) =>
  api.delete<{ ok: boolean; data: PlatformMenuNode[]; application: { default_route: string; edit_token: string } }>(
    `/forms/applications/${applicationId}/menu-nodes/${nodeId}`,
  );

export const listWorkflowBindings = (formId: number | string) =>
  api.get(`/forms/${formId}/workflow-bindings`);
export const upsertWorkflowBinding = (formId: number | string, data: Record<string, unknown>) =>
  api.post(`/forms/${formId}/workflow-bindings`, data);
export const updateWorkflowBinding = (
  formId: number | string,
  bindingId: number | string,
  data: Record<string, unknown>,
) => api.put(`/forms/${formId}/workflow-bindings/${bindingId}`, data);
export const deleteWorkflowBinding = (formId: number | string, bindingId: number | string) =>
  api.delete(`/forms/${formId}/workflow-bindings/${bindingId}`);

export default api;

export const uploadFormFile = (formId: number | string, fieldName: string, file: File, recordId?: number) => {
  const data = new FormData(); data.append('file', file);
  return api.post(`/forms/${formId}/fields/${encodeURIComponent(fieldName)}/files`, data, { timeout: 120000, params: {record_id: recordId} });
};
export const downloadFormFile = (formId: number | string, fieldName: string, fileId: string, recordId?: number) =>
  api.get(`/forms/${formId}/fields/${encodeURIComponent(fieldName)}/files/${encodeURIComponent(fileId)}`, { params: recordId ? { record_id: recordId } : undefined, responseType: 'blob' });
export const previewDesignerRules = (formId: number | string, controls: unknown[], data: Record<string, unknown>, maskRecord = false, validateOnly = false) =>
  api.post(`/forms/${formId}/rules/preview`, { controls, data, mask_record: maskRecord, validate_only: validateOnly });

export const restorePlatformFormDraft=(id:number|string, version?:number)=>api.post(`/forms/${id}/draft/restore`, version ? {version} : {});

export const exportPlatformDynamicRecords=(formId:number|string,params:Record<string,unknown>)=>api.get(`/forms/${formId}/records-export`,{params,responseType:'blob'});

export const previewFormReferenceOptions=(formId:number,field:string,controls:unknown[],data:Record<string,unknown>,search?:OptionSearchRequest)=>api.post(`/forms/${formId}/fields/${field}/options/preview`,{controls,data,...search});
export const previewOptionSearchSchema=(formId:number,field:string,controls:unknown[])=>api.post(`/forms/${formId}/fields/${field}/options/schema/preview`,{controls});

export const getFormOptionSources=()=>api.get('/forms/reference-sources');
export const previewFormImport=(formId:number,file:File)=>{const data=new FormData();data.append('file',file);return api.post(`/forms/${formId}/imports/preview`,data);};
export const executeFormImport=(formId:number,file:File,mapping:Record<string,string>,requestKey:string,schemaVersion:number)=>{const data=new FormData();data.append('file',file);data.append('mapping',JSON.stringify(mapping));data.append('request_key',requestKey);data.append('schema_version',String(schemaVersion));return api.post(`/forms/${formId}/imports`,data,{timeout:120000});};

export const getEntityTimeline = (id: number, timestamp: string) => api.get(`/ontology/timeline/${id}`, { params: { timestamp } });
export const getModuleReadiness = () => api.get('/productization/readiness');
