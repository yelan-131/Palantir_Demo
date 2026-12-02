import type { ReactNode } from 'react';

export function IdentityInspectorValues({ items }: {
  items: Array<{ label: string; value: ReactNode }>;
}) {
  return (
    <dl className="identity-inspector-values">
      {items.map(({ label, value }) => (
        <div className="property-inspector-row" key={label}>
          <dt>{label}</dt>
          <dd>{value == null || value === '' ? '—' : value}</dd>
        </div>
      ))}
    </dl>
  );
}
