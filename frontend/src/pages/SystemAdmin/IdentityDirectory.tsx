import { Skeleton } from 'antd';
import { useId } from 'react';
import type { ReactNode, Ref } from 'react';
import './identityDirectory.css';

export interface IdentityDirectoryColumn<Record> {
  key: string;
  label: string;
  render: (record: Record) => ReactNode;
}

interface IdentityDirectoryProps<Record> {
  label: string;
  className: string;
  columns: IdentityDirectoryColumn<Record>[];
  records: Record[];
  selectedId?: number | null;
  updatedId?: number;
  loading: boolean;
  emptyText: string;
  panelRef?: Ref<HTMLElement>;
  scrollRef: Ref<HTMLDivElement>;
  onSelect: (id: number) => void;
  footer: ReactNode;
}

export function IdentityDirectory<Record extends { id: number }>({
  label, className, columns, records, selectedId, updatedId, loading, emptyText, panelRef, scrollRef, onSelect, footer,
}: IdentityDirectoryProps<Record>) {
  const listId = useId();

  return (
    <section ref={panelRef} className={`identity-directory-list identity-record-list ${className}`} aria-label={label} aria-busy={loading}>
      <div ref={scrollRef} className="identity-record-scroll">
        {records.length > 0 ? (
          <>
            <div className="identity-record-head" aria-hidden="true">
              {columns.map(({ key, label: columnLabel }) => <span key={key} data-column={key}>{columnLabel}</span>)}
            </div>
            <ul className="identity-record-rows" role="list">
              {records.map((record) => {
                const id = `${listId}-${record.id}`;
                return (
                  <li key={record.id}>
                    <button
                      type="button"
                      className={record.id === updatedId ? "identity-record-row mf-row-updated" : "identity-record-row"}
                      aria-current={record.id === selectedId || undefined}
                      aria-labelledby={`${id}-${columns[0].key}`}
                      aria-describedby={columns.slice(1).map(({ key }) => `${id}-${key}`).join(' ')}
                      onClick={() => onSelect(record.id)}
                    >
                      {columns.map(({ key, label: columnLabel, render }, index) => (
                        <span key={key} id={`${id}-${key}`} className="identity-record-cell">
                          {index > 0 && <span className="identity-record-cell-label">{columnLabel}</span>}
                          {render(record)}
                        </span>
                      ))}
                    </button>
                  </li>
                );
              })}
            </ul>
          </>
        ) : loading ? (
          <Skeleton className="identity-record-placeholder" active title={false} paragraph={{ rows: 2 }} />
        ) : (
          <p className="identity-record-placeholder" role="status">{emptyText}</p>
        )}
      </div>
      {records.length > 0 && <footer className="identity-record-footer">{footer}</footer>}
    </section>
  );
}

export function IdentityDirectoryName({ icon, name, code }: { icon: ReactNode; name: string; code: string }) {
  return (
    <span className="identity-record-name">
      <span className="identity-record-icon" aria-hidden="true">{icon}</span>
      <span className="identity-record-name-text">
        <strong className="identity-record-truncate" title={name}>{name}</strong>
        <small className="identity-record-truncate" title={code}>{code}</small>
      </span>
    </span>
  );
}
