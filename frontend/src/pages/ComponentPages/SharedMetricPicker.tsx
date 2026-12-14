import React, {useState} from 'react';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import {Alert, Button, Select} from 'antd';
import {PropertyRow} from '@/components/PropertyInspector';
import {listSharedAnalyticsMetrics} from '../AppPrograms/analyticsApi';
import type {SharedMetricDefinition, SharedMetricEntry} from '../AppPrograms/analyticsTypes';
import type {PageWidget} from './model';

interface Props {
  sourceId?: number;
  value?: string | null;
  version?: number | null;
  expression?: string | null;
  disabled?: boolean;
  onChange: (patch: Partial<PageWidget>) => void;
}

type PublishedMetric = SharedMetricEntry & {published: SharedMetricDefinition};
type LibraryState =
  | {sourceId: number; status: 'loading' | 'error'}
  | {sourceId: number; status: 'ready'; entries: PublishedMetric[]};

export default function SharedMetricPicker({sourceId, value, version, expression, disabled, onChange}: Props) {
  const [requested, setRequested] = useState(false);
  const [retry, setRetry] = useState(0);
  const [library, setLibrary] = useState<LibraryState>();
  const shouldLoad = Boolean(value) || requested;

  useRequestEffect(() => {
    if (!shouldLoad || sourceId == null) return;

    let active = true;
    setLibrary({sourceId, status: 'loading'});
    listSharedAnalyticsMetrics().then(({data}) => {
      if (!active) return;
      const entries = data.items.filter((item): item is PublishedMetric =>
        item.published?.sourceFormId === sourceId && item.publishedVersion > 0);
      setLibrary({sourceId, status: 'ready', entries});
    }).catch(() => {
      if (active) setLibrary({sourceId, status: 'error'});
    });

    return () => { active = false; };
  }, [sourceId, shouldLoad, retry]);

  const currentLibrary = library?.sourceId === sourceId ? library : undefined;
  const entries = currentLibrary?.status === 'ready' ? currentLibrary.entries : [];
  const current = entries.find(item => item.id === value);
  const currentVersion = version ?? current?.publishedVersion;
  const currentLabel = `${current?.published.name ?? '当前引用'}${currentVersion ? ` · v${currentVersion}` : ''}`;
  const currentExpression = value && (expression || (current?.publishedVersion === currentVersion && current?.published.expression));
  const loading = sourceId != null && shouldLoad && (!currentLibrary || currentLibrary.status === 'loading');
  const failed = currentLibrary?.status === 'error';

  function selectMetric(metricId: string) {
    const metric = entries.find(item => item.id === metricId);
    if (!metric || disabled || (metricId === value && metric.publishedVersion === version)) return;
    const definition = metric.published;
    const format = definition.format;

    onChange({
      aggregate: 'count',
      measure: null,
      expression: definition.expression,
      format: format === 'percent' || format === 'currency' || format === 'duration' ? format : 'number',
      unit: definition.unit,
      threshold: definition.threshold,
      sharedMetricId: metric.id,
      sharedMetricVersion: metric.publishedVersion,
      sharedFields: [...new Set([...(definition.dimensions ?? []), ...(definition.measures ?? [])])],
    });
  }

  return <>
    <PropertyRow label="共享指标">
      <Select<string>
        value={value ?? undefined}
        disabled={disabled || sourceId == null}
        loading={loading}
        status={failed ? 'error' : undefined}
        placeholder={sourceId == null ? '请先选择业务来源' : '选择已发布指标'}
        showSearch
        optionFilterProp="label"
        options={entries.map(item => ({value: item.id, label: `${item.published.name} · v${item.publishedVersion}`}))}
        labelRender={() => currentLabel}
        notFoundContent={failed ? '读取失败' : loading ? '正在读取共享指标…' : entries.length ? '没有匹配的指标' : '此来源暂无已发布的共享指标'}
        onOpenChange={open => { if (open) setRequested(true); }}
        onSelect={selectMetric}
      />
    </PropertyRow>
    {failed && <Alert type="error" message="无法读取共享指标" action={<Button size="small" disabled={disabled} onClick={() => setRetry(previous => previous + 1)}>重试</Button>} />}
    {currentExpression && <PropertyRow stacked label="共享公式" hint="共享口径由指标库统一维护。">
      <code className="metric-calculation-shared-formula">{currentExpression}</code>
    </PropertyRow>}
  </>;
}
