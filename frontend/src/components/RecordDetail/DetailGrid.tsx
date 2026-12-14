import type { ReactNode } from 'react';
import './detail.css';

export interface DetailField {
  key?: string;
  label: string;
  value: ReactNode;
  required?: boolean;
  changed?: boolean;
}

/** Share the sheet layout while each source remains responsible for its authorized values. */
export default function DetailGrid({ fields }: { fields: DetailField[] }) {
  if (!fields.length) return null;
  return (
    <dl className="workflow-business-sheet-grid">
      {fields.map(field => (
        <div key={field.key ?? field.label} className="workflow-business-sheet-cell">
          <dt className="workflow-business-sheet-label">
            {field.required && <em aria-label="必填">*</em>}
            {field.label}
          </dt>
          <dd className={`workflow-business-sheet-value${field.changed ? ' is-changed' : ''}`}>
            {field.value}
          </dd>
        </div>
      ))}
    </dl>
  );
}
