import React, { useState, useCallback, useEffect, useRef } from 'react';
import { useFormChanges } from '@/hooks/useDiscardChanges';
import { useEditorExit } from '@/hooks/useEditorExit';
import { useListMemory } from '@/hooks/useListMemory';
import { useReducedMotion } from '@/hooks/useReducedMotion';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import RefreshButton from '@/components/RefreshButton';
import { StateBlock } from '@/components/StateBlock';
import { canKeepPreviousResult } from '@/utils/refresh';
import {
  Card,
  Alert,
  Table,
  Button,
  Modal,
  Form,
  Grid,
  Input,
  type InputRef,
  Select,
  Skeleton,
  Tag,
  Space,
  Row,
  Col,
  Typography,
  Statistic,
  message,
  Popconfirm,
  Steps,
  Descriptions,
} from 'antd';
import {
  PlusOutlined,
  PlayCircleOutlined,
  BranchesOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  ClockCircleOutlined,
  SyncOutlined,
  EyeOutlined,
} from '@/components/Icon/ant';
import {
  listPipelines,
  createPipeline,
  runPipeline,
  listPipelineRuns,
} from '@/services/api';
import { formatServerDateTime } from '@/utils/dateTime';

const { Title, Text } = Typography;
const { Option } = Select;
const { TextArea } = Input;

interface Pipeline {
  id: number;
  name: string;
  description: string;
  source_type: string;
  source_id: number;
  target_type: string;
  target_id: number;
  schedule: string;
  status: string;
  steps: PipelineStep[];
  created_at: string;
  updated_at: string;
}

interface PipelineStep {
  name: string;
  type: string;
  config: Record<string, unknown>;
}

interface PipelineRun {
  id: number;
  pipeline_id: number;
  status: string;
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
  records_processed: number;
  error_message: string | null;
}

const STATUS_CONFIG: Record<string, { color: string; text: string; icon: React.ReactNode }> = {
  active: { color: 'success', text: '活跃', icon: <CheckCircleOutlined /> },
  draft: { color: 'default', text: '草稿', icon: <ClockCircleOutlined /> },
  paused: { color: 'warning', text: '已暂停', icon: <ClockCircleOutlined /> },
  inactive: { color: 'default', text: '未激活', icon: <ClockCircleOutlined /> },
  error: { color: 'error', text: '异常', icon: <CloseCircleOutlined /> },
  running: { color: 'processing', text: '运行中', icon: <SyncOutlined spin /> },
};

const RUN_STATUS_CONFIG: Record<string, { color: string; text: string }> = {
  completed: { color: 'success', text: '已完成' },
  success: { color: 'success', text: '成功' },
  running: { color: 'processing', text: '运行中' },
  failed: { color: 'error', text: '失败' },
  pending: { color: 'default', text: '等待中' },
  cancelled: { color: 'warning', text: '已取消' },
};

const STEP_TYPES = [
  { value: 'extract', label: '数据抽取 (Extract)' },
  { value: 'transform', label: '数据转换 (Transform)' },
  { value: 'validate', label: '数据校验 (Validate)' },
  { value: 'load', label: '数据加载 (Load)' },
  { value: 'filter', label: '数据过滤 (Filter)' },
  { value: 'aggregate', label: '数据聚合 (Aggregate)' },
  { value: 'enrich', label: '数据增强 (Enrich)' },
];

const SCHEDULE_OPTIONS = [
  { value: 'manual', label: '手动触发' },
  { value: '*/5 * * * *', label: '每 5 分钟' },
  { value: '*/15 * * * *', label: '每 15 分钟' },
  { value: '*/30 * * * *', label: '每 30 分钟' },
  { value: '0 * * * *', label: '每小时' },
  { value: '0 */6 * * *', label: '每 6 小时' },
  { value: '0 0 * * *', label: '每天零点' },
  { value: '0 8 * * *', label: '每天早 8 点' },
];

function readRows<T>(payload: T[] | { data?: T[]; items?: T[] }) {
  const rows = Array.isArray(payload) ? payload : payload?.data ?? payload?.items;
  if (!Array.isArray(rows)) throw new Error('无效的管线列表');
  return rows;
}

function pipelinePayload(values: Record<string, unknown>) {
  const { source_type, source_id, target_type, target_id } = values;
  const steps = ((values.steps as string[]) || []).map((name, order) => ({ name, type: name, config: {}, order }));
  // PipelineCreate persists the configuration as a JSON string.
  return { ...values, steps, config: JSON.stringify({ source_type, source_id, target_type, target_id, steps }) };
}

export default function PipelinePage() {
  const reduced = useReducedMotion();
  const screens = Grid.useBreakpoint();
  const nameInput = useRef<InputRef>(null);
  const [rows, setRows] = useState<Pipeline[]>();
  const [page, setPage] = useListMemory('pipeline-page', 1);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [updatedId, setUpdatedId] = useState<number>();
  const listRequest = useRef(0);
  const detailRequest = useRef(0);
  const [createModalVisible, setCreateModalVisible] = useState(false);
  const [detailModalVisible, setDetailModalVisible] = useState(false);
  const [selectedPipeline, setSelectedPipeline] = useState<Pipeline | null>(null);
  const [history, setHistory] = useState<PipelineRun[] | null>();
  const [form] = Form.useForm();
  const changes = useFormChanges();
  const editor = useEditorExit({
    open: createModalVisible,
    busy: saving,
    dirty: changes.dirty,
    onDiscard: () => setCreateModalVisible(false),
    changesRecord: search => new URLSearchParams(search).get('view') !== 'pipelines',
  });

  const fetchPipelines = useCallback(async () => {
    const request = ++listRequest.current;
    setLoading(true);
    setListError(false);
    try {
      const res = await listPipelines();
      if (request !== listRequest.current) return false;
      const next = readRows<Pipeline>(res.data);
      setRows(next);
      setPage(previous => Math.min(previous, Math.ceil(next.length / 10) || 1));
      return true;
    } catch (error) {
      if (request !== listRequest.current) return false;
      if (!canKeepPreviousResult(error)) setRows(undefined);
      setListError(true);
      return false;
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, [setPage]);

  useRequestEffect(() => {
    void fetchPipelines();
    return () => {
      listRequest.current++;
      detailRequest.current++;
    };
  }, [fetchPipelines]);

  useEffect(() => {
    if (updatedId === undefined) return;
    const timer = window.setTimeout(() => setUpdatedId(undefined), 900);
    return () => window.clearTimeout(timer);
  }, [updatedId]);

  const handleCreate = async (values: Record<string, unknown>) => {
    if (saving || editor.confirming || !createModalVisible) return;
    setSaving(true);
    try {
      const { data } = await createPipeline(pipelinePayload(values));
      if (data?.source !== 'database') {
        message.error('未能确认管线已保存到数据库，请检查服务后重试。');
        return;
      }
      message.success('管线创建成功');
      setCreateModalVisible(false);
      void fetchPipelines().then(applied => {
        if (applied) setUpdatedId(data?.id);
      });
    } catch {
      message.error('创建管线失败');
    } finally {
      setSaving(false);
    }
  };

  const handleRun = async (id: number) => {
    try {
      await runPipeline(id);
      message.success('已记录模拟运行');
      if (await fetchPipelines()) setUpdatedId(id);
    } catch {
      message.error('运行管线失败');
    }
  };

  const handleViewDetail = async (record: Pipeline) => {
    const request = ++detailRequest.current;
    setSelectedPipeline(record);
    setDetailModalVisible(true);
    setHistory(undefined);
    try {
      const res = await listPipelineRuns(record.id);
      if (request === detailRequest.current) setHistory(readRows<PipelineRun>(res.data));
    } catch {
      if (request === detailRequest.current) setHistory(null);
    }
  };

  const pipelines = rows ?? [];
  const activeCount = pipelines.filter((p) => p.status === 'active').length;
  const runningCount = pipelines.filter((p) => p.status === 'running').length;
  const errorCount = pipelines.filter((p) => p.status === 'error').length;

  const pipelineColumns = [
    { title: 'ID', dataIndex: 'id', key: 'id', width: 50 },
    {
      title: '管线名称',
      dataIndex: 'name',
      key: 'name',
      width: 180,
      render: (text: string) => <Text strong>{text}</Text>,
    },
    {
      title: '描述',
      dataIndex: 'description',
      key: 'description',
      ellipsis: true,
      render: (text: string) => text || '—',
    },
    {
      title: '调度',
      dataIndex: 'schedule',
      key: 'schedule',
      width: 120,
      render: (schedule: string) => {
        const opt = SCHEDULE_OPTIONS.find((o) => o.value === schedule);
        return <Tag>{opt?.label ?? schedule ?? '手动'}</Tag>;
      },
    },
    {
      title: '步骤数',
      key: 'step_count',
      width: 80,
      render: (_: unknown, record: Pipeline) => record.steps?.length ?? '—',
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 100,
      render: (status: string) => {
        const cfg = STATUS_CONFIG[status] ?? STATUS_CONFIG.inactive;
        return (
          <Tag color={cfg.color} icon={cfg.icon}>
            {cfg.text}
          </Tag>
        );
      },
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 170,
      render: (text: string) => formatServerDateTime(text),
    },
    {
      title: '操作',
      key: 'actions',
      width: 200,
      render: (_: unknown, record: Pipeline) => (
        <Space size="small">
          <Popconfirm
            title="确定要运行此管线吗？"
            onConfirm={() => handleRun(record.id)}
            okText="运行"
            cancelText="取消"
          >
            <Button type="link" size="small" icon={<PlayCircleOutlined />} disabled={record.status === 'running'}>
              运行
            </Button>
          </Popconfirm>
          <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => handleViewDetail(record)}>
            详情
          </Button>
        </Space>
      ),
    },
  ];

  const runColumns = [
    { title: '运行 ID', dataIndex: 'id', key: 'id', width: 70 },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 90,
      render: (status: string) => {
        const cfg = RUN_STATUS_CONFIG[status] ?? RUN_STATUS_CONFIG.pending;
        return <Tag color={cfg.color}>{cfg.text}</Tag>;
      },
    },
    {
      title: '开始时间',
      dataIndex: 'started_at',
      key: 'started_at',
      width: 160,
      render: (text: string) => formatServerDateTime(text),
    },
    {
      title: '结束时间',
      dataIndex: 'finished_at',
      key: 'finished_at',
      width: 160,
      render: (text: string | null) => formatServerDateTime(text),
    },
    {
      title: '耗时',
      dataIndex: 'duration_seconds',
      key: 'duration_seconds',
      width: 90,
      render: (val: number | null) => {
        if (val == null) return '-';
        if (val < 60) return `${val}s`;
        const min = Math.floor(val / 60);
        const sec = val % 60;
        return `${min}m ${sec}s`;
      },
    },
    {
      title: '处理记录',
      dataIndex: 'records_processed',
      key: 'records_processed',
      width: 90,
      render: (val: number) => val?.toLocaleString() ?? 0,
    },
    {
      title: '错误信息',
      dataIndex: 'error_message',
      key: 'error_message',
      ellipsis: true,
      render: (text: string | null) =>
        text ? <Text type="danger" style={{ fontSize: 12 }}>{text}</Text> : '-',
    },
  ];

  return (
    <div className="pipeline-page">
      <Alert type="info" showIcon message="当前为模拟运行，运行记录不代表源数据已同步。" style={{ marginBottom: 16 }} />
      {/* Stats */}
      <Row className="page-summary-metrics" gutter={[16,16]} style={{ marginBottom: 16, marginInline: 0 }}>
        <Col xs={12} md={6}>
          <Card className="hierarchy-kpi-primary">
            <Statistic title="管线总数" value={rows?.length ?? '—'} prefix={<BranchesOutlined />} />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card>
            <Statistic
              title="活跃管线"
              value={rows ? activeCount : '—'}
              valueStyle={{ color: 'var(--mf-success)' }}
              prefix={<CheckCircleOutlined />}
            />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card>
            <Statistic
              title="运行中"
              value={rows ? runningCount : '—'}
              valueStyle={{ color: 'var(--mf-primary)' }}
              prefix={<SyncOutlined spin={runningCount > 0} />}
            />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card>
            <Statistic
              title="异常"
              value={rows ? errorCount : '—'}
              valueStyle={{ color: errorCount > 0 ? 'var(--mf-danger)' : 'var(--mf-muted)' }}
              prefix={<CloseCircleOutlined />}
            />
          </Card>
        </Col>
      </Row>

      {/* Pipeline Table */}
      <Card
        title="管线列表"
        extra={
          <Space>
            <RefreshButton busy={loading} onRefresh={fetchPipelines} iconOnly={screens.xs} />
            <Button type="primary" icon={<PlusOutlined />} onClick={() => {
              changes.capture({});
              setCreateModalVisible(true);
            }}>
              新建管线
            </Button>
          </Space>
        }
      >
        {listError && rows && <Alert type="warning" showIcon message="刷新失败，仍显示上次读取的管线。"
          action={<Button size="small" onClick={() => void fetchPipelines()}>重试</Button>} />}
        <Table<Pipeline>
          rowKey="id"
          rowClassName={record => record.id === updatedId ? 'mf-row-updated' : ''}
          scroll={{ x: 1020 }}
          columns={pipelineColumns}
          dataSource={pipelines}
          locale={{ emptyText: !rows && loading
            ? <div role="status" aria-label="正在读取管线列表"><Skeleton active={!reduced} title={false} paragraph={{ rows: 3 }} /></div>
            : !rows && listError
              ? <StateBlock kind="error" title="管线列表加载失败" action={<Button onClick={() => void fetchPipelines()}>重试</Button>} />
              : <StateBlock kind="empty" title="暂无管线" /> }}
          pagination={rows ? { current: page, onChange: setPage, pageSize: 10, showSizeChanger: false, showTotal: (total) => `共 ${total} 条` } : false}
        />
      </Card>

      {/* Create Modal */}
      <Modal
        title="新建数据管线"
        centered
        open={createModalVisible}
        onCancel={editor.requestClose}
        afterOpenChange={visible => {
          if (!visible || editor.confirming || window.matchMedia('(pointer: coarse)').matches) return;
          const panel = nameInput.current?.input?.closest('form');
          if (panel && !panel.contains(document.activeElement)) nameInput.current?.focus({ preventScroll: true });
        }}
        keyboard={!saving && !editor.confirming}
        maskClosable={!saving && !editor.confirming}
        closable={!saving}
        confirmLoading={saving}
        cancelButtonProps={{ disabled: saving }}
        onOk={() => form.submit()}
        okText="创建"
        destroyOnHidden
        width={620}
      >
        <Form form={form} layout="vertical" disabled={saving} clearOnDestroy onFinish={handleCreate}
          scrollToFirstError={{ focus: true }} onValuesChange={(_, values) => changes.track(values)}>
          <Form.Item name="name" label="管线名称" rules={[{ required: true, message: '请输入管线名称' }]}>
            <Input ref={nameInput} placeholder="例如：MES 数据同步管线" />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <TextArea rows={2} placeholder="管线用途说明" />
          </Form.Item>
          <Row gutter={16}>
            <Col span={12}>
              <Form.Item name="source_type" label="数据源类型" rules={[{ required: true }]}>
                <Select placeholder="选择类型">
                  <Option value="mysql">MySQL</Option>
                  <Option value="postgresql">PostgreSQL</Option>
                  <Option value="mongodb">MongoDB</Option>
                  <Option value="api">REST API</Option>
                  <Option value="csv">CSV</Option>
                  <Option value="opcua">OPC UA</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item name="source_id" label="数据源 ID" rules={[{ required: true }]}>
                <Input type="number" placeholder="关联的数据源 ID" />
              </Form.Item>
            </Col>
          </Row>
          <Row gutter={16}>
            <Col span={12}>
              <Form.Item name="target_type" label="目标类型">
                <Select placeholder="选择目标类型">
                  <Option value="ontology">本体实例</Option>
                  <Option value="graph">图数据库</Option>
                  <Option value="data_warehouse">数据仓库</Option>
                  <Option value="elasticsearch">搜索引擎</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item name="target_id" label="目标 ID">
                <Input type="number" placeholder="目标资源 ID" />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item name="schedule" label="调度策略">
            <Select placeholder="选择调度频率">
              {SCHEDULE_OPTIONS.map((opt) => (
                <Option key={opt.value} value={opt.value}>
                  {opt.label}
                </Option>
              ))}
            </Select>
          </Form.Item>
          <Form.Item name="steps" label="处理步骤">
            <Select mode="multiple" placeholder="选择处理步骤（按顺序）">
              {STEP_TYPES.map((st) => (
                <Option key={st.value} value={st.value}>
                  {st.label}
                </Option>
              ))}
            </Select>
          </Form.Item>
        </Form>
      </Modal>
      {editor.discardDialog}

      {/* Detail Modal */}
      <Modal
        title={`管线详情 - ${selectedPipeline?.name ?? ''}`}
        open={detailModalVisible}
        onCancel={() => {
          detailRequest.current++;
          setDetailModalVisible(false);
        }}
        afterClose={() => {
          setSelectedPipeline(null);
          setHistory(undefined);
        }}
        destroyOnHidden
        footer={null}
        width={900}
      >
        {selectedPipeline && (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Descriptions bordered size="small" column={screens.xs ? 1 : 2}>
              <Descriptions.Item label="ID">{selectedPipeline.id}</Descriptions.Item>
              <Descriptions.Item label="名称">{selectedPipeline.name}</Descriptions.Item>
              <Descriptions.Item label="描述" span={screens.xs ? 1 : 2}>
                {selectedPipeline.description ?? '-'}
              </Descriptions.Item>
              <Descriptions.Item label="数据源类型">{selectedPipeline.source_type ?? '—'}</Descriptions.Item>
              <Descriptions.Item label="数据源 ID">{selectedPipeline.source_id ?? '—'}</Descriptions.Item>
              <Descriptions.Item label="目标类型">{selectedPipeline.target_type ?? '—'}</Descriptions.Item>
              <Descriptions.Item label="目标 ID">{selectedPipeline.target_id ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="调度">
                {SCHEDULE_OPTIONS.find((o) => o.value === selectedPipeline.schedule)?.label ?? selectedPipeline.schedule ?? '手动'}
              </Descriptions.Item>
              <Descriptions.Item label="状态">
                <Tag color={STATUS_CONFIG[selectedPipeline.status]?.color ?? 'default'}>
                  {STATUS_CONFIG[selectedPipeline.status]?.text ?? selectedPipeline.status}
                </Tag>
              </Descriptions.Item>
            </Descriptions>

            {selectedPipeline.steps && selectedPipeline.steps.length > 0 && (
              <>
                <Title level={5}>处理步骤</Title>
                <Steps
                  size="small"
                  items={selectedPipeline.steps.map((step, i) => ({
                    title: step.name,
                    description: step.type,
                    status: 'finish' as const,
                  }))}
                />
              </>
            )}

            <Title level={5}>执行历史</Title>
            <Table<PipelineRun>
              key={selectedPipeline.id}
              size="small"
              rowKey="id"
              scroll={{ x: 820 }}
              columns={runColumns}
              dataSource={history ?? []}
              locale={{ emptyText: history === undefined
                ? <div role="status" aria-label="正在读取执行历史"><Skeleton active={!reduced} title={false} paragraph={{ rows: 2 }} /></div>
                : history === null
                  ? <StateBlock kind="error" title="执行历史加载失败" action={<Button onClick={() => void handleViewDetail(selectedPipeline)}>重试</Button>} />
                  : <StateBlock kind="empty" title="暂无执行记录" /> }}
              pagination={history ? { pageSize: 5, showTotal: (total) => `共 ${total} 次` } : false}
            />
          </Space>
        )}
      </Modal>
    </div>
  );
}
