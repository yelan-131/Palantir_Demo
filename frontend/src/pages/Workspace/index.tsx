import type { ReactNode } from 'react';
import ComponentPages from '../ComponentPages';
import api from '@/services/api';
import type { PageWidget } from '../ComponentPages/model';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowRightOutlined, BellOutlined, CheckOutlined, ClockCircleOutlined, FormOutlined, AppstoreOutlined,
  SearchOutlined, StarFilled, StarOutlined,
} from '@/components/Icon/ant';
import RefreshButton from '@/components/RefreshButton';
import { canKeepPreviousResult } from '@/utils/refresh';
import { deferEffect } from '@/utils/deferEffect';
import PageLoader from '@/components/PageLoader';
import { Alert, Button, Drawer, Empty, Input, Segmented, Skeleton, Space, Tooltip, message } from 'antd';
import { useNavigate } from 'react-router-dom';
import { wfListBusinessItems } from '@/services/api';
import { useAuthStore } from '@/stores/authStore';
import { APPROVAL_NOTIFICATIONS_CHANGED } from '@/components/NotificationCenter';
import { formatServerShortDateTime } from '@/utils/dateTime';
import { workspaceGroups, workspaceItemRoute, workspaceOverview, workspaceStatus, type WorkspaceItem } from './workspaceData';
import './style.css';

interface BusinessForm {
  id: number; code: string; name: string; route_path?: string;
  approval_configured?: boolean; can_create?: boolean;
}
type FormFilter = 'all' | 'favorites' | 'approval' | 'direct' | 'readonly';
const formKey = (form: BusinessForm) => form.code || String(form.id);
const submissionMode = (form: BusinessForm) => form.can_create === false ? 'readonly' : form.approval_configured ? 'approval' : 'direct';
const modeLabels = { approval: '申请审批', direct: '普通填报', readonly: '查看表单' };
function readFavorites(key: string): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(key) || '[]');
    return Array.isArray(value) ? [...new Set(value.filter((v): v is string => typeof v === 'string'))].slice(0, 500) : [];
  } catch { return []; }
}
function readFocus(key: string) { try { return localStorage.getItem(key) || ''; } catch { return ''; } }
const fieldValue = (value: unknown) => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:/.test(value) ? formatServerShortDateTime(value) : typeof value === 'object' ? JSON.stringify(value) : String(value);
const itemLabel = (item: WorkspaceItem) => item.form?.name || item.application?.name || '业务申请';
const displayNode = (item: WorkspaceItem) => item.current_node && !/^[\s?？—-]+$/.test(item.current_node) && !['表单记录', '流程中'].includes(item.current_node) ? item.current_node : '';
const itemDate = (item: WorkspaceItem) => formatServerShortDateTime(item.updated_at || item.created_at, '更新时间未知');

function WorkspaceContent({ pageCode, showTenantSetup }: { pageCode?: string; showTenantSetup?: boolean }) {
  const navigate = useNavigate();
  const user = useAuthStore(state => state.user);
  const scope = `${user?.tenant_id ?? 'default'}:${user?.id ?? 'anonymous'}`;
  const favoriteKey = `mf_workspace_favorites_${scope}`;
  const focusKey = `mf_workspace_focus_${scope}`;
  const [focus, setFocus] = useState(() => ({ key: focusKey, id: readFocus(focusKey) }));
  const [forms, setForms] = useState<BusinessForm[]>([]);
  const [items, setItems] = useState<WorkspaceItem[]>([]);
  const [hasData, setHasData] = useState(false);
  const [refreshing, setRefreshing] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [keyword, setKeyword] = useState('');
  const [filter, setFilter] = useState<FormFilter>('all');
  const [recentFilter, setRecentFilter] = useState<'all' | 'initiated' | 'processed'>('all');
  const [catalogOpen, setCatalogOpen] = useState(false);
  const [activityOpen, setActivityOpen] = useState(false);
  const [unfinishedExpanded, setUnfinishedExpanded] = useState(false);
  const [favoriteState, setFavoriteState] = useState(() => ({ key: favoriteKey, ids: readFavorites(favoriteKey) }));
  const favorites = useMemo(() => favoriteState.key === favoriteKey ? favoriteState.ids : readFavorites(favoriteKey), [favoriteState, favoriteKey]);
  const requestId = useRef(0);
  const heroHeading = useRef<HTMLHeadingElement>(null);


  const loadWorkbench = useCallback(async () => {
    const current = ++requestId.current;
    setRefreshing(true);
    try {
      const response = await wfListBusinessItems();
      if (current !== requestId.current) return;
      const payload = response.data?.data ?? response.data ?? {};
      setForms(Array.isArray(payload.forms) ? payload.forms : []);
      setItems(Array.isArray(payload.items) ? payload.items : []);
      setHasData(true); setLoadError(false);
      return true;
    } catch (error) {
      if (current !== requestId.current) return;
      if (!canKeepPreviousResult(error)) {
        setForms([]); setItems([]); setHasData(false);
        setCatalogOpen(false); setActivityOpen(false);
      }
      setLoadError(true);
    } finally { if (current === requestId.current) setRefreshing(false); }
  }, []);

  useEffect(() => deferEffect(() => {
    setForms([]); setItems([]); setHasData(false); setLoadError(false);
    setKeyword(''); setFilter('all'); setRecentFilter('all'); setCatalogOpen(false); setActivityOpen(false); setUnfinishedExpanded(false);
    void loadWorkbench();
    return () => { requestId.current += 1; };
  }), [scope, loadWorkbench]);
  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key === focusKey || event.key === null) setFocus({ key: focusKey, id: readFocus(focusKey) });
      if (event.key === favoriteKey || event.key === null) setFavoriteState({ key: favoriteKey, ids: readFavorites(favoriteKey) });
    };
    const refresh = () => { void loadWorkbench(); };
    window.addEventListener('storage', sync);
    window.addEventListener(APPROVAL_NOTIFICATIONS_CHANGED, refresh);
    return () => { window.removeEventListener('storage', sync); window.removeEventListener(APPROVAL_NOTIFICATIONS_CHANGED, refresh); };
  }, [favoriteKey, focusKey, loadWorkbench]);

  const statusBadge = (item: WorkspaceItem) => {
    const status = workspaceStatus(item, forms);
    return <span className="wh-status" data-status={status.key} data-tone={status.tone}>{status.label}</span>;
  };
  const groups = useMemo(() => workspaceGroups(items, forms), [items, forms]);
  const latestWork = groups.all[0];
  const overview = workspaceOverview(groups.all);
  const oldestWaiting = overview.oldestWaiting;
  const focusId = focus.key === focusKey ? focus.id : readFocus(focusKey);
  const current = groups.unfinished.find(item => item.id === focusId) || groups.unfinished[0] || groups.waiting[0];
  const isUnfinished = Boolean(current && groups.unfinished.some(item => item.id === current.id));
  const others = groups.unfinished.filter(item => item.id !== current?.id);
  const savedFields = current?.fields?.filter(field => field.value !== null && field.value !== undefined && field.value !== '') || [];
  const step = isUnfinished ? 0 : 1;
  const selectCurrent = (item: WorkspaceItem) => {
    setFocus({ key: focusKey, id: item.id });
    try { localStorage.setItem(focusKey, item.id); } catch { message.warning('当前选择已生效，浏览器暂时无法保存'); }
    requestAnimationFrame(() => heroHeading.current?.focus({ preventScroll: true }));
  };
  const recent = groups.recent.filter(item => item.id !== current?.id && (recentFilter === 'all' || item.views?.includes(recentFilter)));
  // The support widget may be shown without the continuation card.
  const waiting = groups.waiting.slice(0, 2);
  const showCatalog = () => setCatalogOpen(true);
  const openItem = (item: WorkspaceItem, view: 'initiated' | 'pending' | 'processed' = 'initiated') => navigate(workspaceItemRoute(item, view));
  const openRecentItem = (item: WorkspaceItem) => openItem(item, item.views?.includes('pending') ? 'pending'
    : item.views?.includes('processed') && !item.views.includes('initiated') ? 'processed' : 'initiated');
  const toggleFavorite = (form: BusinessForm) => {
    const id = formKey(form);
    const next = favorites.includes(id) ? favorites.filter(value => value !== id) : [...favorites, id];
    setFavoriteState({ key: favoriteKey, ids: next });
    try { localStorage.setItem(favoriteKey, JSON.stringify(next)); }
    catch { message.warning('常用已在当前页面生效，浏览器暂时无法保存偏好'); }
  };
  const filteredForms = useMemo(() => {
    const query = keyword.trim().toLocaleLowerCase();
    return forms.filter(form => (filter === 'all' || filter === 'favorites' && favorites.includes(formKey(form)) || submissionMode(form) === filter)
      && (!query || `${form.name} ${form.code}`.toLocaleLowerCase().includes(query)))
      .sort((a, b) => Number(favorites.includes(formKey(b))) - Number(favorites.includes(formKey(a))));
  }, [forms, keyword, filter, favorites]);
  const filterOptions = [{ value: 'all', label: '全部' }, { value: 'favorites', label: '常用' }, { value: 'approval', label: '申请审批' }, { value: 'direct', label: '普通填报' },
    ...(forms.some(form => form.can_create === false) ? [{ value: 'readonly', label: '仅查看' }] : [])];
  const formCards = (list: BusinessForm[]) => <div className="wh-form-grid">{list.map(form => <div className="wh-form-card" key={form.id}>
    <button className="wh-form-entry" type="button" onClick={() => navigate(form.route_path || `/program/${encodeURIComponent(form.code)}`)}>
      <span className="wh-icon"><FormOutlined /></span><span><strong>{form.name}</strong><small>{modeLabels[submissionMode(form)]}</small></span>
    </button><Tooltip title={favorites.includes(formKey(form)) ? '取消常用' : '设为常用'}><Button type="text" size="small" className={favorites.includes(formKey(form)) ? 'wh-star active' : 'wh-star'}
      icon={favorites.includes(formKey(form)) ? <StarFilled /> : <StarOutlined />} aria-label={`${favorites.includes(formKey(form)) ? '取消常用' : '设为常用'}：${form.name}`} aria-pressed={favorites.includes(formKey(form))} onClick={() => toggleFavorite(form)} /></Tooltip>
  </div>)}</div>;

  const modules: Record<string, ReactNode> = {
overview: (<nav className="wh-entry-overview" aria-label="工作空间快捷入口">
        <button type="button" className="wh-entry-metric wh-entry-activity" onClick={() => setActivityOpen(true)}>
          <span className="wh-entry-metric-label">近 7 日更新</span>
          <span className="wh-entry-metric-value">{overview.recentUpdates.length}<small>条记录</small></span>
          <span className="wh-entry-metric-link">查看动态 <ArrowRightOutlined /></span>
        </button>
        {oldestWaiting ? <button type="button" className="wh-entry-metric" onClick={() => openItem(oldestWaiting)}>
          <span className="wh-entry-metric-label">最久未更新的申请</span>
          <span className="wh-entry-metric-detail" title={oldestWaiting.title}>{oldestWaiting.title} · {overview.unchangedDays === 0 ? '不足 1' : overview.unchangedDays} 天未更新</span>
          <span className="wh-entry-metric-link">查看进展 <ArrowRightOutlined /></span>
        </button> : <div className="wh-entry-metric wh-entry-empty">
          <span>最久未更新的申请</span><span>暂无流转中的申请</span>
        </div>}
        {latestWork ? <button type="button" className="wh-entry-metric" onClick={() => openRecentItem(latestWork)}>
          <span className="wh-entry-metric-label">最近一次工作</span>
          <span className="wh-entry-metric-detail" title={latestWork.title}>{latestWork.title} · {itemDate(latestWork)}</span>
          <span className="wh-entry-metric-link">打开记录 <ArrowRightOutlined /></span>
        </button> : <div className="wh-entry-metric wh-entry-empty">
          <span>最近一次工作</span><span>暂无记录</span>
        </div>}
      </nav>),
continuation: (<div className="wh-feature-group">
          <article className="wh-feature" aria-labelledby="wh-current-title">
            <div className="wh-feature-head"><span className="wh-icon"><FormOutlined /></span><strong>{isUnfinished ? '继续工作' : current ? '继续跟进' : '我的工作'}</strong>
              {groups.unfinished.length > 0 && <small>{groups.unfinished.length} 项未完成</small>}{current && statusBadge(current)}
            </div>
            <h2 title={current?.title} id="wh-current-title" ref={heroHeading} tabIndex={-1}>{current?.title || '当前没有未完成的申请'}</h2>
            <p className="wh-feature-context">{current ? <>{itemLabel(current)}<span>更新于 {itemDate(current)}</span></> : '选择业务表单开始填报'}</p>
            {current && <>
              <ol className="wh-steps" aria-label="申请阶段">{['填写信息', '提交审核', '审核完成'].map((label, i) => <li key={label} className={i === step ? 'current' : i < step ? 'done' : ''} aria-current={i === step ? 'step' : undefined}><span>{i < step ? <CheckOutlined /> : i + 1}</span>{label}</li>)}</ol>
              <div className="wh-context-note"><span>{isUnfinished ? '下一步' : '当前进展'}</span><strong>{isUnfinished ? current.status === 'returned' ? '查看退回意见，修改后重新提交' : '继续完善申请，确认后提交审核' : displayNode(current) || '申请正在审核中，可查看流转详情'}</strong></div>
              {savedFields.length > 0 && <div className="wh-snapshot">{savedFields.slice(0, 2).map((field, i) => <span key={`${field.label}-${i}`}><small>{field.label}</small><strong title={fieldValue(field.value)}>{fieldValue(field.value)}</strong></span>)}</div>}
            </>}
            <footer className="wh-feature-footer">
              <Button type="primary" icon={<ArrowRightOutlined />} onClick={() => current ? openItem(current) : showCatalog()}>{current ? isUnfinished ? current.status === 'returned' ? '查看并修改' : '继续填写' : '查看进展' : '浏览业务表单'}</Button>
            </footer>
          </article>
          {others.length > 0 && <section className="wh-queue" aria-labelledby="wh-other-title">
            <div className="wh-section-head"><h2 id="wh-other-title">其他未完成工作 <span className="wh-count">{others.length}</span></h2><small>点击切换主卡片</small></div>
            <div className="wh-queue-list">{(unfinishedExpanded ? others : others.slice(0, 4)).map(item => <button type="button" key={item.id} onClick={() => selectCurrent(item)} aria-label={`切换到${item.title}`}><span className="wh-icon"><FormOutlined /></span><span><strong>{item.title}</strong><small>{itemLabel(item)} · {workspaceStatus(item, forms).label}</small></span><ArrowRightOutlined /></button>)}</div>
            {others.length > 4 && <Button type="link" size="small" onClick={() => setUnfinishedExpanded(value => !value)}>{unfinishedExpanded ? '收起列表' : '展开全部未完成工作'}</Button>}
          </section>}
        </div>),
recent: (<section className="wh-panel wh-recent-panel" aria-labelledby="wh-recent-title"><div className="wh-section-head"><h2 id="wh-recent-title"><ClockCircleOutlined /> 最近工作 <small>按更新时间</small></h2><Segmented size="small" aria-label="筛选最近工作" value={recentFilter} onChange={value => setRecentFilter(value as typeof recentFilter)} options={[{ label: '全部', value: 'all' }, { label: '我发起的', value: 'initiated' }, { label: '我已处理的', value: 'processed' }]} /></div>
        {recent.length ? <div className="wh-recent-list">{recent.slice(0, 5).map(item => <button type="button" key={item.id} className="wh-recent-item" onClick={() => openRecentItem(item)}><span className="wh-icon"><FormOutlined /></span><span className="wh-recent-info"><strong>{item.title}</strong><small>{itemLabel(item)}</small></span><span className="wh-recent-end">{statusBadge(item)}<time>{itemDate(item)}</time></span><ArrowRightOutlined /></button>)}</div> : <div className="wh-recent-empty"><ClockCircleOutlined /><span>暂无其他工作记录</span></div>}
        <footer className="wh-panel-footer"><Button type="link" size="small" onClick={() => navigate(`/workflow?tab=${recentFilter}`)}>查看全部记录 <ArrowRightOutlined /></Button></footer>
      </section>),
support: (<aside className="wh-support">
          <section><div className="wh-section-head"><h2>需要我处理 <span className="wh-count">{groups.pending.length}</span></h2><Button type="link" size="small" aria-label="查看全部待审批" onClick={() => navigate('/workflow?tab=pending')}>全部 <ArrowRightOutlined /></Button></div>
            {groups.pending.length ? groups.pending.slice(0, 2).map(item => <button type="button" key={item.id} className="wh-side-item" onClick={() => openItem(item, 'pending')}><span className="wh-icon"><BellOutlined /></span><span><strong>{item.title}</strong><small>{itemLabel(item)} · {workspaceStatus(item, forms).label}</small></span><ArrowRightOutlined /></button>) : <div className="wh-quiet"><CheckOutlined /><span>暂时没有需要处理的审批</span></div>}
          </section>
          <section className="wh-waiting"><div className="wh-section-head"><h2>我发起的 <span className="wh-count">{groups.initiated.length}</span></h2><Button type="link" size="small" aria-label="查看我发起的全部记录" onClick={() => navigate('/workflow?tab=initiated')}>全部 <ArrowRightOutlined /></Button></div>
            {waiting.length > 0 && <p className="wh-waiting-count">审核中 {groups.waiting.length} 项</p>}
            {waiting.length ? waiting.map(item => <button className="wh-side-item" type="button" key={item.id} onClick={() => openItem(item)}><span className="wh-dot" /><span><strong>{item.title}</strong><small>{displayNode(item) || workspaceStatus(item, forms).label}</small></span><ArrowRightOutlined /></button>) : <div className="wh-side-empty">暂无审核中的申请</div>}
          </section>
          <button className="wh-processed" type="button" onClick={() => navigate('/workflow?tab=processed')}><span><CheckOutlined /> 我已处理的</span><strong>{groups.processed.length}</strong><ArrowRightOutlined /></button>
        </aside>),
forms: (<section className="wh-panel wh-forms-panel" aria-labelledby="wh-forms-title" ><div className="wh-section-head"><h2 id="wh-forms-title"><AppstoreOutlined /> 业务表单</h2><Button type="link" size="small" onClick={showCatalog}>查看全部 <ArrowRightOutlined /></Button></div>
        <div className="wh-form-toolbar"><Segmented size="small" aria-label="按提交方式筛选表单" value={filter} options={filterOptions} onChange={value => setFilter(value as FormFilter)} /><Input prefix={<SearchOutlined />} allowClear placeholder="搜索表单名称或编码" aria-label="搜索业务表单" value={keyword} maxLength={100} onChange={event => setKeyword(event.target.value)} /></div>
        {filteredForms.length ? formCards(filteredForms.slice(0, 6)) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={filter === 'favorites' && !keyword ? '还没有常用表单，点击星标即可收藏' : '没有匹配的业务表单'}><Button size="small" onClick={() => { setKeyword(''); setFilter('all'); }}>查看全部表单</Button></Empty>}
        <footer className="wh-panel-footer"><small>星标固定常用入口 · {filteredForms.length > 6 ? `显示前 6 个，共 ${filteredForms.length} 个` : `${filteredForms.length} 个表单`}</small>{filteredForms.length > 6 && <Button type="link" size="small" onClick={showCatalog}>展开全部表单 <ArrowRightOutlined /></Button>}</footer>
      </section>),
  };
  const renderWorkspaceWidget = (widget: PageWidget) => <div className="workspace-home wh-canvas-module">
    {hasData ? modules[widget.workspaceModule || 'overview'] : refreshing && <Skeleton active />}
  </div>;
  return <div className="workspace-canvas-home">
    <header className="wh-canvas-intro"><div><h1>工作台</h1></div>
      <RefreshButton iconOnly type="text" busy={refreshing} onRefresh={loadWorkbench} aria-label="刷新工作台数据" />
    </header>
    {loadError && <Alert type={hasData ? 'warning' : 'error'} showIcon
      message={hasData ? '刷新失败，当前显示上次加载的工作台数据。' : '工作台数据加载失败'}
      action={<Button disabled={refreshing} onClick={() => void loadWorkbench()}>重试</Button>} />}
    {showTenantSetup && (
      <Alert type="info" showIcon message="设置工作区" description={(
        <Space direction="vertical" size={8}>
          <span>工作区还没有已发布的应用。可以先配置应用或添加成员。</span>
          <Space wrap>
            <Button type="primary" onClick={() => navigate('/studio/applications')}>配置应用</Button>
            <Button onClick={() => navigate('/admin/identity?tab=users')}>添加成员</Button>
          </Space>
        </Space>
      )} />
    )}
    {pageCode ? <ComponentPages pageCode={pageCode} workspace renderWorkspaceWidget={renderWorkspaceWidget} />
      : hasData ? <div className="workspace-home wh-page"><header className="wh-intro"><div><h1>我的工作台</h1><p>处理待办，查看工作进展。</p></div></header><div className="wh-custom-grid wh-custom-two">{Object.entries(modules).map(([key,node]) => <div key={key}>{node}</div>)}</div></div>
      : refreshing && <Skeleton active />}
    <Drawer title="近 7 日工作动态" open={activityOpen} onClose={() => setActivityOpen(false)} width={680} rootClassName="wh-activity-drawer">
      <p className="wh-catalog-copy">近 7 天有更新的记录 · 按最近更新时间排序，同一记录仅计一次。</p>
      {overview.recentUpdates.length ? <div className="wh-recent-list">{overview.recentUpdates.map(item => <button type="button" key={item.id} className="wh-recent-item" onClick={() => openRecentItem(item)}><span className="wh-icon"><FormOutlined /></span><span className="wh-recent-info"><strong title={item.title}>{item.title}</strong><small>{itemLabel(item)}</small></span><span className="wh-recent-end">{statusBadge(item)}<time>{itemDate(item)}</time></span><ArrowRightOutlined /></button>)}</div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="近 7 天暂无更新记录" />}
    </Drawer>
    <Drawer title={filter === 'favorites' ? '常用业务表单' : '业务表单'} open={catalogOpen} onClose={() => setCatalogOpen(false)} width={680} rootClassName="wh-catalog-drawer"><p className="wh-catalog-copy">选择业务表单，进入对应页面填写或查看。星标可固定常用入口。</p><div className="wh-form-toolbar"><Segmented aria-label="筛选业务入口" value={filter} options={filterOptions} onChange={value => setFilter(value as FormFilter)} /><Input prefix={<SearchOutlined />} allowClear placeholder="搜索表单名称或编码" aria-label="搜索全部业务表单" value={keyword} onChange={event => setKeyword(event.target.value)} maxLength={100} /></div>{filteredForms.length ? formCards(filteredForms) : <Empty description={filter === 'favorites' && !keyword ? '还没有常用表单，点击星标即可收藏' : '没有匹配的业务表单'} />}</Drawer>
  </div>;
}

export default function WorkspacePage({ showTenantSetup }: { showTenantSetup?: boolean }) {
  const user = useAuthStore(state => state.user);
  const identity = user ? JSON.stringify([user.tenant_id, user.id, user.is_admin, user.roles]) : '';
  const [binding, setBinding] = useState<{identity: string; code?: string}>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => deferEffect(() => {
    if (!identity) return;
    let current = true; setError('');
    (async () => {
      try {
        const response = user?.is_admin ? await api.post('/pages/workspace/home') : await api.get('/pages/workspace/home');
        if (current) setBinding({identity, code: response.data.code || undefined});
      } catch { if(current) setError('工作台画布加载失败，请重试'); }
    })();
    return () => { current = false; };
  }), [identity, attempt]);
  if (error) return <Alert type="error" showIcon message={error} action={<Button onClick={() => setAttempt(value => value + 1)}>重试</Button>} />;
  if (!binding || binding.identity !== identity) return <PageLoader />;
  return <WorkspaceContent key={identity} pageCode={binding.code} showTenantSetup={showTenantSetup} />;
}
