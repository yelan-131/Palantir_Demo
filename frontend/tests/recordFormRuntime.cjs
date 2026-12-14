const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const ts = require('typescript');

// Exercise the same layout and control selection used by the editor and the detail drawer.
function load(file, imports = {}) {
  const compilerOptions = {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
  };
  const exports = {};
  const source = readFileSync(join(__dirname, '../src', file), 'utf8');
  runInNewContext(ts.transpileModule(source, { compilerOptions, fileName: file }).outputText, {
    exports, require: name => imports[name] ?? require(name),
  }, { filename: file });
  return exports;
}

const appearance = load('components/FormLayout/formAppearance.tsx');
const layout = load('components/FormLayout/index.tsx', {
  '@/utils/formLayout': load('utils/formLayout.ts'), './style.css': {},
});
const formFields = load('components/RecordDetail/RecordFormFields.tsx', {
  '@/components/FormLayout': layout, '@/components/FormLayout/formAppearance': appearance,
});
const controls = load('utils/formControls.ts');
const shared = {
  '@/components/FieldProtection': load('components/FieldProtection/index.tsx'),
  '@/hooks/useRequestEffect': { useRequestEffect() {} },
  '@/services/api': {},
};
const readOnlyForm = load('components/RecordDetail/ReadOnlyRecordForm.tsx', {
  ...shared,
  '@/components/FormWidgets/FieldControl': load('components/FormWidgets/FieldControl.tsx', {
    ...shared, '@/utils/formControls': controls, '@/components/Icon/ant': {}, '@/utils/uuid': {},
  }),
  '@/components/FormLayout/formAppearance': appearance,
  './RecordFormFields': formFields,
  './record-form.css': {},
});
const history = load('components/RecordDetail/ApprovalHistory.tsx', { './detail.css': {} });
const workflowDisplay = load('pages/Workflow/fieldDisplay.ts', { '@/utils/formControls': controls });
module.exports = { ...formFields, formFields, readOnlyForm, history, workflowDisplay, load };
