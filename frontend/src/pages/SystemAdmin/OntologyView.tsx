import { useEffect, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react';
import { ApartmentOutlined, BranchesOutlined, CheckCircleOutlined, LinkOutlined, NodeIndexOutlined, ReloadOutlined } from '@/components/Icon/ant';
import { Alert, AutoComplete, Button, Card, Checkbox, Col, Descriptions, Drawer, Dropdown, Empty, Form, Input, List, Modal, Popconfirm, Progress, Row, Segmented, Select, Space, Spin, Table, Tabs, Tag, Typography, type FormInstance } from 'antd';
import type { OntologyCandidateInfo } from '../../services/api';
import { listObjectRecords, objectRuntimeError, readObjectRecords, type ObjectRecordSource, type ObjectRecordBinding } from '../../services/objectRuntime';
import { useAuthStore } from '@/stores/authStore';
import OntologySimilaritySettings from './OntologySimilaritySettings';
import { boolTag, RELATION_TYPE_OPTIONS, type OntologyMapping, type OntologyObject, type OntologyRelation, type OntologyVersion } from './semanticAssetShared';
import './ontologyModelView.css';

const IMPACT_SECTION_LABELS: Record<string, string> = {
  forms: '记录来源表单',
  relations: '对象关系',
  mappings: '字段映射',
  knowledge: '知识链接',
};

const CANDIDATE_TYPE_LABELS: Record<string, string> = {
  object: '对象', field: '属性', relation: '关系', mapping: '字段映射', source_model: '数据源建模',
};

const MODEL_STATUS_LABELS: Record<string, string> = {
  draft: '草稿', published: '已发布', deprecated: '已废弃',
  pending_review: '待审核', pending_publish: '待发布', approved: '已通过', rejected: '已拒绝',
};

type ImpactTarget = { objectCode: string; fieldCode?: string };
type ImpactItem = { id?: number; name?: string; label?: string; field?: string; document_id?: number; impact?: string };
type ImpactResult = { blocking: boolean; items?: Record<string, ImpactItem[]> };
type BoundObject = OntologyObject & { record_bound?: boolean; record_binding?: ObjectRecordBinding | null; record_sources?: ObjectRecordSource[] };
type SourceModelReview = {
  source?: { source_id: number; entity_name: string };
  draft?: {
    mode: 'new' | 'reuse';
    object_code: string;
    object_name: string;
    description?: string | null;
    identity_field?: string | null;
    fields: { source_field: string; code: string; name: string; type: string; unit?: string | null; comparable: boolean }[];
    relations: { name: string; source_field: string; target_object_code: string; target_field: string }[];
  };
  validation?: { sample_count: number; warnings?: string[]; relation_checks?: { name: string; matched: number; total: number }[] };
};

type OntologyModelState = {
  candidateStats: { total: number; objects: number; fields: number; relations: number; mappings: number };
  impactLoading: boolean;
  impactResult: ImpactResult | null;
  loadFailed: boolean;
  loading: boolean;
  objectRelations: OntologyRelation[];
  objects: OntologyObject[];
  ontologyCandidates: OntologyCandidateInfo[];
  pendingPublish: OntologyCandidateInfo[];
  ontologyPublishStats: { objects: number; draftObjects: number; fields: number; relations: number; draftRelations: number; mappings: number };
  ontologyTab: string;
  setOntologyTab: (tab: string) => void;
  ontologyVersions: OntologyVersion[];
  relations: OntologyRelation[];
  requestedCandidate: number | undefined;
  reviewingCandidateId: number | undefined;
  selectedCandidate: OntologyCandidateInfo | undefined;
  setSelectedCandidateId: Dispatch<SetStateAction<number | undefined>>;
  selectedObject: OntologyObject | undefined;
  setSelectedObjectId: Dispatch<SetStateAction<string | undefined>>;
  selectedObjectMappings: OntologyMapping[];
};

type OntologyActions = {
  deprecateSelectedObject: () => void;
  objectModalOpen: boolean;
  editingObject: boolean;
  setObjectModalOpen: Dispatch<SetStateAction<boolean>>;
  ontologyObjectForm: FormInstance;
  openObjectModal: (object?: OntologyObject) => void;
  saveOntologyObject: () => Promise<void>;
  savingObject: boolean;
  openRelationModal: (source?: OntologyObject) => void;
  openRelationEditor: (relation: OntologyRelation) => void;
  deleteOntologyRelation: (relation: OntologyRelation) => void;
  editingRelation: boolean;
  openObjectMapping: (object: OntologyObject) => void;
  openSourceModeling: () => void;
  relationModalOpen: boolean;
  setRelationModalOpen: Dispatch<SetStateAction<boolean>>;
  ontologyRelationForm: FormInstance;
  saveOntologyRelation: () => Promise<void>;
  savingRelation: boolean;
  publishOntologyVersion: () => Promise<void>;
  publishingOntology: boolean;
  refreshOntologyGovernance: () => Promise<void>;
  reviewCandidate: (candidate: OntologyCandidateInfo, action: 'approve' | 'reject') => Promise<void>;
  runImpactAnalysis: (fieldCode?: string, objectCode?: string) => Promise<void>;
  load: () => Promise<void>;
};

function ModelStatus({ status = 'published' }: { status?: string }) {
  return <Tag color={status === 'published' ? 'success' : undefined}>{MODEL_STATUS_LABELS[status] ?? status}</Tag>;
}

function CandidateType({ value }: { value: string }) {
  return <Tag color={value === 'relation' ? 'blue' : value === 'mapping' ? 'green' : value === 'source_model' ? 'processing' : 'gold'}>{CANDIDATE_TYPE_LABELS[value] ?? value}</Tag>;
}

function RecordSources({ object, mappings }: { object: BoundObject; mappings: OntologyMapping[] }) {
  const sources = object.record_sources?.length ? object.record_sources : object.record_binding ? [object.record_binding] : [];
  const externalSources = new Map<string, OntologyMapping>();
  mappings.forEach(mapping => {
    const key = `${mapping.source_system} / ${mapping.source_entity}`;
    if (!externalSources.has(key) || mapping.identity_field) externalSources.set(key, mapping);
  });
  return (
    <Descriptions size="small" column={1} items={[{
      key: 'sources',
      label: '记录来源与主标识',
      children: <Space direction="vertical" size={4}>
        {sources.length ? sources.map(source => {
          const identityCode = Object.entries(source.property_fields).find(([, field]) => field === source.key_field)?.[0];
          const identityLabel = object.fields.find(field => (field.code || field.name) === identityCode)?.label;
          return <span key={source.form_id}>表单 #{source.form_id} · {identityLabel || identityCode || source.key_field}</span>;
        }) : <Typography.Text type="secondary">{object.record_bound ? '已绑定记录来源表单' : '暂无记录来源表单'}</Typography.Text>}
        {Array.from(externalSources, ([key, mapping]) => {
          const label = object.fields.find(field => (field.code || field.name) === mapping.target_field_code)?.label || mapping.target_field_code;
          return <span key={key}>{key}{mapping.identity_field
            ? <> · 主标识 <Typography.Text code>{mapping.source_field}</Typography.Text> → {label}</>
            : ' · 已映射'}</span>;
        })}
      </Space>,
    }]} />
  );
}

const MATCH_STATE_LABELS = {
  matched: '已匹配', missing: '无匹配', ambiguous: '存在歧义', unbound: '未绑定', restricted: '无权限',
};

function RelationSamples({ relation, sourceId }: { relation: OntologyRelation; sourceId?: number }) {
  const [preview, setPreview] = useState<{ rows: { key: string; state: string; records: string[]; total: number }[]; error?: string }>();
  useEffect(() => {
    if (!sourceId || relation.status === 'draft' || relation.status === 'deprecated') return;
    const objectId = sourceId;
    const abort = new AbortController();
    async function loadSamples() {
      try {
        const { data: { data: page } } = await listObjectRecords(objectId, { page: 1, page_size: 5 }, abort.signal);
        if (abort.signal.aborted) return;
        const records = page.items.map(item => ({ object_id: objectId, key: item.key }));
        if (!records.length) {
          setPreview({ rows: [] });
          return;
        }
        const { data: { data: details } } = await readObjectRecords(records, abort.signal);
        if (abort.signal.aborted) return;
        setPreview({ rows: details.map(({ key, data, status }) => {
          const match = data?.relations.find(item => String(item.id) === String(relation.db_id ?? relation.id) || (relation.code && item.code === relation.code));
          return {
            key,
            state: match ? MATCH_STATE_LABELS[match.state] : status === 403 ? '无权限' : '无匹配结果',
            records: match?.records.slice(0, 5).map(item => item.key) ?? [],
            total: match?.total ?? 0,
          };
        }) });
      } catch (error) {
        if (!abort.signal.aborted) setPreview({ rows: [], error: objectRuntimeError(error, '无法加载关系样本') });
      }
    }
    void loadSamples();
    return () => abort.abort();
  }, [relation, sourceId]);

  if (relation.status === 'draft') return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="发布关系后可预览记录匹配" />;
  if (relation.status === 'deprecated') return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该关系已废弃" />;
  if (!sourceId) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="源对象暂未绑定记录来源" />;
  if (!preview) return <div className="ontology-model-loading"><Spin /></div>;
  if (preview.error) return <Alert type="error" showIcon message={preview.error} />;
  return <Table size="small" rowKey="key" dataSource={preview.rows} pagination={false} locale={{ emptyText: '源对象暂无可读取的记录' }} columns={[
    { title: '源记录', dataIndex: 'key' },
    { title: '匹配状态', dataIndex: 'state' },
    { title: '目标记录', render: (_, row) => row.records.length ? `${row.records.join('、')}${row.total > row.records.length ? ` 等 ${row.total} 条` : ''}` : '—' },
  ]} />;
}

function CandidateDetails({ candidate, action }: { candidate: OntologyCandidateInfo; action: ReactNode }) {
  const review = candidate.candidate_type === 'source_model' ? candidate.payload as SourceModelReview : undefined;
  const draft = review?.draft;
  return (
    <div className="ontology-model-stack">
      <Space wrap><CandidateType value={candidate.candidate_type} /><ModelStatus status={candidate.status} />{!review && <Tag>{Math.round(candidate.confidence * 100)}%</Tag>}</Space>
      <Typography.Title level={5}>{candidate.title}</Typography.Title>
      {draft ? <>
        <Descriptions size="small" column={1} items={[
          { key: 'source', label: '数据来源', children: review?.source ? `${review.source.entity_name} · 来源 #${review.source.source_id}` : candidate.source_ref },
          { key: 'object', label: draft.mode === 'reuse' ? '复用对象' : '新建对象', children: <Space wrap>{draft.object_name}<Typography.Text code>{draft.object_code}</Typography.Text></Space> },
          { key: 'identity', label: '来源主标识', children: draft.identity_field || '未指定' },
          { key: 'summary', label: '验证样本', children: `${review?.validation?.sample_count ?? 0} 条` },
        ]} />
        {draft.description && <Typography.Text>{draft.description}</Typography.Text>}
        {review?.validation?.warnings?.length ? <Alert type="warning" showIcon message="验证提示" description={<ul className="ontology-model-warning-list">
          {review.validation.warnings.map(warning => <li key={warning}>{warning}</li>)}
        </ul>} /> : null}
        <details className="ontology-model-review-details" open>
          <summary>{draft.fields.length} 项属性映射</summary>
          <Table size="small" rowKey="source_field" dataSource={draft.fields} pagination={draft.fields.length > 5 ? { pageSize: 5, hideOnSinglePage: true } : false} columns={[
            { title: '来源字段', dataIndex: 'source_field' },
            { title: '对象属性', dataIndex: 'name', render: (_, field) => <>{field.name} <Typography.Text type="secondary">{field.code}</Typography.Text></> },
            { title: '类型', dataIndex: 'type', render: (type, field) => <>{type}{field.unit && ` · ${field.unit}`}{field.comparable && <Tag>可比较</Tag>}</> },
          ]} />
        </details>
        {draft.relations.length > 0 && <details className="ontology-model-review-details">
          <summary>{draft.relations.length} 条关系</summary>
          <List size="small" dataSource={draft.relations} renderItem={item => {
            const check = review?.validation?.relation_checks?.find(result => result.name === item.name);
            return <List.Item extra={check && <Tag>{check.matched} / {check.total} 条匹配</Tag>}>
              <List.Item.Meta title={item.name} description={`${item.source_field} → ${item.target_object_code}.${item.target_field}`} />
            </List.Item>;
          }} />
        </details>}
      </> : <>
        {candidate.source_ref && <Typography.Text type="secondary">{candidate.source_ref}</Typography.Text>}
        <pre className="ontology-payload-preview">{JSON.stringify(candidate.payload, null, 2)}</pre>
      </>}
      {action}
    </div>
  );
}

export function OntologyView({ model, actions, fieldMapping }: { model: OntologyModelState; actions: OntologyActions; fieldMapping: ReactNode }) {
  const isAdmin = Boolean(useAuthStore(state => state.user?.is_admin));
  const {
    candidateStats,
    impactLoading,
    impactResult,
    loadFailed,
    loading,
    objectRelations,
    objects,
    ontologyCandidates,
    pendingPublish,
    ontologyPublishStats,
    ontologyTab,
    setOntologyTab,
    ontologyVersions,
    relations,
    requestedCandidate,
    reviewingCandidateId,
    selectedCandidate,
    setSelectedCandidateId,
    selectedObject,
    setSelectedObjectId,
    selectedObjectMappings,
  } = model;

  const {
    deprecateSelectedObject,
    objectModalOpen,
    editingObject,
    setObjectModalOpen,
    ontologyObjectForm,
    openObjectModal,
    saveOntologyObject,
    savingObject,
    openRelationModal,
    openRelationEditor,
    deleteOntologyRelation,
    editingRelation,
    openObjectMapping,
    openSourceModeling,
    relationModalOpen,
    setRelationModalOpen,
    ontologyRelationForm,
    saveOntologyRelation,
    savingRelation,
    publishOntologyVersion,
    publishingOntology,
    refreshOntologyGovernance,
    reviewCandidate,
    runImpactAnalysis,
    load,
  } = actions;
  const unavailable = loadFailed
    ? <Alert type="error" message="无法读取数据中心" action={<Button size="small" onClick={load}>重试</Button>} />
    : <div className="data-center-empty"><Spin /></div>;
  const [impactTarget, setImpactTarget] = useState<ImpactTarget>();
  const [analyzedTarget, setAnalyzedTarget] = useState<ImpactTarget>();
  const [previewRelation, setPreviewRelation] = useState<OntologyRelation>();
  const [selectedReleaseId, setSelectedReleaseId] = useState<number>();
  const governanceSection = ontologyTab === 'publish' || ontologyTab === 'history' ? ontologyTab : 'candidates';
  const activeTab = ['governance', 'candidates', 'publish', 'history'].includes(ontologyTab)
    ? 'governance'
    : ontologyTab === 'impact' ? 'objects' : ontologyTab;
  const objectByCode = (code: string) => objects.find(item => item.code === code || item.id === code);
  const objectName = (code: string) => objectByCode(code)?.name || code;
  const releaseCandidate = pendingPublish.find(item => item.id === selectedReleaseId) ?? pendingPublish[0];
  const currentImpactTarget = impactTarget ?? (selectedObject && { objectCode: selectedObject.code });
  const currentImpactField = objects.find(object => object.code === currentImpactTarget?.objectCode)
    ?.fields.find(field => (field.code || field.name) === currentImpactTarget?.fieldCode);
  const showImpactResult = impactResult && analyzedTarget?.objectCode === currentImpactTarget?.objectCode
    && analyzedTarget?.fieldCode === currentImpactTarget?.fieldCode;
  const previewMatch = previewRelation?.record_link ?? previewRelation?.source_model_match;
  const previewSource = previewRelation && objectByCode(previewRelation.source);
  const previewSourceId = (previewSource as BoundObject | undefined)?.record_bound === false
    ? undefined
    : previewSource?.db_id ?? Number(previewSource?.id);
  const requestedCandidatePage = Math.max(1, Math.floor(ontologyCandidates.findIndex(item => item.id === requestedCandidate) / 10) + 1);

  function analyzeImpact(target: ImpactTarget) {
    setAnalyzedTarget(target);
    void runImpactAnalysis(target.fieldCode, target.objectCode);
  }

  function openImpact(fieldCode?: string, objectCode = selectedObject?.code) {
    if (!objectCode) return;
    const target = { objectCode, fieldCode };
    setImpactTarget(target);
    analyzeImpact(target);
  }

  function closeImpact() {
    setImpactTarget(undefined);
    setAnalyzedTarget(undefined);
    if (ontologyTab === 'impact') setOntologyTab('objects');
  }

  function withdrawAction(candidate: OntologyCandidateInfo) {
    return <Popconfirm title="撤回该建模方案？" description="如需再次发布，可从数据源重新验证并提交。" okText="撤回" cancelText="取消" onConfirm={() => reviewCandidate(candidate, 'reject')}>
      <Button danger size="small" loading={reviewingCandidateId === candidate.id}>撤回</Button>
    </Popconfirm>;
  }

  return (
    <>
      <div className="ontology-workbench ontology-workbench-mapping">
        <main className="ontology-main">
          <Tabs
            className="ontology-governance-tabs ontology-model-tabs"
            activeKey={activeTab}
            onChange={(tab) => tab === 'mapping' ? openSourceModeling() : setOntologyTab(tab)}
            tabBarExtraContent={<Button size="small" icon={<ReloadOutlined />} onClick={refreshOntologyGovernance}>刷新</Button>}
            items={[
              {
                key: 'objects',
                label: '对象模型',
                children: <div className="ontology-model-stack">
                  <div className="ontology-model-actions">
                    <Button icon={<LinkOutlined />} onClick={openSourceModeling}>从数据源建模</Button>
                    <Button type="primary" icon={<ApartmentOutlined />} onClick={() => openObjectModal()}>手动新建</Button>
                  </div>
                  <div className="ontology-model-object-grid">
                    <aside className="ontology-directory">
                      <Card
                        className="semantic-side-card"
                        title="对象目录"
                      >
                        <Select
                          aria-label="选择对象"
                          value={selectedObject?.id}
                          style={{ width: '100%', marginBottom: 12 }}
                          options={objects.map((item) => ({ label: `${item.name} / ${item.code}`, value: item.id }))}
                          onChange={setSelectedObjectId}
                          placeholder="选择对象"
                        />
                        <List
                          className="ontology-object-list"
                          dataSource={objects}
                          locale={{ emptyText: '暂无对象' }}
                          renderItem={(item) => <Dropdown trigger={['contextMenu']} menu={{ items: [
                            { key: 'mapping', label: '映射来源字段', icon: <LinkOutlined />, onClick: () => openObjectMapping(item) },
                            { key: 'relation', label: '从此对象新建关系', icon: <BranchesOutlined />, onClick: () => openRelationModal(item) },
                          ] }}>
                            <List.Item className={item.id === selectedObject?.id ? 'semantic-list-item active' : 'semantic-list-item'} onClick={() => setSelectedObjectId(item.id)}>
                              <List.Item.Meta
                                avatar={<ApartmentOutlined />}
                                title={<Space wrap><span>{item.name}</span><ModelStatus status={item.status} /></Space>}
                                description={`${item.code} · ${item.fields.length} 个属性`}
                              />
                            </List.Item>
                          </Dropdown>}
                        />
                      </Card>
                    </aside>
                    <div className="ontology-model-stack ontology-model-object-detail">
                      {selectedObject ? <>
                        <Card
                          title={<Space wrap><NodeIndexOutlined />{selectedObject.name}<Tag>{selectedObject.code}</Tag></Space>}
                          extra={(
                            <Space wrap>
                              <Button size="small" onClick={() => openObjectModal(selectedObject)}>编辑</Button>
                              <Button size="small" danger onClick={deprecateSelectedObject}>废弃</Button>
                              <Button size="small" onClick={() => openImpact()}>查看影响</Button>
                            </Space>
                          )}
                        >
                          <Typography.Paragraph>{selectedObject.description || '暂无对象说明'}</Typography.Paragraph>
                          <Descriptions size="small" column={{ xs: 1, sm: 2, xl: 4 }} items={[
                            { key: 'domain', label: '领域', children: selectedObject.domain || '—' },
                            { key: 'status', label: '状态', children: <ModelStatus status={selectedObject.status} /> },
                            { key: 'source', label: '创建来源', children: selectedObject.source === 'manual' ? '手动建模' : selectedObject.source },
                            { key: 'confidence', label: '置信度', children: `${Math.round((selectedObject.confidence ?? 1) * 100)}%` },
                          ]} />
                          {(isAdmin || selectedObjectMappings.length > 0) && <RecordSources object={selectedObject} mappings={selectedObjectMappings} />}
                        </Card>
                        <Card title="对象属性" extra={<Space wrap>
                          {isAdmin && <OntologySimilaritySettings key={selectedObject.id} object={selectedObject} onSaved={refreshOntologyGovernance} />}
                          <Button size="small" icon={<LinkOutlined />} onClick={() => openObjectMapping(selectedObject)}>映射来源字段</Button>
                        </Space>}>
                          <Table
                            size="small"
                            rowKey={(record) => record.id ?? record.name}
                            dataSource={selectedObject.fields}
                            pagination={{ pageSize: 8, hideOnSinglePage: true }}
                            scroll={{ x: 620 }}
                            columns={[
                              { title: '属性名称', dataIndex: 'label' },
                              { title: '属性编码', dataIndex: 'name', render: (name: string, field) => field.code || name },
                              { title: '类型', dataIndex: 'type', render: (type: string, field) => <Space size={4}><Tag>{type}</Tag>{field.unit}</Space> },
                              { title: '列表', dataIndex: 'list', render: boolTag },
                              { title: '表单', dataIndex: 'form', render: boolTag },
                              { title: '搜索', dataIndex: 'search', render: boolTag },
                              { title: '影响', width: 92, render: (_, record) => <Button size="small" aria-label={`查看${record.label}的影响`} onClick={() => openImpact(record.code || record.name)}>查看</Button> },
                            ]}
                          />
                        </Card>
                        <Card title="已批准的外部字段映射">
                          <Table
                            size="small"
                            rowKey="id"
                            dataSource={selectedObjectMappings}
                            pagination={{ pageSize: 5, hideOnSinglePage: true }}
                            scroll={{ x: 560 }}
                            locale={{ emptyText: '暂无已批准的外部映射' }}
                            columns={[
                              { title: '来源系统', dataIndex: 'source_system', width: 100 },
                              { title: '来源表', dataIndex: 'source_entity' },
                              { title: '来源字段', dataIndex: 'source_field', render: (field, mapping) => <Space wrap>{field}{mapping.identity_field && <Tag color="processing">主标识</Tag>}</Space> },
                              { title: '对象属性', dataIndex: 'target_field_code', render: (code: string) => selectedObject.fields.find(field => (field.code || field.name) === code)?.label || code },
                              { title: '置信度', dataIndex: 'confidence', width: 120, render: (value: number) => <Progress percent={Math.round((value ?? 0) * 100)} size="small" /> },
                            ]}
                          />
                        </Card>
                      </> : loading || loadFailed ? unavailable : <Card><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有业务对象" /></Card>}
                    </div>
                  </div>
                </div>,
              },
              {
                key: 'relations',
                label: '关系模型',
                children: (
                  <Row gutter={[12, 12]}>
                    <Col xs={24} xxl={17}>
                      <Card title="对象关系" extra={<Button type="primary" icon={<BranchesOutlined />} size="small" disabled={!objects.length} onClick={() => openRelationModal()}>新增关系</Button>}>
                        <Table
                          size="small"
                          rowKey="id"
                          dataSource={relations}
                          pagination={{ pageSize: 10, hideOnSinglePage: true }}
                          scroll={{ x: 680 }}
                          locale={{ emptyText: '暂无对象关系' }}
                          columns={[
                            { title: '源对象', dataIndex: 'source', render: objectName },
                            { title: '关系', dataIndex: 'label', render: (label, record) => <Button type="link" size="small" onClick={() => setPreviewRelation(record)}>{label}</Button> },
                            { title: '目标对象', dataIndex: 'target', render: objectName },
                            {
                              title: '记录匹配',
                              dataIndex: 'record_linked',
                              render: (linked: boolean, record: OntologyRelation) => {
                                const rule = record.record_link ?? record.source_model_match;
                                if (rule) return <Tag color={linked ? 'green' : 'processing'}>{rule.source_field} = {rule.target_field}</Tag>;
                                return <Tag color={linked ? 'green' : undefined}>{linked ? '已配置' : '未配置'}</Tag>;
                              },
                            },
                            { title: '状态', dataIndex: 'status', render: (value) => <ModelStatus status={value} /> },
                            ...(isAdmin ? [{
                              title: '操作',
                              width: 108,
                              render: (_: unknown, record: OntologyRelation) => (
                                <Space size={4}>
                                  <Button size="small" type="link" onClick={() => openRelationEditor(record)}>编辑</Button>
                                  <Button size="small" type="link" danger onClick={() => deleteOntologyRelation(record)}>删除</Button>
                                </Space>
                              ),
                            }] : []),
                          ]}
                        />
                      </Card>
                    </Col>
                    <Col xs={24} xxl={7}>
                      <Card title="按对象查看关系">
                        <Select
                          aria-label="查看指定对象的关系"
                          value={selectedObject?.id}
                          options={objects.map(item => ({ label: item.name, value: item.id }))}
                          onChange={setSelectedObjectId}
                          placeholder="选择对象"
                          className="ontology-model-wide"
                        />
                        <List
                          size="small"
                          dataSource={objectRelations}
                          pagination={objectRelations.length > 6 ? { size: 'small', pageSize: 6 } : false}
                          locale={{ emptyText: '暂无关联关系' }}
                          renderItem={relation => <List.Item>
                            <List.Item.Meta
                              title={<Button type="link" size="small" onClick={() => setPreviewRelation(relation)}>{relation.label}</Button>}
                              description={`${objectName(relation.source)} → ${objectName(relation.target)}`}
                            />
                          </List.Item>}
                        />
                      </Card>
                    </Col>
                  </Row>
                ),
              },
              { key: 'mapping', label: '从数据源建模', children: fieldMapping },
              {
                key: 'governance',
                label: '审核与发布',
                children: <div className="ontology-model-stack">
                  <Segmented
                    aria-label="审核与发布阶段"
                    value={governanceSection}
                    onChange={setOntologyTab}
                    options={[
                      { label: `待审核 · ${candidateStats.total}`, value: 'candidates' },
                      { label: `待发布 · ${pendingPublish.length}`, value: 'publish' },
                      { label: '版本历史', value: 'history' },
                    ]}
                  />
                  {governanceSection === 'candidates' && <Row gutter={[12, 12]}>
                    <Col xs={24} xl={14}>
                      <Card title="待审核事项">
                        <Table
                          key={requestedCandidate ? `${requestedCandidate}-${requestedCandidatePage}` : 'candidate-queue'}
                          size="small"
                          rowKey="id"
                          dataSource={ontologyCandidates}
                          pagination={{
                            pageSize: 10,
                            hideOnSinglePage: true,
                            defaultCurrent: requestedCandidatePage,
                          }}
                          onRow={record => ({ onClick: () => setSelectedCandidateId(record.id) })}
                          rowClassName={record => record.id === selectedCandidate?.id ? 'active-row' : ''}
                          locale={{ emptyText: '暂无待审核事项' }}
                          columns={[
                            { title: '类型', dataIndex: 'candidate_type', width: 112, render: (value: string) => <CandidateType value={value} /> },
                            { title: '候选', dataIndex: 'title', render: (title, record) => <Button size="small" type="link" className="ontology-model-row-link" onClick={() => setSelectedCandidateId(record.id)}>{title}</Button> },
                            { title: '置信度', dataIndex: 'confidence', width: 110, render: (value: number, candidate) => candidate.candidate_type === 'source_model' ? '—' : <Progress percent={Math.round((value ?? 0) * 100)} size="small" /> },
                          ]}
                        />
                      </Card>
                    </Col>
                    <Col xs={24} xl={10}>
                      <Card title="审核详情">
                        {selectedCandidate ? <CandidateDetails key={selectedCandidate.id} candidate={selectedCandidate} action={<Space wrap>
                          <Button type="primary" icon={<CheckCircleOutlined />} loading={reviewingCandidateId === selectedCandidate.id} onClick={() => reviewCandidate(selectedCandidate, 'approve')}>通过审核</Button>
                          <Button danger loading={reviewingCandidateId === selectedCandidate.id} onClick={() => reviewCandidate(selectedCandidate, 'reject')}>拒绝</Button>
                        </Space>} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待审核事项" />}
                      </Card>
                    </Col>
                  </Row>}
                  {governanceSection === 'publish' && <Row gutter={[12, 12]}>
                    <Col xs={24} xl={14}>
                      <div className="ontology-model-stack">
                        <Card title="待发布建模方案">
                          <Table
                            size="small"
                            rowKey="id"
                            dataSource={pendingPublish}
                            pagination={{ pageSize: 8, hideOnSinglePage: true }}
                            locale={{ emptyText: '暂无待发布的建模方案' }}
                            onRow={record => ({ onClick: () => setSelectedReleaseId(record.id) })}
                            rowClassName={record => record.id === releaseCandidate?.id ? 'active-row' : ''}
                            columns={[
                              { title: '方案', dataIndex: 'title', render: (title, record) => <Button size="small" type="link" className="ontology-model-row-link" onClick={() => setSelectedReleaseId(record.id)}>{title}</Button> },
                              { title: '来源', dataIndex: 'source_ref' },
                            ]}
                          />
                        </Card>
                        {releaseCandidate && <Card title="发布方案详情">
                          <CandidateDetails key={releaseCandidate.id} candidate={releaseCandidate} action={withdrawAction(releaseCandidate)} />
                        </Card>}
                      </div>
                    </Col>
                    <Col xs={24} xl={10}>
                      <Card title="发布前检查">
                        <div className="ontology-model-stack">
                          <Descriptions size="small" column={2} items={[
                            { key: 'objects', label: '对象', children: ontologyPublishStats.objects },
                            { key: 'fields', label: '属性', children: ontologyPublishStats.fields },
                            { key: 'relations', label: '关系', children: ontologyPublishStats.relations },
                            { key: 'mappings', label: '字段映射', children: ontologyPublishStats.mappings },
                          ]} />
                          {pendingPublish.length > 0 && <Alert type="info" showIcon message={`发布后 ${pendingPublish.length} 个通过审核的建模方案将生效。`} />}
                          {(ontologyPublishStats.draftObjects > 0 || ontologyPublishStats.draftRelations > 0) && (
                            <Alert type="info" showIcon message={`本版本还会发布 ${ontologyPublishStats.draftObjects} 个草稿对象和 ${ontologyPublishStats.draftRelations} 条草稿关系。`} />
                          )}
                          {candidateStats.total > 0 && <Alert type="warning" showIcon message={`另有 ${candidateStats.total} 项待审核。`} action={<Button type="link" size="small" onClick={() => setOntologyTab('candidates')}>查看</Button>} />}
                          <Space wrap>
                            <Button type="primary" icon={<CheckCircleOutlined />} loading={publishingOntology} onClick={publishOntologyVersion}>发布新版本</Button>
                            {selectedObject && <Button onClick={() => openImpact()}>查看影响</Button>}
                          </Space>
                        </div>
                      </Card>
                    </Col>
                  </Row>}
                  {governanceSection === 'history' && <Card title="版本历史">
                    <Table
                      size="small"
                      rowKey="id"
                      dataSource={ontologyVersions}
                      pagination={{ pageSize: 12, hideOnSinglePage: true }}
                      locale={{ emptyText: '暂无已发布版本' }}
                      scroll={{ x: 550 }}
                      columns={[
                        { title: '版本', dataIndex: 'version', width: 90, render: (value) => <Tag color="blue">v{value}</Tag> },
                        { title: '标题', dataIndex: 'title' },
                        { title: '发布时间', dataIndex: 'published_at', width: 210 },
                        { title: '快照', width: 240, render: (_, record: OntologyVersion) => `${record.snapshot?.objects?.length ?? 0} 个对象 · ${record.snapshot?.relations?.length ?? 0} 条关系 · ${record.snapshot?.mappings?.length ?? 0} 条映射` },
                      ]}
                    />
                  </Card>}
                </div>,
              },
            ]}
          />
        </main>
      </div>
      <Drawer title="影响分析" open={Boolean(impactTarget) || ontologyTab === 'impact'} onClose={closeImpact} width={540}>
        <div className="ontology-model-stack">
          <div className="ontology-model-impact-controls">
            <Select
              aria-label="分析对象"
              placeholder="选择对象"
              disabled={impactLoading}
              value={currentImpactTarget?.objectCode}
              options={objects.map(item => ({ value: item.code, label: `${item.name} / ${item.code}` }))}
              onChange={objectCode => setImpactTarget({ objectCode })}
            />
            <Button type="primary" loading={impactLoading} disabled={!currentImpactTarget} onClick={() => currentImpactTarget && analyzeImpact(currentImpactTarget)}>检查影响</Button>
          </div>
          {currentImpactTarget?.fieldCode && <Typography.Text type="secondary">分析属性 · {currentImpactField?.label || currentImpactTarget.fieldCode}</Typography.Text>}
          {impactLoading ? <div className="ontology-model-loading"><Spin /></div> : showImpactResult ? <>
            <Alert type={impactResult.blocking ? 'warning' : 'success'} showIcon message={impactResult.blocking ? '存在需要评审的变更影响' : '暂无阻断影响'} />
            {Object.entries(impactResult.items ?? {}).map(([key, items]) => (
              <div className="ontology-impact-section" key={key}>
                <Typography.Text strong>{IMPACT_SECTION_LABELS[key] ?? key}</Typography.Text>
                <List
                  size="small"
                  dataSource={items}
                  locale={{ emptyText: '无影响项' }}
                  renderItem={item => <List.Item>{item.name ?? item.label ?? item.field ?? item.document_id ?? item.id}<Typography.Text type="secondary">{item.impact ? ` · ${item.impact}` : ''}</Typography.Text></List.Item>}
                />
              </div>
            ))}
          </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="选择对象后检查相关来源、关系和映射" />}
        </div>
      </Drawer>
      <Drawer title={previewRelation?.label || '关系详情'} open={Boolean(previewRelation)} onClose={() => setPreviewRelation(undefined)} width={640}>
        {previewRelation && <div className="ontology-model-stack">
          <Descriptions size="small" column={1} items={[
            { key: 'direction', label: '方向', children: `${objectName(previewRelation.source)} → ${objectName(previewRelation.target)}` },
            { key: 'type', label: '关系类型', children: previewRelation.type },
            { key: 'match', label: '匹配依据', children: previewMatch ? `${previewMatch.source_field} = ${previewMatch.target_field}` : '未配置字段匹配' },
            { key: 'runtime', label: '记录匹配', children: previewRelation.record_linked ? '已配置' : '未配置' },
          ]} />
          {previewRelation.description && <Typography.Paragraph>{previewRelation.description}</Typography.Paragraph>}
          {previewSource && <Space wrap>
            <Button size="small" onClick={() => { setPreviewRelation(undefined); openImpact(undefined, previewSource.code); }}>查看源对象影响</Button>
            <Button size="small" onClick={() => { setPreviewRelation(undefined); openImpact(undefined, objectByCode(previewRelation.target)?.code ?? previewRelation.target); }}>查看目标对象影响</Button>
          </Space>}
          <Card size="small" title="样本预览" extra={<Typography.Text type="secondary">最多 5 条源记录</Typography.Text>}>
            <RelationSamples key={previewRelation.id} relation={previewRelation} sourceId={previewSourceId} />
          </Card>
        </div>}
      </Drawer>
      <Modal title={editingObject ? '编辑对象' : '手动新建对象'} open={objectModalOpen} onCancel={() => setObjectModalOpen(false)} onOk={saveOntologyObject} confirmLoading={savingObject} width={780} okText="保存">
        <Form form={ontologyObjectForm} layout="vertical">
          <Row gutter={12}>
            <Col span={12}><Form.Item name="name" label="对象名称" rules={[{ required: true }]}><Input /></Form.Item></Col>
            <Col span={12}><Form.Item name="code" label="对象编码" rules={[{ required: true, whitespace: true }, { max: 120 }]}><Input disabled={editingObject} /></Form.Item></Col>
            <Col span={12}><Form.Item name="domain" label="领域"><Input /></Form.Item></Col>
            <Col span={12}><Form.Item name="status" label="状态"><Select options={['draft', 'published', 'deprecated'].map(value => ({ value, label: MODEL_STATUS_LABELS[value] }))} /></Form.Item></Col>
          </Row>
          <Form.Item name="description" label="说明"><Input.TextArea rows={2} /></Form.Item>
          <Form.List name="fields">
            {(fields, { add, remove }) => (
              <Space direction="vertical" style={{ width: '100%' }}>
                <Space style={{ justifyContent: 'space-between', width: '100%' }}><Typography.Text strong>属性</Typography.Text><Button size="small" onClick={() => add({ type: 'string', list: true, form: true })}>新增属性</Button></Space>
                {fields.map((field) => (
                  <Row gutter={8} key={field.key} align="middle">
                    <Col span={7}><Form.Item name={[field.name, 'code']} rules={[{ required: true, whitespace: true }, { max: 120 }]}><Input placeholder="属性编码" /></Form.Item></Col>
                    <Col span={7}><Form.Item name={[field.name, 'label']} rules={[{ max: 200 }]}><Input placeholder="属性名称" /></Form.Item></Col>
                    <Col span={5}><Form.Item name={[field.name, 'type']}><Select options={['string', 'number', 'datetime', 'enum', 'boolean'].map((value) => ({ value, label: value }))} /></Form.Item></Col>
                    <Col span={3}><Form.Item name={[field.name, 'search']} valuePropName="checked"><Checkbox>搜索</Checkbox></Form.Item></Col>
                    <Col span={2}><Button danger size="small" onClick={() => remove(field.name)}>删</Button></Col>
                  </Row>
                ))}
              </Space>
            )}
          </Form.List>
        </Form>
      </Modal>
      <Modal title={editingRelation ? '编辑关系' : '新增对象关系'} open={relationModalOpen} onCancel={() => setRelationModalOpen(false)} onOk={saveOntologyRelation} confirmLoading={savingRelation} okText="保存">
        <Form form={ontologyRelationForm} layout="vertical">
          {editingRelation && <Alert style={{ marginBottom: 12 }} type="info" showIcon message="关系编码不可修改。更换源对象或目标对象会清除已配置的记录匹配。" />}
          <Row gutter={12}>
            <Col span={12}><Form.Item name="name" label="关系名称" rules={[{ required: true, whitespace: true }]}><Input /></Form.Item></Col>
            <Col span={12}>
              <Form.Item name="code" label="关系编码" rules={[{ max: 180 }]} extra={editingRelation ? undefined : '留空时按“源对象_关系类型_目标对象”生成。同一对对象有多条关系时需填写。'}>
                <Input placeholder="可选" disabled={editingRelation} />
              </Form.Item>
            </Col>
          </Row>
          <Row gutter={12}>
            <Col span={12}><Form.Item name="source_object_code" label="源对象" rules={[{ required: true }]}><Select options={objects.map((item) => ({ value: item.code, label: `${item.name} / ${item.code}` }))} /></Form.Item></Col>
            <Col span={12}><Form.Item name="target_object_code" label="目标对象" rules={[{ required: true }]}><Select options={objects.map((item) => ({ value: item.code, label: `${item.name} / ${item.code}` }))} /></Form.Item></Col>
          </Row>
          <Form.Item name="relation_type" label="关系类型" rules={[{ required: true, whitespace: true }, { max: 100 }]} extra="可选常用类型，也可输入自定义类型">
            <AutoComplete options={RELATION_TYPE_OPTIONS} filterOption={(input, option) => String(option?.value ?? '').toLowerCase().includes(input.toLowerCase()) || String(option?.label ?? '').includes(input)} />
          </Form.Item>
          <Form.Item name="description" label="说明"><Input.TextArea rows={2} /></Form.Item>
        </Form>
      </Modal>
    </>
  );
}
