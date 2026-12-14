import { ArrowLeftOutlined, BranchesOutlined, SettingOutlined } from '@/components/Icon/ant';
import { Alert, Button, Card, Empty, Input, Select, Skeleton, Table, Tag, Typography } from 'antd';
import { useCallback, useRef, useState } from 'react';
import RefreshButton from '@/components/RefreshButton';
import { useListMemory } from '@/hooks/useListMemory';
import { canKeepPreviousResult, currentResult, type QueryResult } from '@/utils/refresh';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { Link, useSearchParams } from 'react-router-dom';
import {
  listObjectRecords, loadObjectTypes, objectRuntimeError, objectTypeId, readObjectInstance, readObjectRecord,
  type ObjectPropertySource, type ObjectRecord, type ObjectRecordDetail, type ObjectRecordPage,
  type ObjectRelationRecords, type RuntimeObjectType,
} from '../../services/objectRuntime';
import { formatServerDateTime } from '../../utils/dateTime';
import ObjectRuntimeSettings from './ObjectRuntimeSettings';
import ObjectAnalysis from './ObjectAnalysis';
import { graphRecordPath } from './analysisModel';
import './objectBrowser.css';

const PAGE_SIZE = 20;

const canBrowse = (item: RuntimeObjectType) => item.status === 'published' && (item.record_bound ?? Boolean(item.record_binding));

function findModel(models: RuntimeObjectType[], requested: string | null) {
  if (!requested) return models.find(canBrowse);
  return models.find(item => String(objectTypeId(item)) === requested) ?? models.find(item => item.code === requested);
}

function dataKey(scope: string, model: RuntimeObjectType) {
  return JSON.stringify([scope, objectTypeId(model), model.version, model.record_binding, model.record_sources, model.fields]);
}

function propertyLabel(model: RuntimeObjectType, code: string) {
  return model.fields.find(field => (field.code || field.name) === code)?.label || code;
}

function propertyValue(value: unknown) {
  if (value == null || value === '') return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function sourceLabel(source: ObjectPropertySource) {
  return [source.source_name, source.source_entity, source.source_field].filter(Boolean).join(' / ');
}

const relationEmpty: Record<ObjectRelationRecords['state'], string> = {
  matched: '暂无可查看的关联记录',
  missing: '暂无符合匹配条件的记录',
  ambiguous: '匹配到多条目标记录，请核对主键与关系配置',
  unbound: '此关系尚未完成实例配置',
  restricted: '当前账号无权查看该关系的实例',
};

export default function ObjectBrowser({ isAdmin, openModelDesign }: { isAdmin: boolean; openModelDesign: () => void }) {
  const [params, setParams] = useSearchParams();
  const catalog = useRef<RuntimeObjectType[]>();
  const controller = useRef<AbortController>();
  const [models, setModels] = useState<RuntimeObjectType[]>([]);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [lastRecord, setLastRecord] = useListMemory<{ type: number; key: string } | null>('objects-row', null);
  const [result, setResult] = useState<QueryResult<{ list?: ObjectRecordPage; record?: ObjectRecordDetail }>>();
  const [loading, setLoading] = useState(true);
  const [failure, setFailure] = useState<QueryResult<string>>();
  const available = models.filter(canBrowse);
  const requestedType = params.get('objectType');
  const requestedModel = findModel(models, requestedType);
  const selected = requestedModel && canBrowse(requestedModel) ? requestedModel : undefined;
  const typeId = selected && objectTypeId(selected);
  const instanceId = params.get('objectInstance');
  const key = instanceId || params.get('objectKey');
  const query = params.get('objectQuery') ?? '';
  const requestedPage = Number(params.get('objectPage'));
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1;

  const scope = JSON.stringify([requestedType, instanceId, key, query, page]);
  const current = selected && currentResult(result, dataKey(scope, selected));
  const { record, list } = current ?? {};
  const error = currentResult(failure, scope);

  const load = useCallback(async (reloadCatalog = false) => {
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    const { signal } = next;
    setLoading(true);
    setFailure(undefined);
    let readingCatalog = !catalog.current || reloadCatalog;
    try {
      if (readingCatalog) {
        const response = await loadObjectTypes(signal);
        if (signal.aborted) return false;
        catalog.current = response.data.data;
        setModels(response.data.data);
        readingCatalog = false;
      }
      const model = findModel(catalog.current ?? [], requestedType);
      if (!model || !canBrowse(model)) {
        setResult(undefined);
        return !requestedType;
      }
      const id = objectTypeId(model);
      const value = key
        ? { record: (await (instanceId ? readObjectInstance(id, instanceId, signal) : readObjectRecord(id, key, signal))).data.data }
        : { list: (await listObjectRecords(id, { q: query || undefined, page, page_size: PAGE_SIZE }, signal)).data.data };
      if (signal.aborted) return false;
      setResult({ key: dataKey(scope, model), value });
      return true;
    } catch (reason) {
      if (signal.aborted) return false;
      if (!canKeepPreviousResult(reason)) {
        setResult(undefined);
        if (readingCatalog) {
          catalog.current = undefined;
          setModels([]);
        }
      }
      setFailure({ key: scope, value: objectRuntimeError(reason, readingCatalog ? '无法读取对象目录。' : '无法读取对象记录。') });
      return false;
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, [scope, requestedType, key, instanceId, query, page]);
  const refresh = () => load(true);
  useRequestEffect(() => {
    void load();
    return () => controller.current?.abort();
  }, [load]);

  function objectParams(id: number, item?: ObjectRecord) {
    const next = new URLSearchParams(params);
    next.set('view', 'browse');
    next.delete('objectInstance');
    next.set('objectType', String(id));
    if (id !== typeId || !item) {
      next.delete('objectQuery');
      next.delete('objectPage');
    }
    next.delete('objectKey');
    if (item?.instance_id) next.set('objectInstance', item.instance_id);
    else if (item) next.set('objectKey', item.key);
    return next;
  }

  function backToList() {
    const next = new URLSearchParams(params);
    next.delete('objectKey');
    next.delete('objectInstance');
    setParams(next);
  }

  function search(value: string) {
    const next = new URLSearchParams(params);
    if (value.trim()) next.set('objectQuery', value.trim());
    else next.delete('objectQuery');
    next.delete('objectPage');
    setParams(next);
  }

  function setPage(value: number) {
    const next = new URLSearchParams(params);
    if (value > 1) next.set('objectPage', String(value));
    else next.delete('objectPage');
    setParams(next);
  }

  const openRecord = (id: number, item: ObjectRecord) => `?${objectParams(id, item)}`;
  const listedFields = selected?.fields
    .filter(field => field.list !== false && list?.items.some(item => Object.prototype.hasOwnProperty.call(item.values, field.code || field.name)))
    .slice(0, 5) ?? [];

  return <div className="object-browser">
    <div className="object-browser-toolbar">
      <div className="object-browser-filters">
        {available.length > 0 && <Select
          aria-label="对象类型"
          placeholder="选择对象类型"
          loading={loading && !models.length}
          value={typeId}
          options={available.map(item => ({ value: objectTypeId(item), label: item.name }))}
          optionFilterProp="label"
          showSearch
          onChange={id => setParams(objectParams(id))}
        />}
        {typeId && !key && <Input.Search
          aria-label="搜索对象"
          key={`${typeId}:${query}`}
          placeholder="按对象标识或可搜索属性查找"
          defaultValue={query}
          maxLength={200}
          allowClear
          onSearch={search}
        />}
      </div>
      <div className="object-browser-actions">
        <RefreshButton busy={loading} onRefresh={refresh} />
        {isAdmin && <Button icon={<SettingOutlined />} onClick={() => setSettingsOpen(true)}>实例配置</Button>}
      </div>
    </div>

    {error && <Alert type={current ? 'warning' : 'error'} showIcon message={error}
      description={current ? '暂时显示上次读取的结果。' : undefined}
      action={<Button disabled={loading} onClick={refresh}>重试</Button>} />}
    {!selected && !loading && !error && <Card>
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={requestedType ? '当前对象类型不可浏览' : '暂无绑定记录的已发布对象类型'}>
        {isAdmin && (requestedModel?.status === 'published'
          ? <Button type="primary" onClick={() => setSettingsOpen(true)}>配置记录来源</Button>
          : <Button onClick={openModelDesign}>前往模型设计</Button>)}
      </Empty>
    </Card>}
    {!selected && loading && <Skeleton active />}
    {selected && typeId && <>
      {key && <div className="object-browser-toolbar">
        <Button className="object-browser-back" type="text" icon={<ArrowLeftOutlined />} onClick={backToList}>返回{selected.name}列表</Button>
        {record && <ObjectAnalysis model={selected} models={models}
          recordKey={record.key} instanceId={record.instance_id} key={record.instance_id} />}
      </div>}
      {(!error || list) && !key && <Card
        title={selected.name}
        extra={list?.binding_form && <Typography.Text type="secondary">
          记录来源　{(list.binding_forms ?? [list.binding_form]).map(form => form.name).join('、')}
        </Typography.Text>}
      >
        <Table<ObjectRecord>
          size="middle"
          rowClassName={item => lastRecord?.type === typeId && lastRecord.key === (item.instance_id || item.key) ? 'ant-table-row-selected' : ''}
          rowKey={item => item.instance_id || item.key}
          dataSource={list?.items ?? []}
          scroll={{ x: 'max-content' }}
          locale={{ emptyText: !list && !error ? <div role="status" aria-label="正在读取对象记录"><Skeleton title={false} paragraph={{ rows: 3 }} /></div>
            : query ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未找到匹配的对象">
            <Button onClick={() => search('')}>清除搜索</Button>
          </Empty> : '暂无可查看的对象记录' }}
          pagination={list ? { current: page, pageSize: PAGE_SIZE, total: list.total, showSizeChanger: false, hideOnSinglePage: true, onChange: setPage } : false}
          columns={[
            { title: '对象标识', key: 'key', render: (_, item) => <Link to={openRecord(typeId, item)}
              onClick={() => setLastRecord({ type: typeId, key: item.instance_id || item.key })}>{item.key}</Link> },
            ...listedFields.map(field => ({
              title: field.label || field.name, key: `property:${field.code || field.name}`,
              render: (_: unknown, item: ObjectRecord) => propertyValue(item.values[field.code || field.name]),
            })),
            { title: '记录更新时间', key: 'updated_at', render: (_, item) => formatServerDateTime(item.updated_at, '—') },
          ]}
        />
      </Card>}
      {(!error || record) && key && (!record ? <Skeleton active /> : <>
        <Card
          title={<div className="object-browser-record-title"><span>{record.key}</span><Tag>{selected.name}</Tag></div>}
          extra={<Typography.Text className="object-browser-updated" type="secondary">记录更新　{formatServerDateTime(record.updated_at, '—')}</Typography.Text>}
        >
          {record.binding_form && <Typography.Paragraph type="secondary">记录来源　{record.binding_form.name}</Typography.Paragraph>}
          <Table
            size="small"
            pagination={false}
            rowKey="code"
            scroll={{ x: 540 }}
            dataSource={Object.entries(record.values).map(([code, value]) => ({ code, value, source: record.sources?.[code] }))}
            locale={{ emptyText: '暂无可查看的属性' }}
            columns={[
              { title: '属性', key: 'code', render: (_, item) => propertyLabel(selected, item.code) },
              { title: '值', key: 'value', render: (_, item) => <span className="object-browser-property-value">{propertyValue(item.value)}</span> },
              { title: '配置的来源映射', key: 'source', render: (_, item) => {
                const sources = Array.isArray(item.source) ? item.source : item.source ? [item.source] : [];
                return sources.map(sourceLabel).filter(Boolean).join('、') || '—';
              } },
            ]}
          />
        </Card>
        <Card title="关联记录" extra={<Link to={graphRecordPath({
          typeId: objectTypeId(selected), key: record.key, instanceId: record.instance_id,
        })}>
          <BranchesOutlined /> 查看关系图
        </Link>}>
          {!record.relations.length && <Empty description="暂无可浏览的关联记录" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
          <div className="object-browser-relations">
            {record.relations.map(relation => <section key={`${relation.id}:${relation.direction}`} className="object-browser-relation">
              <div className="object-browser-relation-heading">
                <Typography.Text strong>{relation.name}</Typography.Text>
                <Tag>{relation.direction === 'outgoing' ? `关联到 ${relation.related_object_name}` : `来自 ${relation.related_object_name}`}</Tag>
              </div>
              {relation.records.length
                ? <ul>{relation.records.map(item => <li key={item.instance_id || item.key}>
                  <Link to={openRecord(Number(relation.related_object_id), item)}>{item.key}</Link>
                  <span className="object-browser-origin">
                    {item.origin === 'reviewed' ? '审核确认' : item.link_id ? '人工关联' : '属性匹配'}
                    {(item.valid_from || item.valid_until) && ' · ' + (item.valid_from || '不限') + ' 至 ' + (item.valid_until || '不限')}
                  </span>
                </li>)}</ul>
                : <Typography.Text type="secondary">{relationEmpty[relation.state]}</Typography.Text>}
              {relation.records.length > 0 && relation.total > relation.records.length && <Typography.Text type="secondary">已展示 {relation.records.length} 条，共 {relation.total} 条</Typography.Text>}
            </section>)}
          </div>
        </Card>
      </>)}
    </>}

    {settingsOpen && <ObjectRuntimeSettings models={models} initialObjectId={requestedModel ? objectTypeId(requestedModel) : typeId} onClose={() => setSettingsOpen(false)} onChange={refresh} />}
  </div>;
}
