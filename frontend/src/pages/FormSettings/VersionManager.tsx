import './designer-dialog.css';
import RefreshButton from '@/components/RefreshButton';
import { useRequestEffect } from '@/hooks/useRequestEffect';
import { useAuthStore } from '@/stores/authStore';
import { canKeepPreviousResult } from '@/utils/refresh';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Drawer, Empty, Input, Modal, Segmented, Spin, Tag } from 'antd';
import { ArrowRightOutlined, CheckCircleOutlined, FileTextOutlined, HistoryOutlined, SaveOutlined, SearchOutlined, UndoOutlined } from '@/components/Icon/ant';
import { getPlatformFormVersion, listPlatformFormVersions, type PlatformForm, type PlatformFormVersion } from '@/services/api';
import { compareVersions, filterVersions, formatVersionTime, getVersionFields, sortVersions } from './versionUtils';
import './version-manager.css';

interface Props {
  title?: string;
  open: boolean;
  form: PlatformForm | null;
  name: string;
  hasUnsavedChanges: boolean;
  draftStatus?: string;
  savedAt?: string;
  busy: boolean;
  loadError?: string;
  onClose: () => void;
  onEdit: () => void;
  onSave: () => Promise<boolean>;
  onPublish: () => Promise<boolean>;
  onRestore: (version?: number) => Promise<boolean>;
}

export default function VersionManager(props: Props) {
  const user = useAuthStore(state => state.user);
  const scope = JSON.stringify([user?.tenant_id, user?.id, user?.is_admin, user?.roles, props.form?.id]);
  return <VersionPanel key={scope} {...props} />;
}

function VersionPanel(props: Props) {
  const { open, form, name, hasUnsavedChanges, draftStatus, savedAt, busy, loadError } = props;
  const [history, setHistory] = useState<PlatformFormVersion[]>();
  const versions = history ?? [];
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [actionError, setActionError] = useState('');
  const [action, setAction] = useState<'save' | 'publish' | 'restore' | null>(null);
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<number | null>(null);
  const [detailTab, setDetailTab] = useState('fields');
  const [confirmRestore, setConfirmRestore] = useState<number | null>(null);
  const [details, setDetails] = useState<Record<number, PlatformFormVersion>>({});
  const [detailError, setDetailError] = useState('');
  const [refreshKey, setRefreshKey] = useState(0);
  const request = useRef(0);
  const panelSession = useRef(0);
  const actionLock = useRef(false);

  useEffect(() => {
    if (!open) return;
    setHistory(undefined);
    setError('');
    setDetailError('');
    setSelected(null);
    setQuery('');
    setActionError('');
    setConfirmRestore(null);
    setDetails({});
    return () => { panelSession.current += 1; };
  }, [open, form?.id]);

  const loadHistory = useCallback(async () => {
    if (!open || !form?.id) return false;
    const epoch = ++request.current;
    setLoading(true);
    setError('');
    try {
      const response = await listPlatformFormVersions(form.id);
      if (request.current !== epoch) return false;
      const rows = sortVersions(response.data?.data || []);
      setHistory(rows);
      setSelected(version => rows.some(item => item.version === version) ? version : null);
      return true;
    } catch (reason) {
      if (request.current !== epoch) return false;
      if (!canKeepPreviousResult(reason)) {
        panelSession.current += 1;
        setHistory(undefined);
        setSelected(null);
        setDetails({});
        setConfirmRestore(null);
      }
      setError('发布记录加载失败，请重试。');
      return false;
    } finally {
      if (request.current === epoch) setLoading(false);
    }
  }, [open, form?.id]);

  useRequestEffect(() => {
    void loadHistory();
    return () => { request.current += 1; };
  }, [loadHistory, refreshKey]);

  const latest = versions.find(item => ['published', 'active'].includes(item.status));
  const selectedIndex = versions.findIndex(item => item.version === selected);
  const previous = selectedIndex >= 0 ? versions[selectedIndex + 1] : undefined;
  const selectedVersion = selected == null ? undefined : details[selected] ?? versions.find(item => item.version === selected);
  const previousVersion = previous ? details[previous.version] ?? previous : undefined;

  useEffect(() => {
    if (!open || !form?.id || selected == null) return;
    const needed = [selected, previous?.version].filter((version): version is number => version != null && !details[version]?.snapshot);
    if (!needed.length) return;
    const session = panelSession.current;
    let cancelled = false;
    setDetailError('');
    const read = async (version: number) => {
      try {
        return (await getPlatformFormVersion(form.id, version)).data?.data;
      } catch (reason) {
        // Collapsing a row cancels rendering, but a denial still invalidates this panel.
        if (session === panelSession.current && !canKeepPreviousResult(reason)) {
          panelSession.current += 1;
          request.current += 1;
          setLoading(false);
          setHistory(undefined);
          setDetails({});
          setSelected(null);
          setConfirmRestore(null);
          setError('无法读取此版本，请重新加载发布记录。');
        }
        throw reason;
      }
    };
    Promise.all(needed.map(read)).then(rows => {
      if (cancelled || session !== panelSession.current) return;
      setDetails(current => {
        const next = { ...current };
        rows.forEach(row => { if (row) next[row.version] = row; });
        return next;
      });
    }).catch(() => {
      if (!cancelled && session === panelSession.current) setDetailError('版本快照加载失败，请重试。');
    });
    return () => { cancelled = true; };
  }, [open, form?.id, selected, previous?.version, details]);
  const waiting = Boolean(form?.id && !history && !error);
  const pending = hasUnsavedChanges || draftStatus === 'draft' || !latest;
  const unavailable = busy || Boolean(action);
  const cannotPersist = unavailable || Boolean(loadError);
  const status = hasUnsavedChanges ? '未保存' : waiting || (error && !history) ? '已保存' : pending ? '待发布' : '已同步';
  const filtered = filterVersions(versions, query);
  const fields = selectedVersion?.snapshot ? getVersionFields(selectedVersion.snapshot) : [];
  const changes = selectedVersion?.snapshot ? compareVersions(selectedVersion.snapshot, previousVersion?.snapshot) : null;
  const hasRecordedChecks = Boolean(selectedVersion && Array.isArray(selectedVersion.impact_report?.items));
  const reportItems = selectedVersion && Array.isArray(selectedVersion.impact_report?.items)
    ? selectedVersion.impact_report.items as Array<{ level?: string; label?: string; type?: string; detail?: string }>
    : [];

  const runAction = async (kind: 'save' | 'publish' | 'restore') => {
    if (unavailable || actionLock.current || (kind !== 'restore' && loadError)) return;
    actionLock.current = true;
    setAction(kind);
    setActionError('');
    try {
      const ok = await (kind === 'save' ? props.onSave() : kind === 'publish' ? props.onPublish() : props.onRestore(confirmRestore ?? undefined));
      if (!ok) { setActionError(kind === 'save' ? '保存未完成，当前修改仍保留在编辑器中。' : kind === 'publish' ? '发布检查未完成，当前修改仍保留，请重试。' : '未能重置草稿，请重试。'); return; }
      if (kind === 'publish') props.onClose();
      if (kind === 'restore') { setConfirmRestore(null); setDetails({}); setRefreshKey(key => key + 1); }
    } catch {
      setActionError('操作未完成，请检查网络后重试。');
    } finally {
      actionLock.current = false;
      setAction(null);
    }
  };

  return <>
    <Drawer open={open} onClose={() => { if (!action) props.onClose(); }} width={960}
      rootClassName="form-version-workbench" title={<div className="vm-heading"><HistoryOutlined /><div><strong>{props.title || '版本管理'}</strong><span>{name}</span></div></div>}
      extra={<Button type="text" onClick={props.onEdit} disabled={Boolean(action)}>返回编辑器 <ArrowRightOutlined /></Button>}>
      <div className="vm-workspace">
        <section className="vm-draft">
          <div className="vm-section-eyebrow"><span>工作草稿</span><Tag className={`vm-state vm-state-${hasUnsavedChanges ? 'warning' : 'neutral'}`}>{status}</Tag></div>
          <div className="vm-draft-main">
            <div><h2>{hasUnsavedChanges ? '有修改尚未保存' : pending && !waiting && history ? '准备下一次发布' : '当前配置已保存'}</h2>
              <p>{hasUnsavedChanges ? '发布前会先保存完整草稿，再检查并确认发布。' : waiting || (error && !history) ? '保存草稿后，可进入发布检查。' : !latest ? '首次发布后，业务页面将使用这份配置。' : pending ? `草稿已保存，线上仍使用 v${latest.version}。` : `与线上 v${latest.version} 保持同步。继续编辑后可发布新版本。`}</p>
              <span className="vm-saved-time">最近保存 · {formatVersionTime(savedAt)}</span>
            </div>
            <div className="vm-draft-actions">
              <Button icon={<SaveOutlined />} loading={action === 'save'} disabled={cannotPersist || (!hasUnsavedChanges && Boolean(form))} onClick={() => void runAction('save')}>保存草稿</Button>
              <Button type="primary" icon={<ArrowRightOutlined />} loading={action === 'publish'} disabled={cannotPersist || waiting || loading || Boolean(error) || !pending} onClick={() => void runAction('publish')}>检查并发布</Button>
            </div>
          </div>
          {latest && <div className="vm-draft-foot"><span><CheckCircleOutlined /> 线上版本 v{latest.version} · {formatVersionTime(latest.published_at)}</span>
            <Button type="text" icon={<UndoOutlined />} disabled={unavailable || loading || Boolean(error) || (!pending && !loadError)} onClick={() => setConfirmRestore(latest.version)}>用线上配置重置草稿</Button></div>}
        </section>
        {(loadError || actionError) && <Alert type="error" showIcon message={loadError || actionError} />}

        <section className="vm-history">
          <div className="vm-history-head"><div><h3>发布记录 <span>{versions.length}</span></h3><p>每次发布保留一份配置快照</p></div>
            <div className="vm-history-tools"><Input prefix={<SearchOutlined />} aria-label="搜索版本号" placeholder="搜索版本号" allowClear value={query} onChange={event => { setQuery(event.target.value); setSelected(null); }} disabled={!history} />
              <RefreshButton iconOnly aria-label="刷新发布记录" busy={loading} disabled={unavailable || !form?.id} onRefresh={loadHistory} /></div>
          </div>
          {error && history && <Alert type="warning" showIcon message="刷新失败，暂时显示上次读取的发布记录。"
            action={<Button disabled={loading} onClick={loadHistory}>重试</Button>} />}
          {waiting ? <div className="vm-feedback"><Spin /><span>正在读取发布记录</span></div> : error && !history ? <div className="vm-feedback"><Alert type="error" showIcon message={error} /><Button onClick={() => setRefreshKey(key => key + 1)}>重新加载</Button></div> : !versions.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚无发布记录，首次发布后会显示在这里" /> : !filtered.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有匹配的版本号"><Button onClick={() => setQuery('')}>清除搜索</Button></Empty> : <div className="vm-records">
            <div className="vm-record-columns"><span>版本</span><span>发布时间</span><span>状态</span><span /></div>
            {filtered.map(item => <button key={item.id} className={`vm-record ${selected === item.version ? 'is-selected' : ''}`} aria-expanded={selected === item.version} onClick={() => { setSelected(selected === item.version ? null : item.version); setDetailTab('fields'); }}>
              <span className="vm-record-version"><FileTextOutlined /><strong>v{item.version}</strong></span><time>{formatVersionTime(item.published_at)}</time>
              <span><Tag className={`vm-state ${item.version === latest?.version ? 'vm-state-live' : 'vm-state-neutral'}`}>{item.version === latest?.version ? '线上生效' : '历史版本'}</Tag></span><span className="vm-record-link">{selected === item.version ? '收起详情' : '查看详情'} <ArrowRightOutlined /></span>
            </button>)}
          </div>}
        </section>

        {selectedVersion && <section className="vm-detail">
          <div className="vm-detail-head"><div><span className="vm-section-eyebrow">只读快照</span><h3>v{selectedVersion.version} <span>发布详情</span></h3><p>{formatVersionTime(selectedVersion.published_at)}</p></div><Button icon={<UndoOutlined />} disabled={unavailable || loading || Boolean(error) || !selectedVersion.snapshot} onClick={() => setConfirmRestore(selectedVersion.version)}>恢复到草稿</Button><Button type="text" onClick={() => setSelected(null)}>收起详情</Button></div>
          {detailError && <Alert type="error" showIcon message={detailError} action={<Button onClick={() => setDetails(current => ({ ...current }))}>重新加载</Button>} />}
          {!selectedVersion.snapshot && !detailError && <div className="vm-feedback"><Spin /><span>正在读取这一版配置</span></div>}
          <Segmented block value={detailTab} onChange={value => setDetailTab(String(value))} options={[{ label: `表单字段 · ${fields.length}`, value: 'fields' }, { label: '版本变更', value: 'changes' }, { label: '发布时检查', value: 'checks' }]} />
          {detailTab === 'fields' && <div className="vm-field-table">
            <div className="vm-field-header"><span>字段名称</span><span>字段标识</span><span>类型</span><span>必填</span></div>
            {fields.map(field => <div className="vm-field-row" key={field.key}><strong>{field.name}</strong><span>{field.key}</span><span>{field.type}</span><span>{field.required ? '必填' : '—'}</span></div>)}
            {!fields.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="此版本没有记录字段快照" />}
          </div>}
          {detailTab === 'changes' && <div className="vm-changes">
            <p>{previous ? `与上一次发布 v${previous.version} 比较` : '这是首个发布快照，没有更早的版本可比较。'}</p>
            {/* Change summaries are calculated from the two saved snapshots. */}
            {previous && changes && <div className="vm-change-list">{changes.map(change => <div className="vm-change-row" key={change.key}><div><strong>{change.label}</strong><Tag className={`vm-state ${change.changed ? 'vm-state-warning' : 'vm-state-neutral'}`}>{change.changed ? '有变更' : '未变更'}</Tag></div><p>{Array.isArray(change.details) ? change.details.join('；') : change.details}</p></div>)}</div>}
          </div>}
          {detailTab === 'checks' && <div className="vm-checks"><p>记录发布当时的检查结果</p>{reportItems.length ? reportItems.map((item, index) => <div className="vm-check-row" key={index}><Tag className={`vm-state ${item.level === 'blocking' ? 'vm-state-error' : item.level === 'warning' ? 'vm-state-warning' : 'vm-state-neutral'}`}>{item.level === 'warning' ? '提醒' : item.level === 'blocking' ? '阻断' : '信息'}</Tag><div><strong>{item.label || item.type || '配置检查'}</strong><p>{item.detail}</p></div></div>) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={hasRecordedChecks ? '当时的检查未发现配置影响项' : '此版本未记录检查明细'} />}</div>}
        </section>}
      </div>
    </Drawer>
    <Modal className="form-designer-dialog" centered open={confirmRestore != null} title={`将 v${confirmRestore ?? ''} 恢复到草稿？`} okText="确认恢复草稿" cancelText="继续保留草稿" confirmLoading={action === 'restore'} okButtonProps={{ danger: true, disabled: busy }} cancelButtonProps={{ disabled: action === 'restore' }} closable={action !== 'restore'} maskClosable={false} onCancel={() => setConfirmRestore(null)} onOk={() => runAction('restore')}>
      <p>将把 v{confirmRestore} 的字段、布局、列表、权限和分析配置写回草稿。这一版之后新增、且快照里没有的字段会保留。</p>
      <p>{hasUnsavedChanges ? '当前未保存的修改也会被替换。' : '当前已保存但未发布的配置会被替换。'}恢复后可继续编辑，再发布为下一个版本。</p>
      <Alert type="info" showIcon message="线上页面与业务数据保持不变" />
      {actionError && <Alert type="error" message={actionError} style={{ marginTop: 12 }} />}
    </Modal>
  </>;
}
