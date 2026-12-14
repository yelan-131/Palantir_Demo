import {ArrowRight, ChartColumn, Database, ListFilter, Network, Table2, Variable, Wrench} from 'lucide-react';
import {Link} from 'react-router-dom';
import {Icon} from '@/components/Icon';
import {useShellPageOwnsHeading} from '@/components/ShellPageTitle';
import {listWidgets} from '../ComponentPages/widgetRegistry';
import './style.css';

const componentIcons = {
  table: Table2,
  number: Variable,
  chart: ChartColumn,
  tree: Network,
  filter: ListFilter,
  database: Database,
};

export default function PluginManagement() {
  useShellPageOwnsHeading();
  const widgets = listWidgets(true);

  return (
    <div className="plugin-management">
      <header className="plugin-management-heading">
        <h1 className="ui-text-title">插件与扩展</h1>
        <p>查看内置组件的使用范围和 AI 添加支持。</p>
      </header>

      <section className="plugin-management-catalog" id="catalog" aria-labelledby="plugin-catalog-title">
        <div className="plugin-management-catalog-heading">
          <div>
            <h2 className="ui-text-section" id="plugin-catalog-title">组件目录</h2>
            <p>在「页面编辑」中添加组件并配置属性。</p>
          </div>
          <Link className="plugin-management-link plugin-management-primary-link" to="/studio/applications">
            应用与菜单 <Icon icon={ArrowRight} size={14} />
          </Link>
        </div>
        <table className="plugin-management-table" role="table" aria-labelledby="plugin-catalog-title">
          <thead role="rowgroup">
            <tr role="row">
              <th scope="col" role="columnheader">组件</th>
              <th scope="col" role="columnheader">使用范围</th>
              <th scope="col" role="columnheader">AI 添加</th>
            </tr>
          </thead>
          <tbody role="rowgroup">
            {widgets.map(widget => (
              <tr role="row" key={widget.type}>
                <td className="plugin-management-component-cell" role="cell">
                  <span className="plugin-management-component-icon"><Icon icon={componentIcons[widget.icon]} size={16} /></span>
                  <div>
                    <strong>{widget.title}</strong>
                    <p>{widget.description}</p>
                  </div>
                </td>
                <td className="plugin-management-metadata" role="cell">
                  <span className="plugin-management-mobile-label" aria-hidden="true">使用范围</span>
                  <span>{widget.workspaceOnly ? '仅工作台' : '页面与工作台'}</span>
                </td>
                <td className="plugin-management-metadata" role="cell">
                  <span className="plugin-management-mobile-label" aria-hidden="true">AI 添加</span>
                  <span>{widget.aiAddable ? '支持' : '仅手动'}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <nav className="plugin-management-related" aria-label="相关管理入口">
        <Link className="plugin-management-link" to="/admin/ai?tab=agent-registry">
          <Icon icon={Wrench} /> AI 技能与工具 <Icon icon={ArrowRight} size={14} />
        </Link>
        <Link className="plugin-management-link" to="/data-center/assets">
          <Icon icon={Network} /> 数据资产 <Icon icon={ArrowRight} size={14} />
        </Link>
      </nav>
    </div>
  );
}
