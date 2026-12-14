const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const ts = require('typescript');

// Exercise the page's real pagination callbacks and the query committed by React.
const source = readFileSync(join(__dirname, '../src/pages/DynamicPage/index.tsx'), 'utf8');
const ast = ts.createSourceFile('page.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const body = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'DynamicPage').body;
const statement = name => body.statements.find(node => ts.isVariableStatement(node)
  && node.declarationList.declarations.some(item => item.name.getText() === name));
const inputs = source.slice(statement('tableDefaults').getStart(), statement('filterCallback').getStart());
const attributes = statement('recordTable').declarationList.declarations[0].initializer.expression.attributes.properties;
const prop = name => attributes.find(attr => attr.name?.text === name).initializer.expression;
const paginate = prop('pagination').properties.find(item => item.name.text === 'onChange').initializer;
const { outputText } = ts.transpileModule(`({externalSearch, externalFiltersKey, viewConfig}) => {
  const [page, setPage] = useState(1);
  const [sort, setSortState] = useState({});
  const [, setSelectedRowKeys] = useState([]);
  ${inputs}
  return {page, sort, paginate: ${paginate.getText()}, change: ${prop('onChange').getText()}};
}`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } });
const usePage = runInNewContext(outputText, { useState: React.useState });

function committedQuery(next = {}) {
  const queries = [];
  function List({page, sort}) {
    queries.push([page, sort.field]);
    return null;
  }
  function Probe() {
    const [step, setStep] = React.useState(0);
    const query = usePage({ externalFiltersKey: '[]', externalSearch: '', viewConfig: {table: {pageSize: 20}},
      ...(step === 2 ? next : {}) });
    if (step === 0) {
      query.change({}, {}, {field: 'name', order: 'ascend'}, {action: 'sort'});
      setStep(1);
    } else if (step === 1) {
      // Ant invokes both callbacks for the same pagination click.
      query.paginate(4);
      query.change({current: 4}, {}, {}, {action: 'paginate'});
      setStep(2);
    }
    return React.createElement(List, query);
  }
  renderToStaticMarkup(React.createElement(Probe));
  return queries;
}

test('a pagination click keeps the requested page and active sort', () => {
  assert.deepEqual(committedQuery(), [[4, 'name']]);
});

test('new filters and table defaults only commit page one, with the appropriate sort', () => {
  assert.deepEqual(committedQuery({ externalSearch: '工单' }), [[1, 'name']]);
  assert.deepEqual(committedQuery({ externalFiltersKey: '[{"field":"plant","value":"A"}]' }), [[1, 'name']]);
  assert.deepEqual(committedQuery({ viewConfig: {table: {pageSize: 50}} }), [[1, undefined]]);
});

test('linked records wait for the matching published list schema and keep retry and filter requests independent', async () => {
  const start = statement('publishedSourceKey').getStart();
  const end = body.statements.find(node => node.getStart() > start && node.getText().startsWith('useEffect(')).end;
  const script = ts.transpileModule(source.slice(start, end), { compilerOptions: {target:ts.ScriptTarget.ES2022} }).outputText;
  const published = {id:7,status:'published',schema_mode:'published',fields:[]};
  async function read(parent, extra = {}) {
    const events = [];
    const ignore = () => {};
    runInNewContext(script, {
      useMemo: fn => fn(), useEffect: fn => fn(), deferEffect: fn => fn(),
      publishedListSource:parent, publishedListError:undefined, configRevision:0, embedded:true,
      display:'record', recordOnly:true, slug:'7', aliasProgramRoute:undefined, schemaSlug:{current:'7'},
      configRequest:{current:0}, configPending:{current:true}, requestIdRef:{current:0}, filterForm:{},
      setConfigRefreshing:ignore, setConfigDenied:ignore, setLoading:ignore, setDetailRecord:ignore, stopOpening:ignore,
      setConfigError: value => { if (value) events.push(value); }, message:{error:assert.fail},
      getPlatformForm: async (id, params) => {events.push([id,params.scope]);return published;},
      unwrapApiData: value => value, mapPlatformField:ignore, getPublishedViewConfig:()=>({}),
      runtimeViewState:{current:{}}, normalizeRuntimeViewConfig:ignore, reconcilePublishedViewState:()=>({}),
      setFilterValues:ignore, setSortState:ignore, setSelectedViewTab:ignore, setFields:ignore,
      setPlatformForm: form => events.push(form.id), getPublishedFormFieldNames:ignore, setPageConfig:ignore,
      ...extra,
    });
    await new Promise(setImmediate);
    return events;
  }
  assert.deepEqual(await read(null), []);
  assert.deepEqual(await read(published), [7]);
  assert.deepEqual(await read(null,{publishedListError:'来源不可用'}), ['来源不可用']);
  assert.deepEqual(await read(null,{configRevision:1}), [[7,'list'],7]);
  assert.deepEqual(await read(undefined), [[7,'list'],7]);
  assert.deepEqual(await read({...published,id:8}), [[7,'list'],7]);
  assert.deepEqual(await read({...published,schema_mode:'draft'}), [[7,'list'],7]);
  assert.deepEqual(await read(published,{display:'filters',recordOnly:false}), [[7,'filters'],7]);
});
