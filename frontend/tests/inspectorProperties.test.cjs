const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');const path=require('node:path');const vm=require('node:vm');const ts=require('typescript');
const React=require('react');const {renderToStaticMarkup}=require('react-dom/server');
function load(relative,resolve=require){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname,relative),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.ReactJSX,esModuleInterop:true}}).outputText,{exports,require:resolve});return exports;}
const {inspectorTabs,defaultInspectorTab}=load('../src/pages/ComponentPages/inspectorCapabilities.ts');
const keys=(type,sourceAvailable,open)=>Array.from(inspectorTabs(type,sourceAvailable,open),tab=>tab.key);
test('component tabs expose editing capabilities rather than irrelevant disabled entries',()=>{
 for(const type of ['metric','chart','record-filter','record-tree'])assert.deepEqual(keys(type,true),['basic','data']);
 assert.deepEqual(keys('record-list',true),['basic','data','form','flow']);
 assert.deepEqual(Array.from(inspectorTabs('record-list',true),tab=>tab.label),['基本','列表','录入','流程']);
 assert.deepEqual(keys('record-list',true,true),['basic','data','form','flow']);
 assert.deepEqual(keys('record-list',false),['basic','data']);
 assert.equal(defaultInspectorTab('record-list'),'data');
 assert.equal(defaultInspectorTab('record-tree'),'basic');
 assert.equal(inspectorTabs('record-list',false)[1].label,'列表');
 assert.equal(defaultInspectorTab('metric'),'basic');
 assert.equal(inspectorTabs('metric',false)[1].label,'数据');
 assert.deepEqual(keys('workspace',true),['basic']);
});
test('context-menu source editing retains source tabs so users can switch and exit',()=>{
 assert.deepEqual(keys('metric',true,true),['basic','data','form','flow']);
 assert.deepEqual(keys(undefined,false,true),['form','flow']);
});
const presentation=load('../src/pages/ComponentPages/presentation.ts');
const icons=load('../src/components/Icon/ant.tsx');
const inspector=load('../src/components/PropertyInspector/index.tsx',name=>name.endsWith('.css')?{}:name==='@/components/Icon/ant'?icons:require(name));
const Settings=load('../src/pages/ComponentPages/PresentationSettings.tsx',name=>name==='@/components/PropertyInspector'?inspector:name==='@/components/Icon/ant'?icons:name==='./presentation'?presentation:require(name)).default;
const marker=name=>React.createElement('span',{'data-test-property':name},name);
function render(header={}, recordList=false){return renderToStaticMarkup(React.createElement(Settings,{recordList,resolved:presentation.resolvePresentation({},{presentation:{header}}),onChange:()=>{},layout:marker('layout'),titleSettings:marker('title-options'),descriptionSettings:React.createElement(React.Fragment,null,marker('description-input'),marker('description-options')),actionSettings:marker('button-options')}));}
test('header text cards include their visibility switches and default to collapsed',()=>{
 const html=render();for(const name of ['layout','title-options','description-input','description-options','button-options'])assert.ok(html.includes(`data-test-property="${name}"`));
 const [,titleCard,descriptionCard]=html.split('class="component-toolbar-group component-text-settings"');
 assert.match(titleCard,/aria-expanded="false".*aria-label="显示标题".*hidden="".*data-test-property="title-options"/);
 assert.match(descriptionCard,/aria-expanded="false".*aria-label="显示说明".*hidden="".*data-test-property="description-input".*data-test-property="description-options"/);
 assert.ok(html.includes('布局与容器'));assert.ok(html.includes('容器跟随页面'));
 const hiddenTitle=render({titleVisible:false});assert.ok(!hiddenTitle.includes('data-test-property="title-options"'));assert.ok(hiddenTitle.includes('data-test-property="button-options"'));
 const hiddenDescription=render({descriptionVisible:false});assert.ok(!hiddenDescription.includes('data-test-property="description-options"'));assert.ok(!hiddenDescription.includes('data-test-property="description-input"'));
 const hiddenActions=render({actionsVisible:false});assert.ok(!hiddenActions.includes('data-test-property="button-options"'));
 const hiddenHeader=render({visible:false});for(const name of ['title-options','description-input','description-options','button-options'])assert.ok(!hiddenHeader.includes(`data-test-property="${name}"`));
});

test('business lists omit the internal title option while retaining content presentation controls', () => {
 assert.ok(render().includes('内容内标题'));
 const html = render({}, true);
 assert.ok(!html.includes('内容内标题'));
 for (const name of ['内容密度', '内容间距', '内部展示', '内容分隔线', '内容溢出']) assert.ok(html.includes(name));
});

test('the header follow switch copies current defaults on disable and clears only the header on enable', () => {
 const page = {style: {componentDefaults: {header: {padding: 24, actionsVisible: false}}}};
 const container = {radius: 8};
 const updates = [];
 const headerSwitch = value => {
  const tree = Settings({value, resolved: presentation.resolvePresentation(page, {presentation: value}), onChange: next => updates.push(next)});
  const header = tree.props.children.find(group => group?.props.title === '标题与操作区');
  return header.props.children.find(row => row?.props.label === '跟随页面').props.children.props;
 };
 const following = headerSwitch({container});
 assert.equal(following.checked, true);
 following.onChange(false);
 assert.equal(updates[0].header.padding, 24);
 assert.equal(updates[0].header.actionsVisible, false);
 assert.equal(updates[0].container, container);
 const independent = headerSwitch(updates[0]);
 assert.equal(independent.checked, false);
 independent.onChange(true);
 assert.equal(updates[1].header, null);
 assert.equal(updates[1].container, container);
});

test('a field override and its reset preserve inheritance for sibling appearance fields', () => {
 const page = {style: {componentDefaults: {container: {background: '#336699', padding: 24}}}};
 let value = {};
 const findRow = (node, label) => {
  if (!React.isValidElement(node)) return undefined;
  if (node.props.label === label) return node;
  return React.Children.toArray(node.props.children).map(child => findRow(child, label)).find(Boolean);
 };
 const control = label => findRow(Settings({
  value,
  resolved: presentation.resolvePresentation(page, {presentation: value}),
  onChange: next => { value = next; },
 }), label).props.children.props;

 const initialRadius = control('圆角');
 assert.equal(initialRadius.onReset, undefined);
 initialRadius.control.props.onChange(0);
 assert.deepEqual(Object.keys(value.container), ['radius']);
 assert.equal(value.container.radius, 0);
 assert.equal(presentation.resolvePresentation(page, {presentation: value}).container.background, '#336699');

 const backgroundActions = control('背景颜色').control.props.children;
 backgroundActions[1].props.onClick();
 assert.equal(value.container.background, null);
 assert.equal(presentation.resolvePresentation(page, {presentation: value}).container.background, null);
 control('背景颜色').onReset();
 assert.equal(presentation.resolvePresentation(page, {presentation: value}).container.background, '#336699');
 assert.equal(value.container.radius, 0);

 control('圆角').onReset();
 assert.equal(value.container, null);
});

const model=load('../src/pages/ComponentPages/model.ts');
const recordTree=load('../src/pages/ComponentPages/recordTree.ts');
const treeProperties=load('../src/pages/ComponentPages/TreeProperties.tsx', name=>{
 if (name==='./model') return model;
 if (name==='./recordTree') return recordTree;
 if (name==='@/components/PropertyInspector') return inspector;
 if (name==='@/components/Icon/ant') return icons;
 if (name.endsWith('.css')) return {};
 return require(name);
});
const widgetRegistry=load('../src/pages/ComponentPages/widgetRegistry.ts');
const businessComponents=load('../src/pages/ComponentPages/businessComponents.ts');
const widgetSourceImpact=load('../src/pages/ComponentPages/widgetSourceImpact.ts',name=>name==='./model'?model:require(name));
const analyticsAppearance=load('../src/pages/AppPrograms/analyticsWidgetAppearance.ts');
const metricEditor=()=>null;
const {default:Inspector,pageSections}=load('../src/pages/ComponentPages/Inspector.tsx', name => {
 if (name==='react') return {...React,useLayoutEffect(){},useRef(){return {current:undefined};},useState(){return [undefined,()=>{}];}};
 if (name==='./PresentationSettings') return Settings;
 if (name==='./presentation') return presentation;
 if (name==='@/components/PropertyInspector') return inspector;
 if (name==='@/components/Icon/ant') return icons;
 if (name==='./inspectorCapabilities') return {inspectorTabs};
 if (name==='./model') return model;
 if (name==='./recordTree') return recordTree;
 if (name==='./TreeProperties') return treeProperties;
 if (name==='./widgetRegistry') return widgetRegistry;
 if (name==='./businessComponents') return businessComponents;
 if (name==='./widgetSourceImpact') return widgetSourceImpact;
 if (name==='../AppPrograms/analyticsWidgetAppearance') return analyticsAppearance;
 if (name==='./ListConfigurationPreview') return {useListConfigurationPreview:()=>undefined};
 if (name==='./MetricCalculationEditor') return metricEditor;
 if (name==='./MetricTrial' || name==='./SharedMetricPicker') return ()=>null;
 if (name==='./ToolbarGroups') return {__esModule:true,default:()=>null,PropertySubgroup:({children})=>children};
 if (name.endsWith('.css')) return {};
 if (['./BusinessProperties','./FilterSchemes','@/components/OptionPicker','@/components/PropertyInspector/InspectorTabs'].includes(name)) return ()=>null;
 return require(name);
});

function collect(node) {
 if (!React.isValidElement(node)) return [];
 if (Object.values(treeProperties).includes(node.type)) return collect(node.type(node.props));
 return [node,...React.Children.toArray([node.props.children,node.props.actions,node.props.layout,node.props.contentSettings]).flatMap(collect)];
}

test('the add panel offers registered components in order and applies workspace scope', () => {
 const added = [];
 const buttons = workspace => collect(Inspector({
  panel:'add', tab:'basic', workspace, definition:{filterFields:[],roleIds:[],widgets:[]},
  fields:[], forms:[], roles:[], disabled:false, sourceOpen:false, sourceAvailable:false,
  onAdd:type=>added.push(type),
 })).filter(node=>node.type==='button'&&node.props['aria-label']?.startsWith('添加'));
 assert.deepEqual(buttons(false).map(node=>node.props['aria-label']), ['添加业务列表','添加指标卡','添加分组图表','添加树状视图','添加联动筛选']);
 buttons(false).find(node=>node.props['aria-label']==='添加树状视图').props.onClick();
 const workspaceButton = buttons(true).at(-1);
 assert.equal(workspaceButton.props['aria-label'], '添加工作台模块');
 workspaceButton.props.onClick();
 assert.deepEqual(added, ['record-tree','workspace']);
});

function widgetProperties(widget, {tab='basic', neighbors=[], sourceFormId=1, filterFields=[], publishedSource, forms=[], onChange, metricTrial, onPanel, onConfigureListFilter, treeEditor, treeTargetSource}={}) {
 const tree = Inspector({
  panel:'widget', tab, selected:widget.id, definition:{sourceFormId,filterFields,roleIds:[],widgets:[widget,...neighbors]},
  fields:[], forms, roles:[], disabled:false, sourceOpen:false, sourceAvailable:false, publishedSource, onChange, metricTrial, onPanel, onConfigureListFilter, treeEditor, treeTargetSource,
 });
 const properties = collect(tree);
 const editor = properties.find(node=>node.type===metricEditor);
 return editor ? [...properties,...collect(editor.props.renderSections(null,{}))] : properties;
}

test('record tree properties add and reorder distinct published fields without including approval status as a record title', () => {
 let tree = {id:'tree', type:'record-tree', title:'巡检树', groupByFields:['area']};
 const publishedSource = {form:{status:'published',runtime_approval_available:true,fields:[
  {field_name:'area',label:'区域'},
  {field_name:'shift',label:'班次'},
  {field_name:'old',label:'旧字段',archived:true},
 ]}};
 const properties = () => widgetProperties(tree,{tab:'data',publishedSource,onChange:next=>{tree=next.widgets[0];}});
 const select = label => properties().find(node=>node.props.label===label).props.children.props;
 const values = label => Array.from(select(label).options,option=>option.value);

 assert.deepEqual(values('分组字段'),['shift',businessComponents.APPROVAL_STATUS_FIELD]);
 assert.deepEqual(values('记录标题'),['area','shift']);
 select('分组字段').onChange('shift');
 properties().find(node=>node.props['aria-label']==='上移第 2 层').props.onClick();
 assert.deepEqual(Array.from(tree.groupByFields),['shift','area']);
 select('记录标题').onChange('area');
 assert.equal(tree.titleField,'area');
 collect(properties().find(node=>node.props.label==='第 1 层'))
  .find(node=>node.props['aria-label']==='第 1 层分组字段').props.onChange(undefined);
 assert.deepEqual(Array.from(tree.groupByFields),['area']);
});

test('tree Basic keeps common presentation, then tree interaction and component access', () => {
 let tree = {id:'tree',type:'record-tree',treeSettings:{mode:'manual',nodes:[]}};
 const basic = () => widgetProperties(tree,{onChange:next=>{tree=next.widgets[0];}});
 const field = label => basic().find(node=>node.props.label===label)?.props.children.props;
 assert.deepEqual(basic().filter(node=>node.type===inspector.PropertyGroup).map(node=>node.props.title),['基本信息','树状交互','组件访问']);
 const presentation = basic().find(node=>node.type===Settings);
 const content = collect(Settings(presentation.props)).find(node=>node.props.title==='内容');
 const options = collect(content).map(node=>node.props.label);
 for (const label of ['搜索框','全部展开与收起','节点图标','层级连接线','显示节点值','直接子节点数','层级缩进','节点行高']) {
  assert.ok(options.includes(label),label);
 }
 assert.equal(field('默认展开').value,'all');
 field('默认展开').onChange('two');
 field('层级缩进').onChange(28);
 field('编辑时允许拖拽').onChange(false);
 field('节点选择').onChange('toggle');
 assert.equal(field('可选范围'),undefined);
 assert.equal(tree.treeSettings.level,'two');
 assert.equal(tree.treeSettings.draggable,false);
 assert.equal(tree.treeSettings.indent,28);
 assert.equal(tree.treeSettings.mode,'manual');
 assert.ok(!widgetProperties(tree,{tab:'data'}).some(node=>node.props.label==='目标组件'));
 tree.treeSettings.mode='fields';
 assert.equal(field('编辑时允许拖拽'),undefined);
 assert.equal(field('分组记录数').checked,true);
});

test('manual nodes can be built, reordered and moved without a source and survive switching modes', () => {
 let tree = {id:'tree',type:'record-tree',groupByFields:['shift'],titleField:'code',treeSettings:{mode:'manual'}};
 const treeEditor = {
  onSelect(id){treeEditor.selectedId=id;},
  onChange(nodes,id){tree.treeSettings.nodes=nodes;treeEditor.selectedId=id;},
 };
 const props = () => widgetProperties(tree,{tab:'data',sourceFormId:null,treeEditor,onChange:next=>{tree=next.widgets[0];}});
 const field = label => props().find(node=>node.props.label===label)?.props.children.props;
 const button = name => props().find(node=>node.props.children===name).props;
 const mode = () => props().find(node=>node.props['aria-label']==='树状视图数据来源').props;
 assert.equal(field('业务来源'),undefined);
 assert.equal(mode().value,'manual');
 button('添加根节点').onClick();
 const root = treeEditor.selectedId;
 field('节点名称').onChange({target:{value:'阀门'}});
 button('子节点').onClick();
 const child = treeEditor.selectedId;
 field('节点名称').onChange({target:{value:'球阀'}});
 field('节点值').onChange({target:{value:'BALL'}});
 field('节点图标').onChange('package');
 field('禁用此节点').onChange(true);
 assert.equal(field('上级节点').value,root);
 assert.equal(field('当前节点').options.find(option=>option.value===child).label,'阀门 / 球阀');
 button('同级节点').onClick();
 const sibling = treeEditor.selectedId;
 assert.equal(button('下移').disabled,true);
 button('上移').onClick();
 assert.equal(button('上移').disabled,true);
 field('当前节点').onChange(root);
 assert.deepEqual(Array.from(field('上级节点').options,option=>option.value),['']);
 field('当前节点').onChange(child);
 assert.equal(field('节点值').value,'BALL');
 assert.equal(field('节点图标').value,'package');
 assert.equal(field('禁用此节点').checked,true);
 field('上级节点').onChange('');
 assert.equal(field('上级节点').value,'');
 mode().onChange('fields');
 assert.equal(mode().value,'fields');
 assert.equal(field('节点名称'),undefined);
 assert.ok(field('业务来源'));
 assert.deepEqual(tree.groupByFields,['shift']);
 assert.equal(tree.titleField,'code');
 mode().onChange('manual');
 assert.equal(field('节点名称').value,'球阀');
 field('当前节点').onChange(root);
 props().find(node=>node.props.title==='删除当前节点和 1 个下级节点？').props.onConfirm();
 assert.deepEqual(Array.from(tree.treeSettings.nodes,n=>n.id),[child]);
 assert.notEqual(treeEditor.selectedId,sibling);
});

test('tree links match queryable fields on a manual target and use same-source lists for field groups', () => {
 const neighbors = [
  {type:'record-list',id:'same',title:'明细'},
  {type:'record-list',id:'other',title:'配件',dataBinding:{formId:2}},
  {type:'chart',id:'chart',title:'趋势'},
 ];
 const fields = [
  {field_name:'code',searchable:true},{field_name:'name',sortable:true},{field_name:'note'},
  {field_name:'old',searchable:true,archived:true},{field_name:'file',sortable:true,control_type:'upload'},
  {field_name:'flag',searchable:true,field_type:'boolean'},{field_name:'lookup',searchable:true,field_type:'relation'},
  {field_name:'raw',searchable:true,field_type:'json'},
 ];
 let tree = {id:'tree',type:'record-tree',treeSettings:{mode:'manual',fieldTargetId:'same'}};
 const properties = () => widgetProperties(tree,{tab:'data',neighbors,treeTargetSource:{form:{id:2,status:'published',fields}},
  onChange:next=>{tree=next.widgets[0];}});
 const field = label => properties().find(node=>node.props.label===label)?.props.children.props;
 const values = label => Array.from(field(label).options,option=>option.value);
 assert.deepEqual(values('目标组件'),['same','other']);
 field('目标组件').onChange('other');
 assert.deepEqual(values('匹配字段'),['code','name']);
 field('匹配字段').onChange('code');
 field('输出内容').onChange('name');
 field('包含下级节点').onChange(false);
 assert.equal(tree.treeSettings.include,false);
 assert.equal(tree.treeSettings.matchField,'code');
 assert.equal(tree.treeSettings.send,'name');
 field('目标组件').onChange(undefined);
 assert.equal(tree.treeSettings.manualTargetId,null);
 assert.equal(tree.treeSettings.matchField,null);
 tree.treeSettings.mode='fields';
 assert.deepEqual(values('目标组件'),['same']);
 assert.equal(field('目标组件').value,'same');
 assert.equal(field('匹配字段'),undefined);
});

test('tree parent choices reject a branch that would exceed the depth limit', () => {
 const nodes = Array.from({length:recordTree.treeMaxDepth},(_,i)=>({
  id:'n'+i,parentId:i?'n'+(i-1):null,name:'层'+i,value:String(i),
 }));
 nodes.push({id:'branch',parentId:null,name:'分支',value:'a'},{id:'leaf',parentId:'branch',name:'叶子',value:'b'});
 const props = id => widgetProperties({id:'tree',type:'record-tree',treeSettings:{mode:'manual',nodes}},
  {tab:'data',treeEditor:{selectedId:id}});
 const options = props('branch').find(node=>node.props.label==='上级节点').props.children.props.options;
 assert.equal(options.at(-1).value,'n'+(recordTree.treeMaxDepth-3));
 assert.equal(props('n'+(recordTree.treeMaxDepth-1)).find(node=>node.props.children==='子节点').props.disabled,true);
});

test('charts and filters offer only field-generated trees as targets', () => {
 const neighbors = [
  {id:'manual',type:'record-tree',treeSettings:{mode:'manual'}},
  {id:'fields',type:'record-tree',groupByFields:['unit']},
 ];
 for (const [type,tab] of [['chart','basic'],['record-filter','data']]) {
  const props = widgetProperties({id:'source',type},{neighbors,tab});
  const targets = props.find(node=>node.props.label==='目标组件').props.children.props;
  assert.deepEqual(Array.from(targets.options,option=>option.value),['fields']);
 }
});

function pageProperties(definition, overrides={}) {
 return collect(Inspector({
  panel:'style', tab:'basic', definition,
  fields:[], forms:[], roles:[], disabled:false, sourceOpen:false, sourceAvailable:false,
  ...overrides,
 }));
}

const pageTabs = properties => properties.find(node => node.props['aria-label'] === '页面设置分类').props;

test('list properties link to same-source canvas filters independently of the inline filter toggle', () => {
 const list = {id:'list',type:'record-list',showFilters:false};
 const filter = {id:'filter',type:'record-filter',title:'班次筛选',targetWidgetIds:['list']};
 const otherSource = {...filter,id:'other',title:'其他来源',dataBinding:{formId:2}};
 const drilldown = {id:'chart',type:'chart',title:'查看明细',dimension:'shift',interaction:'drilldown',targetWidgetIds:['list']};
 const calls = [];
 const properties = widgetProperties(list,{tab:'data',neighbors:[filter,otherSource,drilldown],filterFields:['shift'],
  onPanel:panel=>calls.push(panel),onConfigureListFilter:item=>calls.push(item.id)});
 const links = collect(properties.find(node=>node.props.label==='筛选联动'))
  .filter(node=>node.props.type==='link');
 assert.deepEqual(links.map(node=>node.props.children),['全局筛选','班次筛选']);
 links.forEach(node=>node.props.onClick());
 assert.deepEqual(calls,['filters','filter']);
});

test('a shared filter edits its fields and only offers same-source query targets', () => {
 const updates = [];
 const properties = widgetProperties({
  id:'filter',type:'record-filter',filterFields:['shift','status'],targetWidgetIds:['total','details','other-source'],
  filterSettings:{requiredFields:['shift'],showKeyword:false},
 }, {
  tab:'data',
  forms:[{id:1,name:'生产总览'}],
  neighbors:[
   {id:'total',type:'metric',title:'合计指标'},
   {id:'details',type:'record-list',title:'生产明细'},
   {id:'chart',type:'chart',title:'产量趋势'},
   {id:'other-filter',type:'record-filter',title:'另一个筛选'},
   {id:'other-source',type:'metric',title:'其他来源',dataBinding:{formId:2}},
  ],
  publishedSource:{form:{fields:[
   {field_name:'shift',label:'班次',searchable:true},
   {field_name:'status',label:'状态',sortable:true},
   {field_name:'unindexed',label:'无索引'},
   {field_name:'archived',label:'已归档',searchable:true,archived:true},
  ]}},
  onChange:definition=>updates.push(definition.widgets[0]),
 });
 const field = label => properties.find(node=>node.props.label===label).props.children.props;
 assert.equal(field('业务来源').children, '生产总览');
 assert.equal(field('业务来源').onChange, undefined);
 assert.deepEqual(Array.from(field('筛选字段').options, option=>option.value), ['shift','status']);
 assert.deepEqual(Array.from(field('目标组件').options, option=>option.value), ['total','details','chart']);
 assert.match(properties.find(node=>node.props.title==='移除此组件？').props.description, /发布页面后，2 个联动组件/);
 field('筛选字段').onChange(['status']);
 assert.deepEqual(updates[0].filterFields, ['status']);
 assert.deepEqual(updates[0].filterSettings.requiredFields, []);
 field('目标组件').onChange(['details']);
 assert.deepEqual(Array.from(updates[1].targetWidgetIds), ['details']);
 assert.equal(updates[1].standaloneFilter, true);
});

test('a new filter offers in-page targets before showing the source and filter fields', () => {
 const updates = [];
 const properties = widgetProperties({id:'filter',type:'record-filter',standaloneFilter:true}, {
  tab:'data',sourceFormId:null,forms:[{id:1,name:'生产数据'},{id:2,name:'质检记录'}],
  neighbors:[
   {id:'details',type:'record-list',title:'生产明细',dataBinding:{formId:1}},
   {id:'quality',type:'chart',title:'缺陷统计',dataBinding:{formId:2}},
   {id:'unbound',type:'metric',title:'未绑定的指标'},
  ],
  onChange:definition=>updates.push(definition.widgets[0]),
 });
 const targets = properties.find(node=>node.props.label==='目标组件').props.children.props;
 assert.deepEqual(Array.from(targets.options,option=>option.label), ['生产明细 · 生产数据','缺陷统计 · 质检记录']);
 assert.ok(!properties.some(node=>['业务来源','筛选字段'].includes(node.props.label)));
 targets.onChange(['quality']);
 assert.equal(updates[0].dataBinding.formId, 2);
 assert.deepEqual(Array.from(updates[0].targetWidgetIds), ['quality']);
});

test('record-only filter fields allow a tree and stop a chart from being added by target picker or bulk selection', () => {
 const updates = [];
 const properties = widgetProperties({
  id:'filter',type:'record-filter',filterFields:[businessComponents.APPROVAL_STATUS_FIELD],targetWidgetIds:['details'],
 }, {
  tab:'data',neighbors:[
   {id:'details',type:'record-list',title:'明细'},
   {id:'also-details',type:'record-list',title:'另一张明细'},
   {id:'tree',type:'record-tree',title:'巡检树'},
   {id:'chart',type:'chart',title:'产量图'},
  ],
  onChange:definition=>updates.push(definition.widgets[0]),
 });
 const targets = properties.find(node=>node.props.label==='目标组件').props.children.props;
 assert.equal(targets.options.find(option=>option.value==='tree').disabled, false);
 assert.equal(targets.options.find(option=>option.value==='chart').disabled, true);
 properties.find(node=>node.props.children==='全选同源组件').props.onClick();
 assert.deepEqual(Array.from(updates[0].targetWidgetIds), ['details','also-details','tree']);
});

test('statistical data uses one editor and limits its choices to published fields', () => {
 const chart = {id:'chart',type:'chart',aggregate:'sum',measure:'quantity',expression:'sum(quantity)'};
 const updates = [];
 const properties = widgetProperties(chart,{tab:'data',publishedSource:{form:{id:1,status:'published',fields:[
  {field_name:'quantity',field_type:'number',label:'数量'},
  {field_name:'archived',field_type:'number',label:'已归档',archived:true},
 ]}},onChange:definition=>updates.push(definition.widgets[0])});
 const editor = properties.find(node=>node.type===metricEditor);
 assert.ok(properties.some(node=>node.props.title==='指标口径'));
 assert.ok(!properties.some(node=>node.props.label==='备用统计方式'));
 assert.equal(editor.props.widget.expression, 'sum(quantity)');
 assert.deepEqual(Array.from(editor.props.fields,field=>field.field_name), ['quantity']);
 editor.props.onApply({expression:'sum(quantity) / count()',format:'percent'});
 assert.equal(updates[0].format, 'percent');
 const grouping = properties.find(node=>node.props.label==='分组字段').props.children.props;
 assert.equal(grouping.disabled, false);
 assert.deepEqual(Array.from(grouping.options,option=>option.value), ['quantity']);
 const unpublished = widgetProperties(chart,{tab:'data',publishedSource:{form:{id:1,status:'draft',fields:[]}}});
 assert.ok(!unpublished.some(node=>node.type===metricEditor));
 assert.equal(unpublished.find(node=>node.props.label==='分组字段').props.children.props.disabled,true);
});

test('percent precision and progress are local to the component, including for shared metrics', () => {
 const publishedSource = {form:{id:1,status:'published',fields:[]}};
 const labels = ['显示格式','显示单位','小数位','呈现方式','进度目标','阈值颜色'];
 for (const type of ['metric', 'chart']) {
  const widget = {id:'statistic',type,format:'percent',percentDisplay:'progress'};
  const expectedLabels = type === 'metric' ? ['显示格式','小数位','呈现方式','进度目标','阈值颜色'] : ['显示格式','小数位'];
  const basic = widgetProperties(widget);
  assert.ok(!basic.some(node=>labels.includes(node.props.label)));

  for (const shared of [{}, {sharedMetricId:'library-id',sharedMetricVersion:2}]) {
   const updates = [];
   const data = widgetProperties({...widget,...shared},{tab:'data',publishedSource,metricTrial:{},onChange:definition=>updates.push(definition.widgets[0])});
   const group = data.find(node=>node.props.title==='数值展示');
   assert.ok(data.indexOf(group)<data.findIndex(node=>node.props.title==='试算与预览'));
   const controls = collect(group).filter(node=>labels.includes(node.props.label));
   assert.deepEqual(controls.map(node=>node.props.label), expectedLabels);
   for (const {props} of controls) {
    const inheritsFromLibrary = props.label==='显示格式' || props.label==='阈值颜色';
    assert.equal(props.children.props.disabled, inheritsFromLibrary && Boolean(shared.sharedMetricId));
   }
   controls.find(node=>node.props.label==='小数位').props.children.props.onChange(0);
   assert.equal(updates[0].decimalPlaces, 0);
   if (type==='metric') {
    controls.find(node=>node.props.label==='进度目标').props.children.props.onChange(95);
    assert.equal(updates[1].percentTarget, 95);
   }
   const editor = data.find(node=>node.type===metricEditor);
   const stagedChanges = [];
   const picker = editor.props.renderSharedPicker({...widget,...shared},patch=>stagedChanges.push(patch));
   assert.equal(picker.props.version, shared.sharedMetricVersion);
   picker.props.onChange({sharedMetricId:'another', sharedMetricVersion:1});
   assert.deepEqual(stagedChanges,[{sharedMetricId:'another',sharedMetricVersion:1}]);
  }
 }
});

test('rank tables omit palette and chart-only height while series charts retain them', () => {
 const chart = {id:'chart',type:'chart',aggregate:'count'};
 for (const chartType of ['rank-table','bar']) {
  const properties = widgetProperties({...chart,chartType});
  for (const label of ['组件配色','图表高度']) {
   assert.equal(properties.some(node => node.props.label === label), chartType === 'bar');
  }
 }
});

test('component-specific display options share the list content section and access stays last', () => {
 for (const [type, labels] of [
  ['record-list', []],
  ['chart', ['图表类型', '组件配色']],
  ['metric', ['组件配色']],
  ['workspace', ['展示模块']],
 ]) {
  const properties = widgetProperties({id:'widget',type,title:'组件'});
  const presentation = properties.find(node => node.type === Settings);
  const groups = Settings(presentation.props).props.children;
  const content = groups.find(node => node?.props.title === '内容');
  const layout = groups.find(node => node?.props.title === '布局与容器');
  for (const label of labels) {
   assert.ok(collect(content).some(node => node.props.label === label), type + ' includes ' + label + ' under 内容');
   assert.ok(!collect(layout).some(node => node.props.label === label), type + ' omits ' + label + ' from layout');
  }
  assert.deepEqual(properties.filter(node => node.type === inspector.PropertyGroup).map(node => node.props.title),
   ['基本信息', ...(type === 'chart' ? ['图表交互'] : []), '组件访问']);
 }
});

test('page Basic uses the existing style tab and places names, layout, theme and defaults in peer groups', () => {
 const definition = {title:'生产总览',filterFields:[],roleIds:[],widgets:[],style:{componentGap:12,gridSize:44}};
 const updates = [];
 const properties = pageProperties(definition, {onChange:next=>updates.push(next)});
 const tabs = pageTabs(properties);
 assert.equal(tabs.activeKey, 'style');
 assert.deepEqual(Array.from(tabs.items, item => item.label), ['基本']);

 const groups = properties.filter(node => node.type === inspector.PropertyGroup);
 const [info, layout, theme] = groups;
 assert.deepEqual(groups.map(node => node.props.title), ['基本信息', '页面布局', '页面主题']);
 assert.notEqual(info.props.defaultOpen, false);
 assert.ok([layout, theme].every(node => node.props.defaultOpen === false));
 assert.deepEqual(collect(layout).filter(node=>node.type===inspector.PropertyRow).map(node=>node.props.label),
  ['组件间距', '方格尺寸', '刷新间隔']);
 assert.equal(collect(info).find(node=>node.props.label==='页面名称').props.children.props.value, definition.title);
 collect(layout).find(node=>node.props.label==='组件间距').props.children.props.onChange(20);
 assert.equal(updates[0].style.componentGap, 20);
 assert.equal(updates[0].style.gridSize, 44);

 const defaults = properties.find(node => node.type === Settings);
 assert.ok(groups.every(group => !collect(group).some(node=>node.type===Settings)));
 const [container, header, content] = Settings(defaults.props).props.children;
 assert.deepEqual([container, header, content].map(group=>group.props.title),
  ['组件默认容器', '组件默认标题与操作区', '组件默认内容']);
 collect(container).find(node=>node.props.label==='内边距').props.children.props.onChange(24);
 assert.equal(updates[1].style.componentDefaults.container.padding, 24);
 assert.equal(updates[1].style.componentGap, 12);
});

test('legacy page source and audience stay editable in Basic compatibility settings', () => {
 const definition = {title:'生产总览',sourceFormId:1,filterFields:['date'],roleIds:[2],widgets:[]};
 const updates = [];
 const properties = pageProperties(definition, {onChange:next=>updates.push(next)});
 assert.deepEqual(Array.from(pageTabs(properties).items, item=>item.label), ['基本', '筛选']);
 assert.ok(properties.some(node=>node.props.label==='筛选器布局'));

 const compatibility = properties.find(node=>node.type===inspector.PropertyGroup && node.props.title==='兼容设置');
 assert.equal(compatibility.props.defaultOpen, false);
 const compatibilityFields = collect(compatibility).filter(node=>node.type===inspector.PropertyRow);
 const source = compatibilityFields.find(node=>node.props.label==='默认业务来源').props.children.props;
 const access = compatibilityFields.find(node=>node.props.label==='页面访问角色').props.children.props;
 assert.equal(source.value, 1);
 assert.deepEqual(access.value, [2]);
 access.onChange([3]);
 assert.deepEqual({...updates[0]}, {...definition,roleIds:[3]});

 const reopened = pageProperties({...definition,sourceFormId:null,roleIds:[],filterFields:[]}, {
  panel:'compatibility', savedPageSource:true, savedPageAccess:true,
 });
 assert.equal(pageTabs(reopened).activeKey, 'style');
 const openGroup = reopened.find(node=>node.type===inspector.PropertyGroup && node.props.title==='兼容设置');
 assert.equal(openGroup.props.defaultOpen, true);
 assert.ok(collect(openGroup).some(node=>node.props.label==='默认业务来源'));
 assert.ok(collect(openGroup).some(node=>node.props.label==='页面访问角色'));
});

test('a page with a default source can add its first global filter through page settings', () => {
 const definition = {title:'生产总览',sourceFormId:1,filterFields:[],roleIds:[],widgets:[]};
 const panels = [];
 const properties = pageProperties(definition, {onPanel:next=>panels.push(next)});
 assert.deepEqual(Array.from(pageTabs(properties).items, item=>item.label), ['基本']);
 assert.ok(!properties.some(node=>node.props.label==='页面访问角色'));
 assert.ok(!pageSections(false).some(item=>item.key==='filters'));
 assert.ok(pageSections(true).some(item=>item.key==='filters'));
 properties.find(node=>node.props.label==='全局筛选').props.children.props.onClick();
 assert.deepEqual(panels, ['filters']);

 const updates = [];
 const filters = pageProperties(definition, {panel:'filters',onChange:next=>updates.push(next)});
 assert.equal(pageTabs(filters).activeKey, 'filters');
 assert.deepEqual(Array.from(pageTabs(filters).items, item=>item.label), ['基本', '筛选']);
 filters.find(node=>node.props.label==='筛选字段').props.children.props.onChange(['date']);
 assert.deepEqual({...updates[0]}, {...definition,filterFields:['date']});
});

test('a chart offers global filter setup only for the page default source', () => {
 const chart = {id:'chart',type:'chart',dimension:'date',dataBinding:{formId:2}};
 for (const sourceFormId of [null, 1, 2]) {
  const properties = widgetProperties(chart, {sourceFormId});
  assert.ok(properties.some(node=>node.props.label==='目标组件'));
  assert.equal(properties.some(node=>node.props.message==='请将分组字段加入全局筛选'), sourceFormId===2);
 }
});
