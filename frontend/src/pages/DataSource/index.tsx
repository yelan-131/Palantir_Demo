import React, { useState, useCallback, useEffect, useRef } from 'react';
import { useListMemory } from '@/hooks/useListMemory';
import { useFormChanges } from '@/hooks/useDiscardChanges';
import { canKeepPreviousResult } from '@/utils/refresh';
import RefreshButton from '@/components/RefreshButton';
import PageLoader from '@/components/PageLoader';
import { useSourcePreview } from './useSourcePreview';
import { useConnectionDialog } from './useConnectionDialog';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import {
  Alert,
  Card,
  Dropdown,
  Empty,
  Skeleton,
  Table,
  Button,
  Modal,
  Form,
  Input,
  Select,
  Tag,
  Space,
  Row,
  Col,
  Typography,
  Statistic,
  message,
  Popconfirm,
  Tabs,
  Switch,
} from 'antd';
import {
  PlusOutlined,
  LinkOutlined,
  SyncOutlined,
  EyeOutlined,
  DeleteOutlined,
  DatabaseOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  LoadingOutlined,
} from '@/components/Icon/ant';
import {
  listDataSources,
  createDataSource,
  updateDataSource,
  getDataSource,
  deleteDataSource,
  testConnection,
} from '@/services/api';
import { useNavigate } from 'react-router-dom';
import { useAuthStore } from '@/stores/authStore';
import ConnectionWizard, { type ConnectionEdit } from './ConnectionWizard';
import MappedFormSyncDialog from './MappedFormSyncDialog';
import { formatServerDateTime } from '@/utils/dateTime';

const { Option } = Select;
const PAGE_SIZE = 10;

interface DataSource {
  id: number;
  name: string;
  type: string;
  host: string;
  port: number;
  database: string;
  status: string;
  last_record_sync?: string | null;
  created_at: string;
  description: string;
}

const STATUS_MAP: Record<string, { color: string; text: string; icon: React.ReactNode }> = {
  connected: { color: 'success', text: '已连接', icon: <CheckCircleOutlined /> },
  disconnected: { color: 'error', text: '已断开', icon: <CloseCircleOutlined /> },
  syncing: { color: 'processing', text: '同步中', icon: <LoadingOutlined /> },
  error: { color: 'warning', text: '异常', icon: <CloseCircleOutlined /> },
  idle: { color: 'default', text: '空闲', icon: <DatabaseOutlined /> },
};

const DS_TYPES = [
  { value: 'mysql', label: 'MySQL' },
  { value: 'postgresql', label: 'PostgreSQL' },
  { value: 'oracle', label: 'Oracle' },
  { value: 'sqlserver', label: 'SQL Server' },
  { value: 'mongodb', label: 'MongoDB' },
  { value: 'redis', label: 'Redis' },
  { value: 'kafka', label: 'Kafka' },
  { value: 'mqtt', label: 'MQTT' },
  { value: 'opcua', label: 'OPC UA' },
  { value: 'modbus', label: 'Modbus' },
  { value: 'csv', label: 'CSV 文件' },
  { value: 'api', label: 'REST API' },
];

export default function DataSourcePage() {
  const navigate = useNavigate();
  const isAdmin = Boolean(useAuthStore(state => state.user?.is_admin));
  const [dataSources, setDataSources] = useState<DataSource[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [currentPage, setPage] = useListMemory('connections-page', 1);
  const [testingIds, setTestingIds] = useState<Set<number>>(new Set());
  const [editor, setEditor] = useState<{ wizard: boolean; source?: ConnectionEdit }>();
  const [syncSource, setSyncSource] = useState<DataSource>();
  const [highlight, setHighlight] = useState<number>();
  const { preview, show, close, afterClose } = useSourcePreview();
  const request = useRef(0);
  const editRequest = useRef(0);

  const fetchDataSources = useCallback(async (updatedId?: number) => {
    const revision = ++request.current;
    setLoading(true);
    try {
      const { data } = await listDataSources();
      if (revision !== request.current) return false;
      const rows = Array.isArray(data) ? data : data?.data ?? data?.items;
      if (!Array.isArray(rows)) throw new Error('连接列表格式无效');
      const items: DataSource[] = rows.map((item: any) => ({
        ...item,
        type: ['api', 'rest_api'].includes(item.source_type || item.type) ? 'api' : item.source_type || item.type,
        host: item.connection_address || item.host || '—',
      }));
      setDataSources(items);
      setPage(page => Math.min(page, Math.max(1, Math.ceil(items.length / PAGE_SIZE))));
      setHighlight(updatedId);
      setLoadFailed(false);
      return true;
    } catch (cause) {
      if (revision !== request.current) return false;
      if (!canKeepPreviousResult(cause)) setDataSources([]);
      setLoadFailed(true);
      return false;
    } finally {
      if (revision === request.current) setLoading(false);
    }
  }, [setPage]);

  useRequestEffect(() => {
    void fetchDataSources();
    return () => {
      request.current++;
      editRequest.current++;
    };
  }, [fetchDataSources]);

  useEffect(() => {
    if (highlight == null) return;
    const timeout = window.setTimeout(() => setHighlight(undefined), 900);
    return () => window.clearTimeout(timeout);
  }, [highlight]);

  const openEditor = async (wizard: boolean, record?: DataSource) => {
    const revision = ++editRequest.current;
    if (!record) {
      setEditor({ wizard });
      return;
    }
    try {
      const { data } = await getDataSource(record.id);
      if (revision !== editRequest.current) return;
      // Never let create-mode defaults stand in for a missing or unrelated detail.
      if (data?.source === 'fallback' || data?.id !== record.id || typeof data?.connection_config !== 'string') throw new Error();
      const config = JSON.parse(data.connection_config);
      if (!config || typeof config !== 'object' || Array.isArray(config)) throw new Error();
      const required = wizard
        ? [config.host, config.database, config.username]
        : [config.url || config.endpoint || config.base_url];
      if (required.some(value => typeof value !== 'string' || !value.trim())) throw new Error();
      setEditor({ wizard, source: { id: record.id, name: data.name || record.name, config, schedule: data.schedule } });
    } catch {
      if (revision === editRequest.current) message.error('数据源配置加载失败');
    }
  };

  const handleDelete = async (id: number) => {
    try {
      await deleteDataSource(id);
      message.success('已删除');
      fetchDataSources();
    } catch {
      message.error('删除失败');
    }
  };

  const handleTestConnection = async (id: number) => {
    setTestingIds((prev) => new Set(prev).add(id));
    try {
      const res = await testConnection(id);
      const success = res.data?.success ?? res.data?.connected;
      if (success) {
        void fetchDataSources(id);
        message.success('连接测试成功');
      } else {
        message.error(`连接失败: ${res.data?.error ?? '未知错误'}`);
      }
    } catch {
      message.error('连接测试请求失败');
    } finally {
      setTestingIds((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  };

  const connectedCount = dataSources.filter((ds) => ds.status === 'connected').length;
  const syncingCount = dataSources.filter((ds) => ds.status === 'syncing').length;
  const errorCount = dataSources.filter((ds) => ds.status === 'error').length;

  const columns = [
    {
      title: 'ID',
      dataIndex: 'id',
      key: 'id',
      width: 60,
    },
    {
      title: '名称',
      dataIndex: 'name',
      key: 'name',
      render: (text: string) => <Typography.Text strong>{text}</Typography.Text>,
    },
    {
      title: '类型',
      dataIndex: 'type',
      key: 'type',
      width: 120,
      render: (type: string) => {
        const dsType = DS_TYPES.find((t) => t.value === type);
        return <Tag>{dsType?.label ?? type}</Tag>;
      },
    },
    {
      title: '连接地址',
      key: 'connection',
      width: 240,
      render: (_: unknown, record: DataSource) =>
        `${record.host}${record.port ? ':' + record.port : ''}${record.database ? '/' + record.database : ''}`,
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 120,
      render: (status: string) => {
        const cfg = STATUS_MAP[status] ?? STATUS_MAP.idle;
        return (
          <Tag color={cfg.color} icon={cfg.icon}>
            {cfg.text}
          </Tag>
        );
      },
    },
    {
      title: '最近入表',
      dataIndex: 'last_record_sync',
      key: 'last_record_sync',
      width: 180,
      render: (text: string | null) => formatServerDateTime(text),
    },
    {
      title: '操作',
      key: 'actions',
      width: 365,
      render: (_: unknown, record: DataSource) => (
        <Space size="small" wrap>
          {isAdmin && ['postgresql', 'api'].includes(record.type) && (
            <Button type="link" size="small" onClick={() => void openEditor(record.type === 'postgresql', record)}>编辑</Button>
          )}
          <Button
            type="link"
            size="small"
            icon={<LinkOutlined />}
            loading={testingIds.has(record.id)}
            onClick={() => handleTestConnection(record.id)}
          >
            测试
          </Button>
          {isAdmin && record.type === 'postgresql' && (
            <Button type="link" size="small" icon={<SyncOutlined />} onClick={() => { editRequest.current++; setSyncSource(record); }}>
              同步绑定
            </Button>
          )}
          <Button
            type="link"
            size="small"
            icon={<SyncOutlined />}
            disabled={record.type==='api'}
            title={record.type==='api'?'只读 API 按需读取，无需同步':undefined}
            onClick={() => navigate('/data-center/assets?view=pipelines')}
          >
            同步任务
          </Button>
          <Button
            type="link"
            size="small"
            icon={<EyeOutlined />}
            onClick={() => { editRequest.current++; void show(record); }}
          >
            预览
          </Button>
          <Popconfirm
            title="确定要删除此数据源吗？"
            onConfirm={() => handleDelete(record.id)}
            okText="确定"
            cancelText="取消"
          >
            <Button type="link" size="small" danger icon={<DeleteOutlined />}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  const openCreate = () => void openEditor(false);

  const createButton = isAdmin ? (
    <Dropdown.Button
      type="primary"
      onClick={() => void openEditor(true)}
      menu={{ items: [{ key: 'other', label: '其他数据源' }], onClick: openCreate }}
    >
      新建 PostgreSQL 连接
    </Dropdown.Button>
  ) : <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>新建数据源</Button>;

  return (
    <div className="data-source-page">
      {editor && (editor.wizard && isAdmin
        ? <ConnectionWizard source={editor.source} onSaved={fetchDataSources} onClose={() => setEditor(undefined)} />
        : <SourceEditor source={editor.source} onSaved={fetchDataSources} onClose={() => setEditor(undefined)} />
      )}
      {isAdmin && syncSource && (
        <MappedFormSyncDialog
          sourceId={syncSource.id}
          sourceName={syncSource.name}
          onClose={() => setSyncSource(undefined)}
          onSynced={() => void fetchDataSources(syncSource.id)}
        />
      )}
      {loadFailed && <Alert type="error" showIcon
        message={dataSources.length ? '刷新失败，已保留上次读取的数据' : '无法读取数据源'}
        action={<Button size="small" loading={loading} onClick={() => void fetchDataSources()}>重试</Button>} />}
      {dataSources.length === 0 ? (
        loading && !loadFailed ? <PageLoader /> : !loadFailed && <section className="data-center-empty">
          <h3>还没有数据源</h3>
          <p>连接数据库或 API 后，可以查看来源数据并配置同步。</p>
          {createButton}
        </section>
      ) : <>
      <Row className="page-summary-metrics" gutter={[16, 16]} style={{ marginBottom: 16, marginInline: 0 }}>
        <Col xs={12} md={6}>
          <Card className="hierarchy-kpi-primary">
            <Statistic title="数据源总数" value={dataSources.length} prefix={<DatabaseOutlined />} />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card>
            <Statistic
              title="已连接"
              value={connectedCount}
              valueStyle={{ color: 'var(--mf-success)' }}
              prefix={<CheckCircleOutlined />}
            />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card>
            <Statistic
              title="同步中"
              value={syncingCount}
              valueStyle={{ color: 'var(--mf-primary)' }}
              prefix={<SyncOutlined spin={syncingCount > 0} />}
            />
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card>
            <Statistic
              title="异常"
              value={errorCount}
              valueStyle={{ color: errorCount > 0 ? 'var(--mf-danger)' : 'var(--mf-muted)' }}
              prefix={<CloseCircleOutlined />}
            />
          </Card>
        </Col>
      </Row>

      <Card
        title="数据源列表"
        extra={
          <Space>
            <RefreshButton busy={loading} onRefresh={() => fetchDataSources()} />
            {createButton}
          </Space>
        }
      >
        <Table
          rowKey="id"
          scroll={{ x: 1180 }}
          columns={columns}
          dataSource={dataSources}
          rowClassName={record => record.id === highlight ? 'mf-row-updated' : ''}
          locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={loadFailed ? '暂时无法读取数据源' : '还没有数据源'}>
            {!loadFailed && isAdmin && <Typography.Text type="secondary">点击右上方“新建数据源”，连接业务数据。</Typography.Text>}
          </Empty> }}
          pagination={{ current: currentPage, onChange: page => setPage(page), pageSize: PAGE_SIZE, showTotal: (total) => `共 ${total} 条` }}
        />
      </Card>
      </>}

      <Modal centered
        title={`数据预览 - ${preview?.name ?? ''}`}
        open={Boolean(preview?.open)}
        onCancel={close}
        afterClose={afterClose}
        footer={null}
        width={900}
      >
        {preview?.status === 'loading' && <div role="status" aria-busy="true">
          <span>正在读取预览数据…</span>
          <Skeleton title={false} paragraph={{ rows: 5 }} />
        </div>}
        {preview?.status === 'failed' && <Alert showIcon type="error" message="预览数据加载失败"
          action={<Button size="small" onClick={() => void show(preview)}>重试</Button>} />}
        {preview?.status === 'ready' && <Tabs
          items={[
            {
              key: 'table',
              label: '表格视图',
              children: (
                <Table
                  size="small"
                  scroll={{ x: 'max-content' }}
                  columns={preview.columns.map((col) => ({
                    title: col,
                    dataIndex: col,
                    key: col,
                    ellipsis: true,
                    width: 150,
                    render: (value: unknown) => value == null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value),
                  }))}
                  dataSource={preview.rows.map((row, i) => ({ ...row, _key: i }))}
                  rowKey="_key"
                  pagination={{ pageSize: 10 }}
                />
              ),
            },
            {
              key: 'json',
              label: 'JSON 视图',
              children: (
                <pre style={{ maxHeight: 500, overflow: 'auto', background: 'var(--mf-panel-soft)', padding: 12, borderRadius: 6 }}>
                  {JSON.stringify(preview.rows, null, 2)}
                </pre>
              ),
            },
          ]}
        />}
      </Modal>
    </div>
  );
}

function SourceEditor({ source, onSaved, onClose }: {
  source?: ConnectionEdit;
  onSaved: (id: number) => void;
  onClose: () => void;
}) {
  const [form] = Form.useForm();
  const sourceType = Form.useWatch('type', form) ?? (source ? 'api' : undefined);
  const isAdmin = Boolean(useAuthStore(state => state.user?.is_admin));
  const [saving, setSaving] = useState(false);
  const { capture, track, dirty } = useFormChanges();
  const editingSourceId = source?.id;
  const { modalProps, close, discardDialog, confirming } = useConnectionDialog(dirty, saving, onClose);
  const [initial] = useState(() => {
    const config = source?.config;
    return source && config ? {
      name: source.name, type: 'api', url: config.url || config.endpoint || config.base_url,
      headers: JSON.stringify(config.headers || {}, null, 2), allow_private_network: config.allow_private_network === true,
    } : { allow_private_network: false };
  });
  useEffect(() => capture(initial), [capture, initial]);

  const handleCreate = async (values: Record<string, unknown>) => {
    if (saving || confirming || !modalProps.open) return;
    let headers = {};
    try {
      if (values.type === 'api') headers = JSON.parse(String(values.headers || '{}'));
    } catch {
      message.error('认证请求头必须为 JSON 对象');
      return;
    }
    const config = values.type === 'api'
      ? { url: values.url, method: 'GET', headers, allow_private_network: values.allow_private_network === true }
      : { host: values.host, port: values.port ? Number(values.port) : undefined, database: values.database, username: values.username, password: values.password };
    const payload = { name: values.name, source_type: values.type, connection_config: JSON.stringify(config) };
    setSaving(true);
    try {
      const response = editingSourceId ? await updateDataSource(editingSourceId, payload) : await createDataSource(payload);
      if (response.data?.source === 'fallback') throw new Error('未保存到数据库');
      message.success(editingSourceId ? '数据源已保存' : '数据源创建成功');
      close();
      onSaved(response.data.id);
    } catch (error: any) {
      setSaving(false);
      message.error(error?.response?.data?.detail || error?.message || '保存数据源失败');
    }
  };

  return <>
    <Modal
      {...modalProps}
      title={editingSourceId ? '编辑数据源' : '新建数据源'}
      onOk={() => form.submit()}
      confirmLoading={saving}
      cancelButtonProps={{ disabled: saving }}
      width={560}
      afterOpenChange={visible => { if (visible) form.focusField('name'); }}
    >
      <Form form={form} layout="vertical" disabled={saving} initialValues={initial}
        onValuesChange={() => track(form.getFieldsValue(true))} onFinish={handleCreate}>
        <Form.Item name="name" label="名称" rules={[{ required: true, message: '请输入数据源名称' }]}>
          <Input placeholder="例如：MES 生产数据库" />
        </Form.Item>
        <Form.Item name="type" label="类型" rules={[{ required: true, message: '请选择数据源类型' }]}>
          <Select placeholder="选择类型">
            {DS_TYPES.filter(t => !isAdmin || t.value !== 'postgresql').map((t) => (
              <Option key={t.value} value={t.value}>
                {t.label}
              </Option>
            ))}
          </Select>
        </Form.Item>
        {sourceType==='api'?<><Form.Item name="url" label="API URL" rules={[{required:true,message:'请输入只读 GET 接口 URL'}]}><Input placeholder="https://example.com/api/options"/></Form.Item><Form.Item name="headers" label="认证请求头（JSON）"><Input.TextArea rows={3} placeholder={'{"Authorization":"Bearer …"}'}/></Form.Item><Form.Item name="allow_private_network" label="允许已登记的内网接口" valuePropName="checked"><Switch/></Form.Item><Typography.Text type="secondary">只读 GET；默认阻止内网。即使允许内网，也禁止本机、云元数据地址与重定向。认证信息保存在数据源配置中。</Typography.Text></>:<>
        <Row gutter={16}>
          <Col span={16}>
            <Form.Item name="host" label="主机地址" rules={[{ required: true, message: '请输入主机地址' }]}>
              <Input placeholder="192.168.1.100" />
            </Form.Item>
          </Col>
          <Col span={8}>
            <Form.Item name="port" label="端口">
              <Input placeholder="3306" type="number" />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item name="database" label="数据库/路径">
          <Input placeholder="数据库名称或资源路径" />
        </Form.Item>
        <Row gutter={16}>
          <Col span={12}>
            <Form.Item name="username" label="用户名">
              <Input placeholder="用户名" />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="password" label="密码">
              <Input.Password placeholder="密码" />
            </Form.Item>
          </Col>
        </Row>
        </>}
        <Form.Item name="description" label="描述">
          <Input.TextArea rows={2} placeholder="数据源用途说明" />
        </Form.Item>
      </Form>
    </Modal>
    {discardDialog}
  </>;
}
