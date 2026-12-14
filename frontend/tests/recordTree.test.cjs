const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src/pages/ComponentPages', file), 'utf8');
  const code = ts.transpileModule(source, {compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
  }}).outputText;
  const exports = {};
  vm.runInNewContext(code, {exports, AbortController, require: name => imports[name] ?? require(name)});
  return exports;
}

// Keep state between explicit renders and run the record request when its inputs change.
function harness(listPlatformDynamicRecords) {
  const states = new Map();
  let cursor, current;
  const react = {
    useMemo: fn => fn(),
    useRef: initial => react.useState({current: initial})[0],
    useState(initial) {
      const state = states.get(current);
      const i = cursor++;
      if (!(i in state)) state[i] = typeof initial === 'function' ? initial() : initial;
      return [state[i], value => {state[i] = typeof value === 'function' ? value(state[i]) : value;}];
    },
    useEffect(fn, deps) {
      const state = states.get(current);
      const i = cursor++;
      const previous = state[i];
      if (!previous || deps.some((dep, i) => dep !== previous[i])) fn();
      state[i] = deps;
    },
  };
  const api = {listPlatformDynamicRecords, approvalStatusLabels: {approved: '已通过'}};
  const tree = load('recordTree.ts');
  const widget = load('RecordTreeWidget.tsx', {
    react, '@/services/api': api, './record-tree-widget.css': {}, './recordTree': tree,
    '@/components/Icon/ant': new Proxy({}, {get: () => 'i'}),
    '@/utils/formControls': load('../../utils/formControls.ts'), './businessComponents': load('businessComponents.ts'),
  }).default;
  const renderer = load('RecordTreeRenderer.tsx', {
    react, '@/services/api': api, '@/services/errorDiagnostics': {}, '../DynamicPage': 'details',
    './RecordTreeWidget': widget, './recordTree': tree, antd: {Button: 'button', Spin: 'span', Alert: 'aside'},
  }).default;
  return {widget, renderer, render(component, props) {
    current = component;
    cursor = 0;
    if (!states.has(component)) states.set(component, []);
    return component(component === widget ? {settings: tree.treeSettings({}), ...props} : props);
  }};
}

const collect = node => React.isValidElement(node)
  ? [node, ...React.Children.toArray(node.props.children).flatMap(collect)] : [];
const elements = (tree, className) => collect(tree).filter(node => node.props.className?.split(' ').includes(className));
const labels = tree => elements(tree, 'record-tree-name').map(node => elements(node, 'record-tree-label')[0].props.title);
const fields = [{field_name: 'unit', field_type: 'enum', enum_values: {pc: '件'}}, {field_name: 'code', visible_in_list: true}];
const manual = {
  mode: 'manual', nodes: [
    {id:'a', parentId:null, name:'家用', value:'HOME'},
    {id:'b', parentId:'a', name:'球阀', value:'BALL', icon:'package'},
    {id:'c', parentId:'a', name:'蝶阀', value:'BUTTERFLY', disabled:true},
    {id:'d', parentId:null, name:'商用', value:'WORK'},
  ],
};

function manualHarness(settings = {}, treeEditor) {
  const {widget, renderer, render} = harness(() => assert.fail('manual trees must not request business records'));
  let selection = [];
  const tree = () => {
    const root = render(renderer, {
      widget: {treeSettings: {...manual, ...settings}}, editingCanvas: Boolean(treeEditor), treeEditor,
      treeSelection: selection, onTreeSelect: next => { selection = next; },
    });
    assert.equal(root.type, widget);
    return render(root.type, root.props);
  };
  return {tree, selection: () => Array.from(selection, item => item.output)};
}

test('manual nodes edit in the canvas without any source, including disabled nodes and the empty tree', () => {
  const editor = {
    selectedId: 'b',
    onSelect(id) { this.selectedId = id; },
    onChange(nodes, id) { this.change = {nodes, id}; },
  };
  const {tree} = manualHarness({}, editor);
  assert.deepEqual(labels(tree()), ['家用', '球阀', '蝶阀', '商用']);
  const buttons = elements(tree(), 'record-tree-name');
  assert.equal(buttons[1].props['aria-pressed'], true);
  assert.equal(buttons[2].props.disabled, false);
  buttons[2].props.onClick();
  assert.equal(editor.selectedId, 'c');
  const empty = manualHarness({nodes: []}, editor);
  assert.deepEqual(labels(empty.tree()), []);
  collect(empty.tree()).find(n => n.type === 'button').props.onClick();
  assert.equal(editor.change.nodes.length, 1);
  assert.equal(editor.change.id, editor.change.nodes[0].id);
  assert.equal(editor.change.nodes[0].parentId, null);
});

test('drag targets use the row edge or center and reject cycles and self moves', () => {
  const editor = {onChange(nodes, id) { this.change = {nodes, id}; }};
  const {tree} = manualHarness({}, editor);
  function drop(from, to, y) {
    delete editor.change;
    const event = {
      clientY:y, dataTransfer:{setData() {}, setDragImage() {}},
      currentTarget:{getBoundingClientRect: () => ({top:0, height:40})},
      stopPropagation() {}, preventDefault() {},
    };
    elements(tree(), 'record-tree-grip')[from].props.onDragStart(event);
    const row = elements(tree(), 'record-tree-row')[to];
    row.props.onDragOver(event);
    row.props.onDrop(event);
    return editor.change;
  }
  assert.equal(drop(0, 1, 20), undefined);
  assert.equal(drop(0, 0, 20), undefined);
  const child = drop(1, 3, 20);
  assert.equal(child.id, 'b');
  assert.equal(child.nodes.find(n => n.id === 'b').parentId, 'd');
  assert.deepEqual(Array.from(drop(2, 1, 2).nodes, n => n.id), ['a', 'c', 'b', 'd']);
  assert.deepEqual(Array.from(drop(1, 2, 38).nodes, n => n.id), ['a', 'c', 'b', 'd']);
  assert.equal(elements(manualHarness({draggable:false}, editor).tree(), 'record-tree-grip').length, 0);
});

test('search reveals matching nodes and ancestors without losing expansion, selection or the configured display', () => {
  const {tree, selection} = manualHarness({level:'none', keys:true, lines:false, indent:30, height:40, icons:false, counts:false});
  assert.deepEqual(labels(tree()), ['家用', '商用']);
  assert.equal(tree().props['data-lines'], false);
  assert.equal(tree().props.style['--record-tree-indent'], '30px');
  assert.equal(tree().props.style['--record-tree-row-height'], '40px');
  assert.equal(elements(tree(), 'record-tree-icon').length, 0);
  assert.equal(elements(tree(), 'record-tree-count').length, 0);
  assert.equal(elements(tree(), 'record-tree-key').length, 2);
  const search = value => collect(tree()).find(n => n.type === 'input').props.onChange({target:{value}});
  search('ball');
  assert.deepEqual(labels(tree()), ['家用', '球阀']);
  elements(tree(), 'record-tree-name')[1].props.onClick();
  assert.deepEqual(selection(), ['BALL']);
  search('不存在');
  assert.deepEqual(labels(tree()), []);
  search('');
  assert.deepEqual(labels(tree()), ['家用', '商用']);
  collect(tree()).find(n => n.props.children === '全部展开').props.onClick();
  assert.equal(elements(tree(), 'record-tree-name')[1].props['aria-pressed'], true);
  assert.equal(elements(tree(), 'record-tree-name')[2].props.disabled, true);
  elements(tree(), 'record-tree-name')[3].props.onClick();
  assert.deepEqual(selection(), ['WORK']);
  collect(tree()).find(n => n.props.children === '清除选择').props.onClick();
  assert.deepEqual(selection(), []);
});

test('manual multi-selection emits paths, leaf-only branches toggle, and toggle-only trees never emit', () => {
  const {tree, selection} = manualHarness({click:'many', scope:'leaf', send:'path', search:false, folder:false});
  assert.equal(elements(tree(), 'record-tree-tools').length, 0);
  const choose = index => elements(tree(), 'record-tree-name')[index].props.onClick();
  choose(0);
  assert.deepEqual(selection(), []);
  assert.deepEqual(labels(tree()), ['家用', '商用']);
  choose(0);
  choose(1);
  choose(3);
  assert.deepEqual(selection(), ['家用 / 球阀', '商用']);
  choose(1);
  assert.deepEqual(selection(), ['商用']);
  const toggle = manualHarness({click:'toggle'});
  assert.equal(elements(toggle.tree(), 'record-tree-name')[1].props.disabled, true);
  elements(toggle.tree(), 'record-tree-name')[0].props.onClick();
  assert.deepEqual(labels(toggle.tree()), ['家用', '商用']);
  assert.deepEqual(toggle.selection(), []);
});

test('nested groups count records, toggle and open the selected record by id', () => {
  const {widget, render} = harness();
  const opened = [];
  const records = [13, 27].map(id => ({id, data: {unit: 'pc', code: 'FG-' + id}, _approval: {status: 'approved'}}));
  const tree = () => render(widget, {records, fields, groupByFields: ['unit', '_approval_status'], onOpenRecord: id => opened.push(id)});
  const toggles = () => elements(tree(), 'record-tree-toggle');
  assert.deepEqual(labels(tree()), ['件', '已通过', 'FG-13', 'FG-27']);
  assert.deepEqual(collect(tree()).filter(node => node.props.className === 'record-tree-count').map(node => node.props.children.join('')), ['2 条', '2 条']);
  toggles()[0].props.onClick();
  assert.deepEqual(labels(tree()), ['件']);
  toggles()[0].props.onClick();
  elements(tree(), 'record-tree-name').at(-1).props.onClick();
  assert.deepEqual(opened, [27]);
});

test('masked or hidden values never become group names or leaf titles', () => {
  for (const [policy, label] of [[{masked: true}, '受保护'], [{visible: false}, '未填写']]) {
    const {widget, render} = harness();
    const record = {id: 3, data: {unit: 'secret', code: 'private'}, field_states: {unit: policy, code: policy}};
    let selection;
    const props = {fields, records: [record], groupByFields: ['unit'], titleField: 'code', onTreeSelect: next => {selection = next;}};
    const tree = () => render(widget, props);
    assert.deepEqual(labels(tree()), [label, '记录 #3']);
    elements(tree(), 'record-tree-name')[0].props.onClick();
    assert.equal(selection[0].output, '');
    assert.doesNotMatch(JSON.stringify(selection), /secret|private/);
    for (const value of ['secret', 'private']) {
      collect(tree()).find(n => n.type === 'input').props.onChange({target:{value}});
      assert.deepEqual(labels(tree()), []);
    }
  }
});

const props = {
  source: {id: 1, status: 'published', fields}, widget: {groupByFields: ['unit']},
  query: {filters: [{field: 'code', op: 'equals', value: 'FG'}]}, pageFilters: [{field: 'unit', op: 'equals', value: 'pc'}],
};

test('record links are disabled while editing and read-only during draft preview', () => {
  const {renderer, render} = harness();
  const children = mode => React.Children.toArray(render(renderer, {...props, ...mode}).props.children);
  assert.equal(children({editingCanvas: true})[0].props.onOpenRecord, undefined);
  const preview = {previewCanvas: true};
  const link = children(preview)[0].props;
  assert.deepEqual(JSON.parse(link.filters), [...props.pageFilters, ...props.query.filters]);
  link.onOpenRecord(42);
  const detail = children(preview)[1].props;
  assert.equal(detail.recordLinkId, 42);
  assert.equal(detail.readOnly, true);
  detail.onCloseRecordLink();
  assert.equal(children(preview).length, 1);
});

test('field editor opens data settings without exposing manual controls, activating details or selecting records', () => {
  const {widget, renderer, render} = harness();
  let selected;
  const treeEditor = {onSelect: id => {selected = id;}};
  const root = render(renderer, {...props, editingCanvas:true, treeEditor, onTreeSelect: () => assert.fail('designer selection')});
  const {controls} = React.Children.toArray(root.props.children)[0].props;
  const tree = render(widget, {...controls, fields, records:[{id:13, data:{unit:'pc', code:'FG-13'}}], groupByFields:['unit']});
  assert.equal(elements(tree, 'record-tree-grip').length, 0);
  assert.equal(elements(tree, 'record-tree-detail').length, 0);
  assert.equal(elements(tree, 'record-tree-footer').length, 0);
  elements(tree, 'record-tree-name')[1].props.onClick();
  assert.equal(selected, '13');
});

test('group output includes later pages while record selection and opening details are separate actions', () => {
  const {widget, renderer, render} = harness();
  const records = [13,27].map(id => ({id, data:{unit:'pc', code:'FG-'+id}}));
  let selection = [], opened = 0;
  const root = render(renderer, {...props, widget:{...props.widget, treeSettings:{send:'path'}}, onTreeSelect: next => { selection = next; }});
  const {controls} = React.Children.toArray(root.props.children)[0].props;
  const tree = (data = records) => render(widget, {...controls, fields, records:data, groupByFields:['unit'],
    treeSelection:selection, onOpenRecord:id => {opened = id;}});
  elements(tree(records.slice(0, 1)), 'record-tree-name')[0].props.onClick();
  assert.deepEqual(Array.from(selection[0].recordIds), [13]);
  tree();
  assert.deepEqual(Array.from(selection[0].recordIds), [13,27]);
  elements(tree(), 'record-tree-name')[1].props.onClick();
  assert.equal(selection[0].output, '件 / FG-13');
  assert.deepEqual(Array.from(selection[0].recordIds), [13]);
  assert.equal(opened, 0);
  elements(tree(), 'record-tree-detail')[1].props.onClick();
  assert.equal(opened, 27);
  assert.equal(selection[0].output, '件 / FG-13');
});

for (const flags of [{has_more: false}, {}]) {
  test('loads the next page from total when has_more is ' + flags.has_more, async () => {
    const records = Array.from({length: 101}, (_, i) => ({id: i + 1}));
    const {widget, renderer, render} = harness(async (_, {page, page_size}) => ({
      data: {data: records.slice((page - 1) * page_size, page * page_size), total: records.length, ...flags},
    }));
    const root = render(renderer, props);
    const child = React.Children.toArray(root.props.children)[0];
    const page = async () => {
      render(child.type, child.props);
      await new Promise(resolve => setImmediate(resolve));
      return collect(render(child.type, child.props));
    };
    const first = await page();
    const more = node => node.props.children === '加载更多';
    assert.equal(first.find(node => node.type === widget).props.records.length, 100);
    assert.ok(first.find(more));
    first.find(more).props.onClick();
    const second = await page();
    assert.deepEqual(Array.from(second.find(node => node.type === widget).props.records), records);
    assert.equal(second.find(more), undefined);
  });
}
