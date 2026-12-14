import SettingsTabs from '@/components/SettingsTabs';
import RefreshButton from '@/components/RefreshButton';
import ShortFormDrawer from '@/components/ShortFormDrawer';
import { StateBlock } from '@/components/StateBlock';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useFormChanges } from '@/hooks/useDiscardChanges';
import { useListMemory } from '@/hooks/useListMemory';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { canKeepPreviousResult } from '@/utils/refresh';
import {
  ApartmentOutlined,
  DatabaseOutlined,
  PlusOutlined,
  ProfileOutlined,
  TagsOutlined,
} from '@/components/Icon/ant';
import { Alert, Button, Card, Col, Empty, Form, Grid, Input, Row, Segmented, Select, Space, Table, Tag, Typography, message } from 'antd';
import { getReferenceData, saveReferenceData } from '@/services/api';

type DictionaryItem = {
  id: string;
  dictCode: string;
  dictName: string;
  scope: string;
  owner: string;
  options: Array<{ label: string; value: string; enabled: boolean }>;
};

type MasterDataType = {
  id: string;
  name: string;
  code: string;
  owner: string;
  description: string;
  fields: Array<{ name: string; label: string; type: string; role: string }>;
  records: Array<Record<string, string>>;
};

type ReferenceData = { dictionaries: DictionaryItem[]; masterData: MasterDataType[] };

function splitOptions(value: unknown) {
  return String(value || '')
    .split(/[、,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
    .map((item) => ({ label: item, value: item, enabled: true }));
}

export default function ReferenceDataManagement() {
  const screens = Grid.useBreakpoint();
  const [mode, setMode] = useListMemory<'dictionary' | 'master'>('reference-mode', 'dictionary');
  const [data, setData] = useState<ReferenceData>();
  const { dictionaries = [], masterData = [] } = data ?? {};
  const [selectedMasterId, setSelectedMasterId] = useListMemory<string | undefined>('reference-master', undefined);
  const [masterTab, setMasterTab] = useListMemory('reference-tab', 'fields');
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const request = useRef(0);
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm();
  const changes = useFormChanges();
  const [updatedId, setUpdatedId] = useState<string>();
  const canCreate = !!data && !loading && !loadError && !saving;
  const openForm = () => {
    changes.capture({});
    setOpen(true);
  };

  const selectedMaster = masterData.find((item) => item.id === selectedMasterId) || masterData[0];
  const recordColumns = useMemo(() => selectedMaster?.fields.map((field) => ({
    title: field.label,
    dataIndex: field.name,
    key: field.name,
  })) || [], [selectedMaster]);

  const loadReferenceData = async () => {
    const id = ++request.current;
    setLoading(true);
    setLoadError(false);
    try {
      const response = await getReferenceData();
      if (id !== request.current) return false;
      const next: ReferenceData = response.data?.data;
      // Saving replaces the full collection. Never create from a partial or failed read.
      if (response.data?.source === 'unavailable' || !Array.isArray(next?.dictionaries) || !Array.isArray(next?.masterData)) {
        throw new Error('参考数据不完整');
      }
      setData(next);
      setSelectedMasterId((prev) => (
        next.masterData.some((item) => item.id === prev)
          ? prev
          : next.masterData[0]?.id
      ));
      return true;
    } catch (error) {
      if (id !== request.current) return false;
      if (!canKeepPreviousResult(error)) setData(undefined);
      setLoadError(true);
      return false;
    } finally {
      if (id === request.current) setLoading(false);
    }
  };

  useRequestEffect(() => {
    void loadReferenceData();
    return () => { request.current++; };
  }, []);

  useEffect(() => {
    if (!updatedId) return;
    const timer = window.setTimeout(() => setUpdatedId(undefined), 900);
    return () => window.clearTimeout(timer);
  }, [updatedId]);

  const addEntry = async (values: Record<string, string>) => {
    if (!canCreate || !open) return;
    const id = String(Date.now());
    const owner = values.owner || '系统管理';
    const next: ReferenceData = mode === 'dictionary' ? {
      dictionaries: [...dictionaries, {
        id, dictCode: values.dictCode, dictName: values.dictName,
        scope: values.scope || '通用', owner, options: splitOptions(values.options),
      }],
      masterData,
    } : {
      dictionaries,
      masterData: [...masterData, {
        id, name: values.name, code: values.code, owner,
        description: values.description || '', fields: [], records: [],
      }],
    };
    setSaving(true);
    try {
      const response = await saveReferenceData(next);
      if (response.data?.source === 'unavailable') throw new Error('保存失败');
      setData(next);
      if (mode === 'master') {
        setSelectedMasterId(id);
        setMasterTab('fields');
      } else setUpdatedId(id);
      setOpen(false);
      message.success('参考数据已保存到数据库');
    } catch (error: any) {
      const detail = error?.response?.data?.detail;
      message.error(typeof detail === 'string' ? detail : '保存失败，请检查填写内容后重试。');
    } finally {
      setSaving(false);
    }
  };

  const dictionaryColumns = [
    { title: '字典名称', dataIndex: 'dictName', width: 160 },
    { title: '字典编码', dataIndex: 'dictCode', width: 180 },
    { title: '适用范围', dataIndex: 'scope', width: 140 },
    { title: '维护方', dataIndex: 'owner', width: 140 },
    {
      title: '选项',
      dataIndex: 'options',
      render: (options: DictionaryItem['options']) => (
        <Space wrap size={[4, 4]}>
          {(options || []).map((item) => <Tag key={item.value} color={item.enabled ? 'blue' : 'default'}>{item.label}</Tag>)}
        </Space>
      ),
    },
  ];

  const fieldColumns = [
    { title: '字段名称', dataIndex: 'label', width: 140 },
    { title: '字段编码', dataIndex: 'name', width: 160 },
    { title: '字段类型', dataIndex: 'type', width: 120 },
    { title: '引用角色', dataIndex: 'role', render: (value: string) => <Tag color="cyan">{value}</Tag> },
  ];

  return (
    <div style={{ display: 'grid', gap: 16, gridTemplateColumns: 'minmax(0, 1fr)' }}>
      <Card>
        <Row align="middle" justify="space-between" gutter={[8, 8]}>
          <Col>
            <Segmented
              value={mode}
              disabled={open}
              onChange={(value) => setMode(value as 'dictionary' | 'master')}
              options={[
                { label: '数据字典', value: 'dictionary', icon: <TagsOutlined /> },
                { label: '基础档案', value: 'master', icon: <ProfileOutlined /> },
              ]}
            />
          </Col>
          <Col><RefreshButton iconOnly busy={loading} disabled={open || saving} onRefresh={loadReferenceData} /></Col>
        </Row>
      </Card>

      {loadError && data && <Alert type="warning" showIcon message="刷新失败，仍显示上次读取的数据。请刷新成功后再新建。"
        action={<Button size="small" onClick={() => void loadReferenceData()}>重试</Button>} />}
      {!data ? (
        <Card loading={loading}>
          {loadError && <StateBlock kind="error" title="参考数据加载失败"
            action={<Button onClick={() => void loadReferenceData()}>重试</Button>} />}
        </Card>
      ) : mode === 'dictionary' ? (
        <Card
          title={<Space><TagsOutlined />数据字典</Space>}
          extra={<Button type="primary" icon={<PlusOutlined />} disabled={!canCreate} onClick={openForm}>新建字典</Button>}
        >
          <Table<DictionaryItem>
            rowKey="id"
            rowClassName={record => record.id === updatedId ? 'mf-row-updated' : ''}
            scroll={{ x: 800 }}
            columns={dictionaryColumns}
            dataSource={dictionaries}
            pagination={false}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="数据库中暂无数据字典" /> }}
          />
        </Card>
      ) : (
        <Row gutter={[16, 16]}>
          <Col xs={24} lg={7}>
            <Card title={<Space><DatabaseOutlined />档案类型</Space>} extra={<Button type="primary" icon={<PlusOutlined />} disabled={!canCreate} onClick={openForm}>新建</Button>}>
              {!masterData.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="数据库中暂无基础档案" />
              : screens.lg === false ? (
                <Select aria-label="选择档案类型" showSearch optionFilterProp="label" style={{ width: '100%' }}
                  value={selectedMasterId} onChange={setSelectedMasterId}
                  options={masterData.map(item => ({ label: item.name, value: item.id }))} />
              ) : (
                <Space direction="vertical" style={{ width: '100%' }}>
                  {masterData.map((item) => (
                    <Button
                      key={item.id}
                      block
                      type={item.id === selectedMasterId ? 'primary' : 'default'}
                      icon={item.id === selectedMasterId ? <ApartmentOutlined /> : <DatabaseOutlined />}
                      onClick={() => setSelectedMasterId(item.id)}
                      style={{ justifyContent: 'flex-start' }}
                    >
                      {item.name}
                    </Button>
                  ))}
                </Space>
              )}
            </Card>
          </Col>
          <Col xs={24} lg={17}>
            <Card
              title={selectedMaster?.name || '基础档案'}
              extra={selectedMaster?.code ? <Tag color="blue">{selectedMaster.code}</Tag> : null}
            >
              {selectedMaster ? (
                <>
                  <Typography.Paragraph type="secondary">{selectedMaster.description}</Typography.Paragraph>
                  <SettingsTabs
                    activeKey={masterTab}
                    onChange={setMasterTab}
                    items={[
                      {
                        key: 'fields',
                        label: '字段定义',
                        children: <Table rowKey="name" scroll={{ x: 560 }} columns={fieldColumns} dataSource={selectedMaster.fields || []} pagination={false} />,
                      },
                      {
                        key: 'records',
                        label: '档案数据',
                        children: <Table rowKey={(row) => Object.values(row).join('-')} scroll={{ x: 'max-content' }} columns={recordColumns} dataSource={selectedMaster.records || []} pagination={false} />,
                      },
                      {
                        key: 'usage',
                        label: '表单引用',
                        children: (
                          <Space direction="vertical">
                            <Typography.Text>引用对象：{selectedMaster.name}</Typography.Text>
                            <Typography.Text>引用编码：{selectedMaster.code}</Typography.Text>
                            <Typography.Text type="secondary">字段和记录来自数据库保存的档案配置。</Typography.Text>
                          </Space>
                        ),
                      },
                    ]}
                  />
                </>
              ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="请选择或创建基础档案" />}
            </Card>
          </Col>
        </Row>
      )}

      <ShortFormDrawer title={mode === 'dictionary' ? '新建数据字典' : '新建基础档案类型'}
        open={open} dirty={changes.dirty} busy={saving} onClose={() => setOpen(false)} onSubmit={() => form.submit()}>
        <Form layout="vertical" form={form} disabled={saving} onFinish={addEntry} clearOnDestroy
          scrollToFirstError={{ focus: true }} onValuesChange={(_, values) => changes.track(values)}>
          {mode === 'dictionary' ? <>
            <Form.Item label="字典名称" name="dictName" rules={[{ required: true, message: '请输入字典名称' }]}>
              <Input placeholder="例如：告警等级" />
            </Form.Item>
            <Form.Item label="字典编码" name="dictCode" rules={[{ required: true, message: '请输入字典编码' }]}>
              <Input placeholder="例如：alert_level" />
            </Form.Item>
            <Form.Item label="适用范围" name="scope">
              <Input placeholder="例如：告警中心 / 通用" />
            </Form.Item>
            <Form.Item label="维护方" name="owner">
              <Input placeholder="例如：系统管理" />
            </Form.Item>
            <Form.Item label="选项值" name="options" rules={[{ required: true, message: '请输入选项' }]}>
              <Input.TextArea rows={3} placeholder="用顿号、逗号或换行分隔，例如：严重、一般、提醒" />
            </Form.Item>
          </> : <>
            <Form.Item label="档案名称" name="name" rules={[{ required: true, message: '请输入档案名称' }]}>
              <Input placeholder="例如：设备档案" />
            </Form.Item>
            <Form.Item label="档案编码" name="code" rules={[{ required: true, message: '请输入档案编码' }]}>
              <Input placeholder="例如：equipment_master" />
            </Form.Item>
            <Form.Item label="维护方" name="owner">
              <Input placeholder="例如：设备管理" />
            </Form.Item>
            <Form.Item label="说明" name="description">
              <Input.TextArea rows={3} placeholder="说明这个档案给哪些表单复用" />
            </Form.Item>
          </>}
        </Form>
      </ShortFormDrawer>
    </div>
  );
}
