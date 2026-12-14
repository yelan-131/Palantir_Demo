import ShortFormDrawer from '@/components/ShortFormDrawer';
import { useFormChanges } from '@/hooks/useDiscardChanges';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { BookOpen, Ellipsis, History, House, Workflow } from 'lucide-react';
import { Button, Card, ConfigProvider, Empty, Form, Input, Select, Space, Switch, Tag, Tooltip, Typography } from 'antd';
import AccountMenu, { type AccountMenuUser } from '../AccountMenu';
import { AppIcon, Icon, type IconSize } from '../Icon';
import { useShellPreferences } from '../../hooks/useShellPreferences';
import { useThemeCard } from '../../theme/ThemeCardProvider';

export interface ShellApplication {
  id: number;
  name: string;
  code: string;
  description?: string;
  icon?: string;
  default_route: string;
  status: string;
  is_pinned?: boolean;
}

/** Choices offered for personal app entries; values stay in the stored Ant Design naming. */
export const shellIcons: Record<string, string> = {
  HomeOutlined: '首页', FolderOutlined: '空间', FormOutlined: '表单', ClockCircleOutlined: '任务', AppstoreOutlined: '应用',
  DashboardOutlined: '看板', DatabaseOutlined: '数据', ToolOutlined: '工具', SafetyCertificateOutlined: '质量',
  ShopOutlined: '供应链', CheckOutlined: '流程', BookOutlined: '知识',
};
export function shellIcon(name?: string, size: IconSize = 16) { return <AppIcon name={name} size={size} />; }

export const fixedShellApps = [
  { id: 'home', name: '工作台', icon: 'HomeOutlined', path: '/' },
  { id: 'workflow', name: '流程与待办', icon: 'CheckOutlined', path: '/workflow' },
  { id: 'scheduler', name: '日常任务', icon: 'ClockCircleOutlined', path: '/scheduler' },
  { id: 'more', name: '更多', icon: '', path: '/more' },
];

export interface LibraryApp {
  id: string;
  name: string;
  icon?: string;
  path: string;
  description?: string;
  pinned: boolean;
  application?: ShellApplication;
}

export function useApplicationLibrary(applications: ShellApplication[]) {
  const { preferences } = useShellPreferences();
  return useMemo<LibraryApp[]>(() => [
    ...applications.map(app => ({ id: `app:${app.id}`, name: app.name, icon: app.icon, path: app.default_route || '/', description: app.description || app.code, pinned: Boolean(app.is_pinned), application: app })),
  ].map(app => ({ ...app, name: preferences.appOverrides[app.id]?.label || app.name, icon: preferences.appOverrides[app.id]?.icon || app.icon, pinned: preferences.appOverrides[app.id]?.pinned ?? app.pinned })), [applications, preferences.appOverrides]);
}

interface ApplicationRailProps {
  library: LibraryApp[];
  onOpen: (app: LibraryApp) => void;
  activeKey: string;
  user: AccountMenuUser | null;
  onLogout: () => void;
  onHome: () => void;
}

export function ApplicationRail({ library, onOpen, activeKey, user, onLogout, onHome }: ApplicationRailProps) {
  const navigate = useNavigate();
  const { canonTheme } = useThemeCard();
  const fixedIcons: Record<string, React.ReactNode> = { home: <Icon icon={House} size={20} />, workflow: <Icon icon={Workflow} size={20} />, scheduler: <Icon icon={History} size={20} />, more: <Icon icon={Ellipsis} size={20} /> };
  const railButton = (id: string, name: string, icon: React.ReactNode, onClick: () => void) => (
    <Tooltip
      key={id}
      title={name}
      placement="right"
      align={{ offset: [12, 0] }}
      trigger={['hover', 'focus']}
      mouseEnterDelay={0.25}
      mouseLeaveDelay={0}
      arrow={false}
      classNames={{ root: 'shell-rail-hint', body: 'shell-rail-tooltip' }}
    >
      <button type="button" className={`shell-rail-button ${activeKey === id ? 'is-active' : ''}`} aria-label={name} aria-current={activeKey === id ? 'page' : undefined} onClick={onClick}>
        <span className="shell-rail-icon" aria-hidden="true">{icon}</span>
      </button>
    </Tooltip>
  );
  return <ConfigProvider theme={canonTheme}><nav className="shell-app-rail" aria-label="应用栏">
    <span className="shell-rail-brand" title="ManuFoundry" aria-hidden="true">MF</span>
    <div className="shell-rail-scroll">
      {fixedShellApps.filter(app => app.id !== 'more').map(app => railButton(app.id, app.name, fixedIcons[app.id], () => app.id === 'home' ? onHome() : navigate(app.path)))}
      {(library.length > 0 || user?.is_admin) && <span className="shell-rail-divider" aria-hidden="true" />}
      {library.slice().sort((a, b) => Number(b.pinned) - Number(a.pinned)).map(app => railButton(app.id, app.name, shellIcon(app.icon, 20), () => onOpen(app)))}
      {user?.is_admin && railButton('knowledge', '知识库', <Icon icon={BookOpen} size={20} />, () => navigate('/data-center/knowledge'))}
      {fixedShellApps.filter(app => app.id === 'more').map(app => railButton(app.id, app.name, fixedIcons[app.id], () => navigate(app.path)))}
    </div>
    <div className="shell-rail-user"><AccountMenu compact active={activeKey === 'account'} user={user} onNavigate={navigate} onLogout={onLogout} /></div>
  </nav></ConfigProvider>;
}

export function ApplicationLibrary({ library, onOpen }: { library: LibraryApp[]; onOpen: (app: LibraryApp) => void }) {
  const navigate = useNavigate();
  const { preferences, updatePreferences } = useShellPreferences();
  const [editing, setEditing] = useState<LibraryApp>();
  const [query, setQuery] = useState('');
  const [form] = Form.useForm();
  const { dirty, track, capture } = useFormChanges();
  useEffect(() => {
    if (!editing) return;
    form.setFieldsValue({ label: editing.name, icon: editing.icon && shellIcons[editing.icon] ? editing.icon : 'AppstoreOutlined', pinned: editing.pinned });
    capture(form.getFieldsValue(true));
  }, [editing, form, capture]);
  const filtered = library.filter(app => `${app.name} ${app.description || ''}`.toLowerCase().includes(query.toLowerCase()));
  const save = async () => {
    if (!editing) return;
    let values;
    try { values = await form.validateFields(); } catch { return; }
    updatePreferences({ appOverrides: { ...preferences.appOverrides, [editing.id]: { label: values.label.trim(), icon: values.icon, pinned: values.pinned } } });
    setEditing(undefined);
  };
  return <section className="shell-library-page">
    <p className="page-intro">从左侧主菜单切换业务应用，常用应用优先显示。</p>
    <Input.Search aria-label="搜索应用" placeholder="搜索应用名称或用途" value={query} onChange={event => setQuery(event.target.value)} allowClear className="shell-library-search" />
    {filtered.length ? <div className="shell-library-grid">{filtered.map(app => <Card key={app.id} className="shell-library-card"><div className="shell-library-card-top"><span className="shell-library-icon">{shellIcon(app.icon, 20)}</span><Tag>{app.pinned ? '常用应用' : '业务应用'}</Tag></div><Typography.Title level={4}>{app.name}</Typography.Title><Typography.Paragraph type="secondary">{app.description}</Typography.Paragraph><div className="shell-library-actions"><Button aria-label={`${app.pinned ? '自定义' : '设为常用'} · ${app.name}`} onClick={() => setEditing({ ...app, pinned: true })}>{app.pinned ? '自定义' : '设为常用'}</Button><Button type="text" aria-label={`打开${app.name}`} onClick={() => onOpen(app)}>打开 →</Button></div></Card>)}</div> : <Empty description="没有匹配的应用" />}
    <ShortFormDrawer title="自定义应用入口" open={Boolean(editing)} dirty={dirty} onClose={() => setEditing(undefined)} onSubmit={save}>
      <Form form={form} layout="vertical" onValuesChange={(_, values) => track(values)}><Form.Item name="label" label="显示名称" rules={[{ required: true, whitespace: true, message: '请输入应用名称' }, { max: 32 }]}><Input maxLength={32} /></Form.Item><Form.Item name="icon" label="应用图标"><Select options={Object.entries(shellIcons).map(([value, label]) => ({ value, label: <Space>{shellIcon(value)}{label}</Space> }))} /></Form.Item><Form.Item name="pinned" label="在主菜单优先显示" valuePropName="checked"><Switch /></Form.Item></Form>
      <Typography.Text type="secondary">仅调整你的应用入口显示，业务应用配置与权限仍沿用现有设置。</Typography.Text>
    </ShortFormDrawer>
  </section>;
}
