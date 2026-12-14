import {Alert, Button, Input, InputNumber, Popconfirm, Select, Switch} from 'antd';
import {ArrowDownOutlined, ArrowUpOutlined, DeleteOutlined, PlusOutlined} from '@/components/Icon/ant';
import {PropertyGroup, PropertyRow} from '@/components/PropertyInspector';
import type {PlatformForm, PlatformFormField} from '@/services/api';
import {widgetSourceId, type PageDefinition} from './model';
import {
  addTreeNode, moveTreeNode, removeTreeNode, reparentTreeNode, treeMaxDepth, treeMaxNodes, treePath,
  type TreeEditor, type TreeNode, type TreeSettings,
} from './recordTree';
import './tree-properties.css';

interface TreeProps {
  settings: TreeSettings;
  onChange: (patch: Partial<TreeSettings>) => void;
}

export function TreeContent({settings, onChange}: TreeProps) {
  return <>
    <PropertyRow label="搜索框"><Switch size="small" checked={settings.search} onChange={search=>onChange({search})} /></PropertyRow>
    <PropertyRow label="全部展开与收起"><Switch size="small" checked={settings.folder} onChange={folder=>onChange({folder})} /></PropertyRow>
    <PropertyRow label="节点图标"><Switch size="small" checked={settings.icons} onChange={icons=>onChange({icons})} /></PropertyRow>
    <PropertyRow label="层级连接线"><Switch size="small" checked={settings.lines} onChange={lines=>onChange({lines})} /></PropertyRow>
    <PropertyRow label="显示节点值"><Switch size="small" checked={settings.keys} onChange={keys=>onChange({keys})} /></PropertyRow>
    <PropertyRow label={settings.mode==='manual'?'直接子节点数':'分组记录数'}>
      <Switch size="small" checked={settings.counts} onChange={counts=>onChange({counts})} />
    </PropertyRow>
    <PropertyRow label="层级缩进">
      <InputNumber min={12} max={40} precision={0} suffix="px" value={settings.indent} onChange={indent=>{if (indent!=null) onChange({indent});}} />
    </PropertyRow>
    <PropertyRow label="节点行高">
      <InputNumber min={28} max={56} precision={0} suffix="px" value={settings.height} onChange={height=>{if (height!=null) onChange({height});}} />
    </PropertyRow>
  </>;
}

export function TreeInteraction({settings,onChange}: TreeProps) {
  return <PropertyGroup title="树状交互" section="interaction" hint="节点选择在预览和浏览页面时生效。编辑时可在画布上选中自定义节点，修改其属性。">
    <PropertyRow label="默认展开">
      <Select<TreeSettings['level']> value={settings.level} onChange={level=>onChange({level})}
        options={[{value:'all',label:'全部展开'},{value:'none',label:'全部收起'},{value:'one',label:'展开第一层'},{value:'two',label:'展开前两层'}]} />
    </PropertyRow>
    <PropertyRow label="节点选择">
      <Select<TreeSettings['click']> value={settings.click} onChange={click=>onChange({click})}
        options={[{value:'one',label:'单选'},{value:'many',label:'多选'},{value:'toggle',label:'仅展开或收起'}]} />
    </PropertyRow>
    {settings.click!=='toggle'&&<PropertyRow label="可选范围">
      <Select<TreeSettings['scope']> value={settings.scope} onChange={scope=>onChange({scope})}
        options={[{value:'all',label:'所有节点'},{value:'leaf',label:'仅末级节点'}]} />
    </PropertyRow>}
    {settings.mode==='manual'&&<PropertyRow label="编辑时允许拖拽">
      <Switch size="small" checked={settings.draggable} onChange={draggable=>onChange({draggable})} />
    </PropertyRow>}
  </PropertyGroup>;
}

export function TreeNodes({settings,onChange,editor,disabled}: TreeProps & {editor?:TreeEditor; disabled:boolean}) {
  const {nodes} = settings;
  const selected = nodes.find(node=>node.id===editor?.selectedId) ?? nodes[0];
  const commit = (next:TreeNode[],id?:string) => {
    if (next===nodes) return;
    if (editor) editor.onChange(next,id);
    else onChange({nodes:next});
  };
  const add = (parentId:string|null,afterId?:string) => {
    const next = addTreeNode(nodes,parentId,afterId);
    const ids = new Set(nodes.map(node=>node.id));
    commit(next,next.find(node=>!ids.has(node.id))?.id);
  };
  if (!selected) return <PropertyGroup title="树状结构">
    <div className="component-tree-node-tools">
      <Button size="small" icon={<PlusOutlined />} onClick={()=>add(null)}>添加根节点</Button>
    </div>
  </PropertyGroup>;

  const edit = (patch:Partial<TreeNode>) => onChange({nodes:nodes.map(node=>node===selected?{...node,...patch}:node)});
  const siblings = nodes.filter(node=>node.parentId===selected.parentId);
  const index = siblings.indexOf(selected);
  const options = nodes.map(node=>{
    const path = treePath(nodes,node.id);
    return {label:path.map(item=>item.name.trim()||'未命名节点').join(' / '),value:node.id,
      depth:path.length,inBranch:path.some(item=>item.id===selected.id)};
  });
  const branch = options.filter(option=>option.inBranch);
  const depth = treePath(nodes,selected.id).length;
  const branchDepth = Math.max(...branch.map(option=>option.depth))-depth+1;
  const choice = ({label,value}:typeof options[number])=>({label,value});
  const parents = options.filter(option=>!option.inBranch && option.depth+branchDepth<=treeMaxDepth).map(choice);
  const full = nodes.length>=treeMaxNodes;
  const remove = () => {
    const remaining = removeTreeNode(nodes,selected.id);
    const next = siblings[index+1]?.id ?? siblings[index-1]?.id ?? selected.parentId ?? remaining[0]?.id;
    commit(remaining,next);
  };
  const missingValue = settings.click!=='toggle' && settings.manualTargetId && settings.send==='value' && !selected.value.trim();
  return <>
    <PropertyGroup title="树状结构" section="tree-structure" hint={`可在画布中拖拽节点或在这里指定上级。最多支持 ${treeMaxNodes} 个节点、${treeMaxDepth} 层。`}>
      <PropertyRow label="当前节点">
        <Select showSearch optionFilterProp="label" value={selected.id} options={options.map(choice)} disabled={disabled||!editor}
          onChange={id=>editor?.onSelect(id)} />
      </PropertyRow>
      <PropertyRow label="上级节点">
        <Select<string> showSearch optionFilterProp="label" value={selected.parentId??''}
          options={[{label:'根层级',value:''},...parents]}
          onChange={id=>commit(reparentTreeNode(nodes,selected.id,id||null),selected.id)} />
      </PropertyRow>
      <div className="component-tree-node-tools">
        <Button size="small" icon={<ArrowUpOutlined />} disabled={disabled||index===0}
          onClick={()=>commit(moveTreeNode(nodes,selected.id,siblings[index-1].id,'before'),selected.id)}>上移</Button>
        <Button size="small" icon={<ArrowDownOutlined />} disabled={disabled||index===siblings.length-1}
          onClick={()=>commit(moveTreeNode(nodes,selected.id,siblings[index+1].id,'after'),selected.id)}>下移</Button>
        <Popconfirm key={selected.id} title={branch.length>1?`删除当前节点和 ${branch.length-1} 个下级节点？`:'删除当前节点？'}
          okText="删除" cancelText="取消" okButtonProps={{danger:true,disabled}} onConfirm={remove}>
          <Button danger size="small" aria-label="删除当前节点" title="删除当前节点" icon={<DeleteOutlined />} />
        </Popconfirm>
      </div>
      <div className="component-tree-node-tools">
        <Button size="small" icon={<PlusOutlined />} disabled={disabled||full}
          onClick={()=>add(selected.parentId,selected.id)}>同级节点</Button>
        <Button size="small" icon={<PlusOutlined />} disabled={disabled||full||depth>=treeMaxDepth}
          onClick={()=>add(selected.id)}>子节点</Button>
      </div>
      {(full||depth>=treeMaxDepth)&&<p className="analytics-editor-help">
        {full?`已达到 ${treeMaxNodes} 个节点上限`:`当前节点位于第 ${treeMaxDepth} 层，不能再添加子节点`}
      </p>}
    </PropertyGroup>
    <PropertyGroup title="节点属性" section="tree-node" hint="禁用的节点仍在树中显示，浏览时不能选中。">
      <PropertyRow label="节点名称">
        <Input maxLength={100} value={selected.name} placeholder="填写节点名称" status={selected.name.trim()?undefined:'error'}
          onChange={event=>edit({name:event.target.value})} />
      </PropertyRow>
      <PropertyRow label="节点值" hint="选择按节点值联动时，使用这里的值匹配列表字段。">
        <Input maxLength={200} value={selected.value} placeholder={missingValue?'填写联动值':'可选'} status={missingValue?'error':undefined}
          onChange={event=>edit({value:event.target.value})} />
      </PropertyRow>
      {settings.icons&&<PropertyRow label="节点图标">
        <Select<NonNullable<TreeNode['icon']>> value={selected.icon??'auto'} onChange={icon=>edit({icon})}
          options={[{value:'auto',label:'自动'},{value:'folder',label:'文件夹'},{value:'tag',label:'标签'},
            {value:'package',label:'产品'},{value:'layers',label:'分类'},{value:'settings',label:'配件'}]} />
      </PropertyRow>}
      <PropertyRow label="禁用此节点">
        <Switch size="small" checked={Boolean(selected.disabled)} onChange={value=>edit({disabled:value})} />
      </PropertyRow>
    </PropertyGroup>
  </>;
}

function canMatch(field:PlatformFormField) {
  const control = String(field.ui_config?.controlType ?? field.control_type ?? '');
  return !field.archived && (field.searchable || field.sortable)
    && !['json','relation','boolean'].includes(field.field_type)
    && !['upload','relation','switch','subtable'].includes(control);
}

export function TreeLinks({settings,onChange,definition,sourceId,targetSource}: TreeProps & {
  definition:PageDefinition; sourceId?:number; targetSource?:{form?:PlatformForm; error?:string};
}) {
  const manual = settings.mode==='manual';
  const targetId = manual ? settings.manualTargetId : settings.fieldTargetId;
  const targets = definition.widgets.filter(item=>item.type==='record-list' && widgetSourceId(definition,item)!=null
    && (manual||widgetSourceId(definition,item)===sourceId));
  const fields = targetSource?.form?.fields?.filter(canMatch) ?? [];
  const changeTarget = (id?:string) => onChange(manual
    ? {manualTargetId:id??null,matchField:null}
    : {fieldTargetId:id??null});
  return <PropertyGroup title="数据联动" defaultOpen={false} hint="在预览中选择节点，查看输出和值对应的列表记录。">
    {settings.click==='toggle'
      ? <p className="analytics-editor-help">在「基本 → 树状交互」中启用单选或多选后，可配置联动。</p>
      : <>
        <PropertyRow label="输出内容">
          <Select<TreeSettings['send']> value={settings.send} onChange={send=>onChange({send})}
            options={[{value:'value',label:'节点值'},{value:'name',label:'节点名称'},{value:'path',label:'完整路径'}]} />
        </PropertyRow>
        <PropertyRow label="目标组件">
          <Select<string> showSearch allowClear optionFilterProp="label" value={targetId??undefined} placeholder="仅输出选中值"
            onChange={changeTarget} options={targets.map(target=>({value:target.id,label:target.title}))}
            notFoundContent={manual?'请先添加有业务来源的列表':'暂无同源业务列表'}
            labelRender={option=>option.label??'（目标已失效）'} />
        </PropertyRow>
        {targetId && (manual ? <>
          {targetSource?.form?.status==='published' ?
            <PropertyRow label="匹配字段" hint="请在目标列表的来源表单中启用字段搜索或排序。联动时按输出内容精确匹配。">
              <Select showSearch allowClear optionFilterProp="label" placeholder="选择列表字段" value={settings.matchField??undefined}
                options={fields.map(field=>({value:field.field_name,label:field.label}))}
                notFoundContent="暂无可匹配的字段" labelRender={option=>option.label??'（字段已失效）'}
                onChange={matchField=>onChange({matchField:matchField??null})} />
            </PropertyRow>
            : <Alert type={targetSource?.error?'warning':'info'} showIcon description={targetSource?.error}
                message={targetSource?.error?'加载目标列表字段失败':targetSource?.form?'请先发布目标列表的业务来源':'正在读取目标列表字段'} />}
          <PropertyRow label="包含下级节点">
            <Switch size="small" checked={settings.include} onChange={include=>onChange({include})} />
          </PropertyRow>
        </> : <p className="analytics-editor-help">按所选分组或记录筛选同源列表，仅包含树中已加载的记录。</p>)}
      </>}
  </PropertyGroup>;
}
