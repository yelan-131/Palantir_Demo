import './detail.css';

export interface HistoryEntry {
  title: string;
  actor?: string;
  node?: string;
  time?: string;
  comment?: string;
  startsRound?: boolean;
  tone?: 'neutral' | 'info' | 'success' | 'danger';
}

interface HistoryProps {
  title: string;
  entries: HistoryEntry[];
  updated?: string;
}

export default function ApprovalHistory({ title, entries, updated }: HistoryProps) {
  return (
    <section className="mf-approval-history" aria-label={title}>
      <header>
        <h3>{title}</h3>
        {updated && updated !== entries[entries.length - 1]?.time && <span>更新于 {updated}</span>}
      </header>
      {entries.length ? (
        <ol className="mf-history-steps">
          {entries.map((entry, index) => (
            <li key={index} data-tone={entry.tone || 'neutral'} data-round-start={entry.startsRound || undefined}>
              <div className="mf-history-row">
                <strong className="mf-history-action">{entry.title}</strong>
                {entry.actor && <span className="mf-history-actor">{entry.actor}</span>}
                {entry.time && <time>{entry.time}</time>}
              </div>
              {entry.node && <span className="mf-history-node">节点 {entry.node}</span>}
              {entry.comment && <p>{entry.comment}</p>}
            </li>
          ))}
        </ol>
      ) : <p>暂无{title}</p>}
    </section>
  );
}
