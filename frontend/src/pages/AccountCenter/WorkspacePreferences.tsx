import { useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { Button, Collapse, Radio, Select, Switch, message } from 'antd';
import { BellOutlined, DesktopOutlined, LayoutOutlined, MessageOutlined, RobotOutlined, SaveOutlined } from '@/components/Icon/ant';
import { THEME_CARDS, getThemeCard, themeCardCssVariables } from '../../theme/cards';
import ThemePalette from '../../components/ThemePalette';
import { useShellPreferences, type ShellPreferences } from '../../hooks/useShellPreferences';

const fields = ['density', 'sidebar', 'aiBubbleVisible', 'home', 'language', 'theme', 'layout'] as const;
type EditablePreferences = Pick<ShellPreferences, typeof fields[number]>;
const pick = (p: ShellPreferences): EditablePreferences => ({ density: p.density, sidebar: p.sidebar, aiBubbleVisible: p.aiBubbleVisible, home: p.home, language: p.language, theme: p.theme, layout: p.layout });
const densityLabels = { compact: '紧凑', standard: '标准', relaxed: '宽松' };
const layoutOptions = [
  { value: 'classic', label: '经典分栏', description: '导航与工作区并排' },
  { value: 'float', label: '悬浮画布', description: '工作区浮于导航之上' },
] as const;

function SettingRow({ title, description, stacked, children }: { title: string; description?: string; stacked?: boolean; children: ReactNode }) {
  return (
    <div className={`preferences-field${stacked ? ' is-stacked' : ''}`}>
      <div className="preferences-field-label">
        <strong>{title}</strong>
        {description && <p>{description}</p>}
      </div>
      <div className="preferences-field-control">{children}</div>
    </div>
  );
}

function SettingGroup({ title, description, icon, children }: { title: string; description?: string; icon: ReactNode; children: ReactNode }) {
  return (
    <section className="preferences-group" aria-label={title}>
      <header className="preferences-group-header">
        {icon}
        <h2>{title}</h2>
        {description && <p>{description}</p>}
      </header>
      {children}
    </section>
  );
}

function WorkspacePreview({ draft }: { draft: EditablePreferences }) {
  const [expanded, setExpanded] = useState(false);
  const card = getThemeCard(draft.theme);
  const layoutLabel = draft.layout === 'float' ? '悬浮画布' : '经典分栏';
  return <aside className={`preferences-preview${expanded ? ' is-expanded' : ''}`} aria-label="工作空间实时预览">
    <div className="preferences-preview-heading">
      <h2>工作空间预览</h2>
      <Button className="preferences-preview-toggle" type="text" size="small" aria-expanded={expanded} aria-controls="preferences-preview-mini" onClick={() => setExpanded(value => !value)}>{expanded ? '收起预览' : '展开预览'}</Button>
    </div>
    <div id="preferences-preview-mini" className={`preferences-mini preferences-mini-${draft.density} preferences-mini-${draft.sidebar} preferences-mini-${draft.layout}`} style={themeCardCssVariables(card) as CSSProperties} role="img" aria-label={`${card.name}，${layoutLabel}，${densityLabels[draft.density]}密度，菜单栏${draft.sidebar === 'expanded' ? '展开' : '折叠'}，AI 助手${draft.aiBubbleVisible ? '显示' : '隐藏'}`}>
      <div className="preferences-mini-rail" aria-hidden="true"><LayoutOutlined /><DesktopOutlined /><RobotOutlined /></div>
      <div className="preferences-mini-menu" aria-hidden="true"><b /><i /><i /><i /></div>
      <div className="preferences-mini-workspace" aria-hidden="true">
        <div className="preferences-mini-topbar">
          <b />
          <div><i />{draft.aiBubbleVisible && <MessageOutlined className="preferences-mini-ai" />}</div>
        </div>
        <div className="preferences-mini-content">
          <div className="preferences-mini-title">我的工作台<span>示例</span></div>
          <div className="preferences-mini-metrics"><div><span>待审批</span><strong>12</strong></div><div><span>进行中</span><strong>8</strong></div></div>
          <div className="preferences-mini-table">
            <div className="preferences-mini-table-head"><span>工作事项</span><span>状态</span></div>
            {['生产计划审核', '质量事件复核', '设备维护申请'].map(task => (
              <div className="preferences-mini-table-row" key={task}><span>{task}</span><i /></div>
            ))}
          </div>
        </div>
      </div>
    </div>
    <p className="preferences-preview-caption">{card.name} · {layoutLabel} · {densityLabels[draft.density]}密度</p>
    <Collapse ghost className="preferences-palette" items={[{ key: 'palette', label: '色板与设计规范', children: <ThemePalette card={card} /> }]} />
  </aside>;
}

export default function WorkspacePreferences() {
  const { preferences, updatePreferences, persisted } = useShellPreferences();
  const [state, setState] = useState(() => ({ baseline: pick(preferences), draft: pick(preferences) }));
  // Merge externally changed fields only when the user has not edited them.
  useEffect(() => {
    const next = pick(preferences);
    setState(previous => ({ baseline: next, draft: fields.reduce((draft, key) => ({ ...draft, [key]: previous.draft[key] === previous.baseline[key] ? next[key] : previous.draft[key] }), { ...previous.draft }) }));
  }, [preferences]);
  const { draft, baseline } = state;
  const changed = fields.filter(key => draft[key] !== baseline[key]);
  const update = <K extends keyof EditablePreferences>(key: K, value: EditablePreferences[K]) => setState(previous => ({ ...previous, draft: { ...previous.draft, [key]: value } }));
  const save = () => {
    const updates = Object.fromEntries(changed.map(key => [key, draft[key]])) as Partial<EditablePreferences>;
    const result = updatePreferences(updates);
    const applied = pick(result.preferences);
    setState({ baseline: applied, draft: applied });
    if (result.persisted) message.success('工作偏好已保存并应用');
    else message.warning('偏好已应用；浏览器存储不可用，刷新后可能无法保留');
  };
  return <section className="workspace-preferences" aria-label="工作偏好设置">
    <div className="preferences-scroll">
      <div className="preferences-layout"><div className="preferences-groups">
        <SettingGroup title="外观与布局" icon={<DesktopOutlined />}>
          <SettingRow title="颜色卡" stacked>
            <Radio.Group aria-label="颜色卡" value={draft.theme} onChange={event => update('theme', event.target.value)} className="preferences-choice-grid preferences-color-options">
              {THEME_CARDS.map(card => (
                <Radio.Button key={card.id} value={card.id} disabled={!card.available} title={card.description}>
                  <span className="preferences-theme-thumb" aria-hidden="true" style={{
                    '--thumb-rail': card.palette.rail,
                    '--thumb-side': card.palette.side,
                    '--thumb-canvas': card.palette.canvas,
                    '--thumb-surface': card.palette.surface,
                    '--thumb-accent': card.palette.accent,
                    '--thumb-border': card.palette.border,
                  } as CSSProperties}><i /><i /><i /></span>
                  <span className="preferences-choice-label">
                    <strong>{card.name}</strong>
                    {!card.available && <small>规划中</small>}
                  </span>
                </Radio.Button>
              ))}
            </Radio.Group>
          </SettingRow>
          <SettingRow title="布局" description="窄屏使用经典分栏" stacked>
            <Radio.Group aria-label="布局" value={draft.layout} onChange={event => update('layout', event.target.value)} className="preferences-choice-grid preferences-layout-options">
              {layoutOptions.map(option => (
                <Radio.Button key={option.value} value={option.value} title={option.description}>
                  <span className={`preferences-layout-thumb is-${option.value}`} aria-hidden="true"><i /><i /><i /></span>
                  <span className="preferences-choice-label"><strong>{option.label}</strong><small>{option.description}</small></span>
                </Radio.Button>
              ))}
            </Radio.Group>
          </SettingRow>
          <SettingRow title="显示密度">
            <Radio.Group aria-label="显示密度" optionType="button" buttonStyle="solid" value={draft.density} onChange={event => update('density', event.target.value)} options={[{ value: 'compact', label: '紧凑' }, { value: 'standard', label: '标准' }, { value: 'relaxed', label: '宽松' }]} />
          </SettingRow>
          <SettingRow title="默认菜单栏">
            <Radio.Group aria-label="默认菜单栏" optionType="button" buttonStyle="solid" value={draft.sidebar} onChange={event => update('sidebar', event.target.value)} options={[{ value: 'expanded', label: '展开' }, { value: 'collapsed', label: '折叠' }]} />
          </SettingRow>
        </SettingGroup>
        <SettingGroup title="工作习惯" icon={<LayoutOutlined />}>
          <SettingRow title="默认首页"><Select aria-label="默认首页" value={draft.home} onChange={value => update('home', value)} options={[{ label: '我的工作台', value: 'workspace' }, { label: '当前应用默认页', value: 'current-app' }, { label: '系统管理', value: 'system-admin' }]} /></SettingRow>
          <SettingRow title="界面语言"><Select aria-label="界面语言" value={draft.language} onChange={value => update('language', value)} options={[{ label: '简体中文', value: 'zh-CN' }, { label: 'English · 规划中', value: 'en-US', disabled: true }]} /></SettingRow>
          <SettingRow title="显示助手气泡" description="工作区的 AI 对话入口"><Switch aria-label="显示助手气泡" checked={draft.aiBubbleVisible} onChange={value => update('aiBubbleVisible', value)} /></SettingRow>
        </SettingGroup>
        <SettingGroup title="通知偏好预览" description="暂未接入通知配置" icon={<BellOutlined />}>
          <SettingRow title="待办与审批提醒"><Switch aria-label="待办与审批提醒预览" defaultChecked /></SettingRow>
          <SettingRow title="风险与质量预警"><Switch aria-label="风险与质量预警预览" defaultChecked /></SettingRow>
          <SettingRow title="数据任务运行结果"><Switch aria-label="数据任务运行结果预览" /></SettingRow>
        </SettingGroup>
      </div><WorkspacePreview draft={draft} /></div>
    </div>
    <footer className={`preferences-savebar${changed.length ? ' is-dirty' : ''}`}>
      <div className="preferences-savebar-inner">
        <div className="preferences-save-status" role="status" aria-live="polite">
          {changed.length ? `有 ${changed.length} 项未保存的更改` : persisted ? '当前偏好已应用' : '偏好已应用，刷新后可能无法保留'}
        </div>
        <div className="preferences-save-actions">
          {changed.length > 0 && <Button onClick={() => setState(previous => ({ ...previous, draft: { ...previous.baseline } }))}>还原更改</Button>}
          <Button type="primary" icon={<SaveOutlined />} disabled={!changed.length} onClick={save}>保存并应用</Button>
        </div>
      </div>
    </footer>
  </section>;
}
