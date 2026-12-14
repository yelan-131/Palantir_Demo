import { useId } from 'react';
import { Form, Select, message } from 'antd';
import FieldProtection, { type FieldPolicy } from '@/components/FieldProtection';
import FieldControl from '@/components/FormWidgets/FieldControl';
import { FormAppearanceHeader } from '@/components/FormLayout/formAppearance';
import { downloadFormFile } from '@/services/api';
import RecordFormFields, { fieldWidgetType, type FieldDef, type PublishedFormLayout } from './RecordFormFields';
import './record-form.css';

export type RecordFieldState = FieldPolicy & { required?: boolean; visible?: boolean; readonly?: boolean };

export interface ReadOnlyFormProps {
  record: Record<string, unknown> & { id?: number; _fieldStates?: Record<string, RecordFieldState> };
  formId: number;
  formName: string;
  fields: FieldDef[];
  view: PublishedFormLayout;
  labels: Record<string, Record<string, string>>;
  saved?: string[];
  previousValues?: Record<string, string>;
}

export default function ReadOnlyRecordForm({ record, formId, formName, fields, view, labels, saved, previousValues }: ReadOnlyFormProps) {
  const prefix = useId();
  const { appearance, layout, gap } = view;
  const download = async (fieldName: string, file: { id: string | number; name?: string }) => {
    try {
      const response = await downloadFormFile(formId, fieldName, String(file.id), record.id);
      const url = URL.createObjectURL(response.data);
      const anchor = document.createElement('a'); anchor.href = url; anchor.download = file.name || '附件'; anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch { message.error('附件下载失败或无访问权限'); }
  };

  const renderField = (field: FieldDef) => {
    const name = field.field_name;
    const value = record[name];
    const policy: RecordFieldState = record._fieldStates?.[name] ?? {};
    const required = !field.generated_code && (policy.required ?? field.required);
    const previous = !policy.masked ? previousValues?.[name] : undefined;
    const id = `${prefix}-${name}`;
    const type = fieldWidgetType(field);
    const text = ['text', 'code', 'textarea', 'readonly-text'].includes(type);
    const base = { id, label: field.label, copyMode: policy.copyMode, copyText: policy.copyText, 'aria-required': required };
    let control;
    if (policy.masked) {
      control = <FieldControl {...base} type="text" masked value={value} />;
    } else if (type === 'upload') {
      const files = Array.isArray(value) ? value.filter(file => file && typeof file === 'object') : [];
      control = <FieldProtection {...policy}>{files.length
        ? <ul className="mf-detail-files">{files.map((file, index) => (
            <li key={file.id ?? index}>
              {file.id != null && !String(file.id).startsWith('pending-')
                ? <button type="button" className="mf-link-btn" onClick={() => void download(name, file)}>{file.name || '附件'}</button>
                : <span>{file.name || '附件'}</span>}
            </li>
          ))}</ul>
        : <span className="mf-empty-mark">暂无附件</span>}</FieldProtection>;
    } else if (field.field_type === 'relation' || labels[name]?.[String(value)] != null) {
      const resolve = (key: unknown) => labels[name]?.[String(key)] ?? String(key);
      const label = Array.isArray(value) ? value.map(resolve).join('、')
        : value == null || value === '' ? undefined : resolve(value);
      control = <FieldProtection {...policy}><Select id={id} aria-label={field.label} disabled value={label} placeholder="-" /></FieldProtection>;
    } else {
      control = <FieldControl {...base} type={type} settings={{ ...(field.field_type === 'date' ? { dateMode: 'date' } : {}), ...field.typeSettings }}
        value={text && value && typeof value === 'object' ? JSON.stringify(value) : value}
        readOnly={text} disabled={!text || Boolean(field.generated_code)} options={field.enum_values} placeholder="-"
        formId={formId} recordId={record.id} fieldName={name} />;
    }

    return <Form.Item htmlFor={id} label={field.label} required={required}
      className={[field.generated_code && 'mf-record-code', saved?.includes(name) && 'mf-field-saved'].filter(Boolean).join(' ')}
      extra={previous === undefined ? field.helpText : <>
        {field.helpText}
        <FieldProtection {...policy}>
          <details className="workflow-field-change">
            <summary aria-label={`查看${field.label}变更前的值`}>变更前</summary>
            <span>{previous}</span>
          </details>
        </FieldProtection>
      </>}>
      {control}
    </Form.Item>;
  };

  return (
    <div className="mf-readonly-record" style={{ backgroundColor: appearance.backgroundColor }}>
      {(appearance.title || appearance.description || appearance.titleColor || appearance.titleAlign) &&
        <FormAppearanceHeader className="record-form-heading" appearance={appearance} fallbackTitle={formName} defaultAlign="left" />}
      {fields.length ? <Form component="div" layout="vertical" size="middle" className="app-business-create-form dynamic-business-create-form">
        <RecordFormFields fields={fields} layout={layout} gap={gap} renderField={renderField} />
      </Form> : <p>暂无可查看的详情字段</p>}
    </div>
  );
}
