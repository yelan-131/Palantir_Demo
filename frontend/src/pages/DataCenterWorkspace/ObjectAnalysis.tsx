import { Alert, Button, ConfigProvider, DatePicker, Drawer, Segmented, Select, Skeleton } from 'antd';
import dayjs from 'dayjs';
import { FlaskConical, Network, Route } from 'lucide-react';
import { useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { Icon } from '@/components/Icon';
import OverlayHeading from '@/components/OverlayHeading';
import { StateBlock } from '@/components/StateBlock';
import { useEditorExit } from '@/hooks/useEditorExit';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import {
  listObjectRecords, objectRuntimeError, objectTypeId, type RelationshipFilter, type RuntimeObjectType,
} from '../../services/objectRuntime';
import {
  analyzeObjects, type AnalysisRequest, type AnalysisResult, type MatchResult, type ObjectReference, type RelationStep,
} from '../../services/ontologyOperations';
import { address, analysisKind, analysisNames, recordChoices } from './analysisModel';
import { MatchResults, MemberList, TraceResults, useActionDrafts } from './AnalysisResults';
import { ObjectSetQuery } from './ObjectSetPath';
import './objectAnalysis.css';

interface EntryProps {
  model: RuntimeObjectType;
  models: RuntimeObjectType[];
  recordKey: string;
  instanceId: string;
  compact?: boolean;
}

const symbols = { trace: Route, match: FlaskConical, set: Network };

export default function ObjectAnalysis(props: EntryProps) {
  const [locationKey, setLocationKey] = useState<string>();
  const location = useLocation();
  const kind = analysisKind(props.model);
  if (!props.instanceId) return null;
  return <>
    <Button icon={!props.compact && <Icon icon={symbols[kind]} />} onClick={() => setLocationKey(location.key)}>
      {analysisNames[kind]}
    </Button>
    {locationKey === location.key && <AnalysisDrawer key={props.instanceId} {...props}
      initialKind={kind} onClose={() => setLocationKey(undefined)} />}
  </>;
}

type Choice = { value: string; label: string };
function RecordPicker({ objectId, label, excluded, selected, onChange, multiple }: {
  objectId: number;
  label: string;
  excluded: string;
  selected: Choice[];
  onChange: (items: Choice[]) => void;
  multiple?: boolean;
}) {
  const [search, setSearch] = useState('');
  const [options, setOptions] = useState<Choice[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [more, setMore] = useState(false);
  useRequestEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setOptions([]);
    setMore(false);
    setError('');
    const timer = window.setTimeout(() => {
      listObjectRecords(objectId, { page: 1, page_size: 30, q: search.trim() || undefined }, controller.signal)
        .then(({ data: { data } }) => {
          if (controller.signal.aborted) return;
          setMore(data.total > data.items.length);
          setOptions(recordChoices(data.items, excluded));
        }).catch(reason => {
          if (!controller.signal.aborted) setError(objectRuntimeError(reason, '无法读取候选记录，请重试。'));
        }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, search ? 250 : 0);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [search, objectId, excluded]);
  return <div>
    <span className="ontology-control-label">{label}</span>
    <Select<Choice | Choice[]> showSearch allowClear labelInValue aria-label={label}
      mode={multiple ? 'multiple' : undefined} maxCount={multiple ? 19 : undefined}
      loading={loading} searchValue={search} onSearch={setSearch} filterOption={false}
      notFoundContent={loading ? '正在查找…' : '没有匹配的可见记录'} options={options}
      value={multiple ? selected : selected[0]} placeholder={multiple ? '输入编号或名称，合并追溯其他起点' : '搜索其他牌号，留空核对原材料'}
      onChange={value => {
        setSearch('');
        onChange(Array.isArray(value) ? value : value ? [value] : []);
      }} />
    {more && <span className="ontology-caption">显示前 30 条，请输入编号缩小范围。</span>}
    {error && <Alert type="error" message={error} showIcon />}
  </div>;
}

function AnalysisDrawer({ model, models, recordKey, instanceId, initialKind, onClose }: EntryProps & {
  initialKind: AnalysisRequest['kind'];
  onClose: () => void;
}) {
  const [kind, setKind] = useState(initialKind);
  const [open, setOpen] = useState(true);
  const drafts = useActionDrafts();
  const busy = !!drafts.saving;
  const guard = useEditorExit({ open, dirty: drafts.dirty, busy, changesRecord: () => true, onDiscard: () => setOpen(false) });
  const [date, setDate] = useState<string>();
  const [others, setOthers] = useState<Choice[]>([]);
  const [fit, setFit] = useState<ObjectReference>();
  const [choices, setChoices] = useState<Pick<MatchResult, 'fits' | 'fit' | 'material_grade'>>();
  const [material, setMaterial] = useState<Choice & { objectId: number }>();
  const [path, setPath] = useState<{ steps: RelationStep[]; filters?: RelationshipFilter[] }>();
  const [view, setView] = useState<{ request: AnalysisRequest; result?: AnalysisResult; error?: string }>();
  const [saved, setSaved] = useState('');
  const [revision, setRevision] = useState(0);
  const request = useMemo<AnalysisRequest | undefined>(() => {
    const start = address(model, instanceId);
    if (kind === 'trace') return { kind, roots: [start, ...others.map(item => ({
      object_id: start.object_id, instance_id: item.value,
    }))], as_of: date };
    if (kind === 'set') return path ? { kind, roots: [start], ...path } : undefined;
    return {
      kind, roots: [start], fit: fit ? { object_id: fit.object_id, instance_id: fit.instance_id } : undefined,
      material: material ? { object_id: material.objectId, instance_id: material.value } : undefined,
    };
  }, [model, recordKey, instanceId, kind, others, date, path, fit, material]);
  useRequestEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    setView({ request });
    analyzeObjects(request, controller.signal).then(({ data }) => {
      if (controller.signal.aborted) return;
      if (data.data.kind === 'match') {
        const { fits, fit, material_grade } = data.data;
        setChoices({ fits, fit, material_grade });
      }
      setView({ request, result: data.data });
    }).catch(reason => {
      if (!controller.signal.aborted) setView({ request, error: objectRuntimeError(reason, '无法计算结果，请刷新后重试。') });
    });
    return () => controller.abort();
  }, [request, revision]);
  const current = view?.request === request ? view : undefined;
  const result = current?.result;
  const loading = Boolean(request && !result && !current?.error);
  function refresh(message = '') {
    setSaved(message);
    setRevision(n => n + 1);
  }
  const context = request && { request, onSaved: refresh, drafts };
  const original = !fit || fit.instance_id === choices?.fit?.instance_id ? choices?.material_grade : undefined;

  return <Drawer open={open} afterOpenChange={visible => { if (!visible) onClose(); }}
    onClose={guard.requestClose} closable={!busy} keyboard={!busy && !guard.confirming}
    maskClosable={!busy && !guard.confirming} width="min(680px, 100vw)" rootClassName="ontology-drawer"
    title={<OverlayHeading icon={symbols[kind]} title={analysisNames[kind]} context={model.name + ' · ' + recordKey} />}
    extra={request && <Button type="text" disabled={busy} loading={loading} onClick={() => refresh()}>刷新</Button>}>
    {guard.discardDialog}
    <div className="ontology-analysis">
      <ConfigProvider componentDisabled={busy}>
      {initialKind !== 'set' && <Segmented options={[initialKind, 'set'].map(k => ({
        label: analysisNames[k as AnalysisRequest['kind']], value: k,
      }))} value={kind} onChange={value => { setKind(value as AnalysisRequest['kind']); setSaved(''); setPath(undefined); }} />}
      {kind === 'trace' && <div className="ontology-trace-controls">
        <div>
          <span className="ontology-control-label">在役判定日期</span>
          <DatePicker aria-label="在役判定日期" placeholder="今天" value={date ? dayjs(date) : null}
            onChange={value => { setDate(value?.format('YYYY-MM-DD')); setSaved(''); }} />
        </div>
        <RecordPicker objectId={objectTypeId(model)} excluded={instanceId} label="其他起点（选填）" multiple
          selected={others} onChange={items => { setOthers(items); setSaved(''); }} />
      </div>}
      {kind === 'set' && <ObjectSetQuery model={model} models={models}
        onRun={(steps, filters) => setPath(steps ? { steps, filters } : undefined)} />}
      {kind === 'match' && choices && choices.fits.length > 1 && <div>
        <span className="ontology-control-label">工艺配套</span>
        <Select aria-label="工艺配套" placeholder="选择配套记录" value={fit?.instance_id} allowClear
          options={choices.fits.map(item => ({ label: item.key === item.label ? item.key : item.key + ' · ' + item.label,
            value: item.instance_id }))}
          onChange={id => { setFit(choices.fits.find(item => item.instance_id === id)); setMaterial(undefined); setSaved(''); }} />
      </div>}
      {kind === 'match' && original && <RecordPicker objectId={original.object_id} excluded={original.instance_id} label="备选材料"
        selected={material ? [material] : []} onChange={items => {
          setMaterial(items[0] ? { ...items[0], objectId: original.object_id } : undefined);
          setSaved('');
        }} />}
      </ConfigProvider>
      {saved && <Alert type="success" showIcon message={saved} closable onClose={() => setSaved('')} />}
      {loading && <Skeleton active paragraph={{ rows: 5 }} />}
      {current?.error && <StateBlock kind="error" compact title={current.error}
        action={<div className="ontology-inline"><Button onClick={() => refresh()}>重试</Button>
          {kind === 'match' && (material || fit) && <Button onClick={() => {
            setMaterial(undefined); setFit(undefined); setSaved(''); setChoices(undefined);
          }}>恢复初始配套</Button>}
        </div>} />}
      {result?.warnings.map(warning => <Alert key={warning} type="warning" showIcon message={warning} />)}
      {context && result?.kind === 'trace' && <TraceResults result={result} context={context} />}
      {context && result?.kind === 'match' && <MatchResults result={result} context={context} />}
      {result?.kind === 'set' && <section>
        <h3>关联对象 {result.total} 条</h3>
        <MemberList items={result.items} />
      </section>}
    </div>
  </Drawer>;
}
