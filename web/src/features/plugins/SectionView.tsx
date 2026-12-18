// Renders a plugin report section (api.section(...): p / subhead / heading / note / kv / stats / list / table).
import type { Section } from './api';

export function SectionView({ section }: { section: Section }) {
  return (
    <div className="plg-section">
      {section.summary && <p className="plg-section__lead">{section.summary}</p>}
      {section.blocks.map((b, i) => {
        switch (b.t) {
          case 'p': return <p key={i} className={b.style === 'muted' || b.style === 'small' ? 'ui-small ui-muted' : b.style === 'strong' ? 'plg-strong' : undefined}>{b.text}</p>;
          case 'subhead': return <h4 key={i} className="plg-section__sub">{b.text}</h4>;
          case 'heading': return <h3 key={i} className="plg-section__h">{b.text}</h3>;
          case 'note': return <p key={i} className={b.tone === 'warn' ? 'plg-error ui-small' : 'plg-note ui-small'}>{b.text}</p>;
          case 'kv': return <dl key={i} className="plg-kv">{b.rows.map((r, k) => <div key={k}><dt>{r.k}</dt><dd>{r.v}</dd></div>)}</dl>;
          case 'stats': return <div key={i} className="plg-stats">{b.items.map(([k, v], n) => <div key={n}><span className="plg-stat ui-tnum">{v}</span><span className="ui-small ui-muted">{k}</span></div>)}</div>;
          case 'list': return <ul key={i}>{b.items.map((x, n) => <li key={n}>{x}</li>)}</ul>;
          case 'table': return !b.rows.length ? <p key={i} className="ui-small ui-muted">{b.empty || 'No rows.'}</p> : (
            <div key={i} className="plg-tablewrap">
              <table className="plg-table ui-small">
                <thead><tr>{b.columns.map((c, n) => <th key={n} className={c.align === 'right' ? 'is-num' : undefined}>{c.label}</th>)}</tr></thead>
                <tbody>{b.rows.slice(0, 500).map((r, n) => <tr key={n}>{b.columns.map((c, k) => <td key={k} className={[c.mono ? 'ui-mono' : '', c.align === 'right' ? 'is-num ui-tnum' : ''].join(' ').trim() || undefined}>{r[k]}</td>)}</tr>)}</tbody>
              </table>
              {b.rows.length > 500 && <p className="ui-small ui-muted">Showing 500 of {b.rows.length} rows — the generated file contains all rows.</p>}
            </div>
          );
          default: return null;
        }
      })}
    </div>
  );
}
