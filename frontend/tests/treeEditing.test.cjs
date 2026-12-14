const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');

function load(file) {
  const source = fs.readFileSync(path.join(__dirname, '../src/pages/ComponentPages', file + '.ts'), 'utf8');
  const {outputText} = ts.transpileModule(source, {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022}});
  const exports = {};
  vm.runInNewContext(outputText, {exports});
  return exports;
}

const {treeSettings, addTreeNode, reparentTreeNode, moveTreeNode, removeTreeNode, treeOutput, treeListFilters} = load('recordTree');
const {widgetSourceId, switchTreeMode, pendingDataCard, bindWidgetSource, reconcileTreeLinks,
  sharedFilterTargetOptions, canvasDataDefinition, pageDataSignature} = load('model');
const {widgetRegistry} = load('widgetRegistry');
const plain = value => JSON.parse(JSON.stringify(value));
const nodes = [
  {id:'a', parentId:null, name:'分类甲', value:'A'},
  {id:'a1', parentId:'a', name:'零件', value:'A1'},
  {id:'a2', parentId:'a', name:'配件', value:'A2'},
  {id:'b', parentId:null, name:'分类乙', value:'B'},
];
const tree = {type:'record-tree',id:'tree',dataBinding:{formId:3},groupByFields:['spec'],titleField:'name',
  treeSettings:{mode:'manual',nodes,manualTargetId:'list',fieldTargetId:'list',matchField:'category'}};
const list = {type:'record-list',id:'list'};
const filter = {type:'record-filter',id:'filter',targetWidgetIds:['list','tree'],standaloneFilter:true};
const page = {widgets:[tree, list, filter],sourceFormId:3};

test('blank pages start with an editable manual tree and older trees keep field grouping',()=>{
  const fresh = {type:'record-tree',id:'new',...widgetRegistry['record-tree'].defaults({filterFields:[]})};
  const empty = {widgets:[fresh]};
  assert.equal(treeSettings(fresh).mode,'manual');
  assert.ok(treeSettings(fresh).nodes.length>1);
  assert.equal(pendingDataCard(empty,fresh),undefined);
  assert.equal(canvasDataDefinition(empty),empty);
  assert.equal(treeSettings({...fresh,treeSettings:undefined}).mode,'fields');
  assert.equal(widgetSourceId(page,tree),undefined);
  assert.deepEqual(plain(sharedFilterTargetOptions(page,filter)),[list]);
});

test('changing modes retains both data configurations and removes incompatible incoming links',()=>{
  const fields = switchTreeMode(page,'tree','fields');
  assert.equal(widgetSourceId(fields,fields.widgets[0]),3);
  assert.deepEqual(fields.widgets[0].groupByFields,['spec']);
  assert.notEqual(pageDataSignature(fields),pageDataSignature(page));
  const manual = switchTreeMode(fields,'tree','manual');
  assert.equal(manual.widgets[0].treeSettings.nodes,nodes);
  assert.deepEqual(plain(manual.widgets[2].targetWidgetIds),['list']);
  assert.deepEqual(filter.targetWidgetIds,['list','tree']);
  assert.equal(switchTreeMode(manual,'tree','fields').widgets[0].titleField,'name');
  const rebound=bindWidgetSource(fields,'tree',7).widgets[0];
  assert.equal(rebound.treeSettings.fieldTargetId,null);
  assert.equal(rebound.treeSettings.manualTargetId,'list');
  assert.equal(rebound.treeSettings.nodes,nodes);
  for (const updated of [bindWidgetSource(fields,'list',7),reconcileTreeLinks({widgets:[tree]})]) {
    const settings = updated.widgets[0].treeSettings;
    assert.equal(settings.manualTargetId,null);
    assert.equal(settings.fieldTargetId,null);
    assert.equal(settings.matchField,null);
  }
});

test('manual edits preserve identity and branch order, prevent cycles and remove whole subtrees',()=>{
  const next = addTreeNode(nodes,'a','a1');
  assert.equal(next[2].parentId,'a');
  assert.equal(next[3].id,'a2');
  const moved = moveTreeNode(next,'a','b','into');
  assert.equal(treeOutput(moved,'a2','path'),'分类乙 / 分类甲 / 配件');
  assert.equal(moveTreeNode(moved,'b','a1','after'),moved);
  assert.equal(reparentTreeNode(moved,'b','a'),moved);
  assert.equal(moveTreeNode(moved,'a','a','before'),moved);
  assert.equal(moveTreeNode(moved,'a2','a1','before')[0].id,'a2');
  assert.deepEqual(plain(removeTreeNode(moved,'a')),[nodes[3]]);
  assert.equal(reparentTreeNode(moved,'a',null).at(-1).parentId,null);
  assert.equal(nodes[0].parentId,null);
  const deep=Array.from({length:12},(_,i)=>({id:String(i),parentId:i?String(i-1):null}));
  assert.equal(addTreeNode(deep,'11'),deep);
  const combined = [...deep,...nodes];
  assert.equal(moveTreeNode(combined,'a','10','into'),combined);
  assert.equal(moveTreeNode(combined,'a','9','into').at(-1).parentId,'9');
});

test('manual link uses configured output, includes optional descendants and deduplicates shared paths',()=>{
  const selected = {tree:[{id:'a'},{id:'a1'}]};
  const get = patch=>plain(treeListFilters([{...tree,treeSettings:{...tree.treeSettings,...patch}}],selected,'list').filters);
  assert.deepEqual(get({}),[{field:'category',op:'in',value:['A','A1','A2']}]);
  assert.deepEqual(get({include:false,send:'path'})[0].value,['分类甲','分类甲 / 零件']);
  assert.deepEqual(get({send:'name'})[0].value,['分类甲','零件','配件']);
  assert.deepEqual(get({click:'toggle'}),[]);
  assert.deepEqual(plain(treeListFilters([tree],selected,'other').filters),[]);
  assert.deepEqual(plain(treeListFilters([tree],{},'list').filters),[]);
});

test('field tree filters the linked list by unique loaded record ids and reports overflow',()=>{
  const widgets = switchTreeMode(page,'tree','fields').widgets;
  const selected = {tree:[{id:'group',recordIds:[42,43]},{id:'42',recordIds:[42]}]};
  assert.deepEqual(plain(treeListFilters(widgets,selected,'list').filters),[{field:'_record_id',op:'in',value:[42,43]}]);
  assert.match(treeListFilters(widgets,{tree:[{id:'g',recordIds:Array.from({length:1001},(_,i)=>i+1)}]},'list').error,/1000/);
});
