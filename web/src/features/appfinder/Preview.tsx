// Decoded preview rows rendered like the real views: chat bubbles (Conversations' xa-* styles), call rows, a pin
// plot for locations, and tables for contacts / web / transactions / other. Preview only — nothing is stored.
import { useMemo } from 'react';
import { ArrowDownLeft, ArrowUpRight, Globe, IndianRupee, MapPin, Phone, PhoneIncoming, PhoneMissed, PhoneOutgoing, UserRound } from 'lucide-react';
import { Avatar, EmptyState, cx } from '../../ui';
import type { AfKind, AfRow } from './api';
import { display, fmtIsoUtc } from './decode';

const str = (v: unknown) => display(v && typeof v === 'object' && 'display' in (v as object) ? (v as { display: unknown }).display : v);
function tsOf(r: AfRow): string | null {
  if (typeof r.ts_iso === 'string' && r.ts_iso) return r.ts_iso;
  if (typeof r.ts === 'number') return new Date(r.ts * 1000).toISOString();
  const v = r.ts;
  if (v == null || v === '') return null;
  if (typeof v === 'object') { const o = v as { iso?: string; value?: string }; return o.iso || o.value || null; }
  return String(v);
}
const fmtTs = (r: AfRow) => { const t = tsOf(r); return t ? (/^\d{4}-\d\d-\d\dT/.test(t) ? fmtIsoUtc(t) : t) : '—'; };
export function dirOf(r: AfRow): 'in' | 'out' | 'missed' | null {
  const d = r.direction ?? r.outgoing;
  if (d === 'missed') return 'missed';
  if (d === true || d === 1) return 'out';
  if (d === false || d === 0) return 'in';
  const s = String(d ?? '').toLowerCase();
  if (s.startsWith('out') || s === 'sent' || s === 'debit') return 'out';
  if (s === 'credit') return 'in';
  if (s.startsWith('in') || s === 'received') return 'in';
  return null;
}
const senderOf = (r: AfRow) => str(r.sender_name) || str(r.sender);
const RecMark = ({ r }: { r: AfRow }) => (r.recovered ? <span className="af-recov" title={`Recovered record (${str(r.recovered)}) — deleted or free-page data, may be incomplete`}>recovered{r.complete === false ? ' · partial' : ''}</span> : null);
const rowErr = (r: AfRow) => (Array.isArray(r.errors) && r.errors.length ? (r.errors as unknown[]).map(String).join('; ') : r.error ? String(r.error) : '');

export function PreviewRows({ kind, rows }: { kind: AfKind; rows: AfRow[] }) {
  if (!rows.length) return <EmptyState size="sm" title="No rows decoded" description="Map at least the main fields (time and text / number / coordinates) to see a preview." />;
  switch (kind) {
    case 'chat': return <ChatPreview rows={rows} />;
    case 'call': return <CallPreview rows={rows} />;
    case 'location': return <LocationPreview rows={rows} />;
    default: return <TablePreview kind={kind} rows={rows} />;
  }
}

function ChatPreview({ rows }: { rows: AfRow[] }) {
  let prev: AfRow | null = null;
  let prevConv = '';
  return (
    <div className="af-chat" role="list" aria-label="Decoded messages (preview)" data-testid="preview-chat">
      {rows.map((r, i) => {
        const dir = dirOf(r) === 'out' ? 'out' : 'in';
        const sender = senderOf(r) || (dir === 'out' ? 'Device owner' : '');
        const conv = str(r.conversation);
        const first = !prev || dirOf(prev) !== dirOf(r) || senderOf(prev) !== senderOf(r) || conv !== prevConv;
        const sep = conv && conv !== prevConv;
        prev = r; prevConv = conv;
        const err = rowErr(r);
        return (
          <div key={`${r.rowid ?? i}`} role="listitem">
            {sep && <div className="xa-daysep" role="presentation"><span>Chat: {conv}</span></div>}
            <div className={cx('xa-msg', `xa-msg--${dir}`, first && 'is-first')} aria-label={`${sender || 'Unknown'}, ${fmtTs(r)}: ${str(r.text)}`}>
              {dir === 'in' && (first ? <Avatar name={sender || '?'} size="sm" className="xa-msg__avatar" /> : <span className="xa-msg__avatar-gap" />)}
              <div className="xa-bubble">
                {first && <div className="xa-bubble__sender">{sender || 'Unknown sender'}{dir === 'out' && str(r.recipient) ? ` → ${str(r.recipient)}` : ''}</div>}
                {str(r.text) ? <div className="xa-bubble__text">{str(r.text)}</div> : <div className="xa-bubble__text ui-muted"><i>(no text)</i></div>}
                {str(r.media) && <div className="xa-bubble__att"><span className="xa-attchip" title={str(r.media)}><span className="ui-ellipsis">{str(r.media)}</span></span></div>}
                {err && <div className="af-rowerr">{err}</div>}
                <div className="xa-bubble__meta ui-tnum"><RecMark r={r} />{r.rowid != null && <span className="af-faint">{/^row/i.test(String(r.rowid)) ? String(r.rowid) : `row ${String(r.rowid)}`} · </span>}<time title={r.ts_basis ? `${str(r.ts_raw)} — ${str(r.ts_basis)}` : undefined}>{fmtTs(r)}</time></div>
              </div>
            </div>
          </div>
        );
      })}
    </div>
  );
}

function CallPreview({ rows }: { rows: AfRow[] }) {
  return (
    <ul className="af-calls" aria-label="Decoded calls (preview)" data-testid="preview-calls">
      {rows.map((r, i) => {
        const dir = dirOf(r);
        const Icon = dir === 'out' ? PhoneOutgoing : dir === 'in' ? PhoneIncoming : dir === 'missed' ? PhoneMissed : Phone;
        const dv = r.duration_s ?? r.duration;
        const dur = Number(dv);
        return (
          <li key={`${r.rowid ?? i}`} className="af-call">
            <span className={cx('af-call__icon', dir && `is-${dir}`)} aria-label={dir === 'out' ? 'Outgoing' : dir === 'in' ? 'Incoming' : dir === 'missed' ? 'Missed' : 'Direction unknown'}><Icon size={15} aria-hidden /></span>
            <span className="af-call__who"><b>{str(r.name) || str(r.number) || '—'}</b>{str(r.name) && str(r.number) ? <span className="ui-mono af-faint"> {str(r.number)}</span> : null}</span>
            <span className="ui-tnum af-faint">{Number.isFinite(dur) && dv != null && dv !== '' ? `${Math.floor(dur / 60)}:${String(Math.round(dur % 60)).padStart(2, '0')}` : ''}</span>
            <span className="ui-tnum">{fmtTs(r)} <RecMark r={r} /></span>
            {rowErr(r) && <span className="af-rowerr">{rowErr(r)}</span>}
          </li>
        );
      })}
    </ul>
  );
}

function LocationPreview({ rows }: { rows: AfRow[] }) {
  const pts = useMemo(() => rows.map((r) => ({ r, lat: Number(r.lat), lon: Number(r.lon) }))
    .filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon) && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180 && !(p.lat === 0 && p.lon === 0)), [rows]);
  const box = useMemo(() => {
    if (!pts.length) return null;
    let [a, b, c, d] = [90, -90, 180, -180];
    for (const p of pts) { a = Math.min(a, p.lat); b = Math.max(b, p.lat); c = Math.min(c, p.lon); d = Math.max(d, p.lon); }
    const pad = Math.max(0.002, (b - a) * 0.1, (d - c) * 0.1);
    return { s: a - pad, n: b + pad, w: c - pad, e: d + pad };
  }, [pts]);
  const W = 520, H = 260;
  return (
    <div className="af-loc" data-testid="preview-locations">
      {box ? (
        <svg className="af-loc__plot" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${pts.length} decoded positions (relative plot, no basemap)`}>
          <rect x="0" y="0" width={W} height={H} rx="12" className="af-loc__bg" />
          {pts.map((p, i) => {
            const x = ((p.lon - box.w) / (box.e - box.w)) * (W - 30) + 15;
            const y = ((box.n - p.lat) / (box.n - box.s)) * (H - 30) + 15;
            return <g key={i} transform={`translate(${x},${y})`} className="af-loc__pin"><title>{`${p.lat.toFixed(6)}, ${p.lon.toFixed(6)} · ${fmtTs(p.r)}`}</title><circle r="5" /></g>;
          })}
          <text x="12" y={H - 10} className="af-loc__cap">{box.s.toFixed(4)}, {box.w.toFixed(4)} … {box.n.toFixed(4)}, {box.e.toFixed(4)} · relative plot, no basemap</text>
        </svg>
      ) : <p className="af-faint">No plausible coordinates in the preview rows.</p>}
      <table className="af-table">
        <thead><tr><th>Row</th><th>Time</th><th>Latitude</th><th>Longitude</th><th>Label</th></tr></thead>
        <tbody>{rows.slice(0, 50).map((r, i) => (
          <tr key={`${r.rowid ?? i}`}><td className="ui-tnum">{String(r.rowid ?? '')}</td><td className="ui-tnum">{fmtTs(r)}</td><td className="ui-mono">{str(r.lat)}</td><td className="ui-mono">{str(r.lon)}</td><td>{str(r.title) || str(r.name)}{rowErr(r) && <span className="af-rowerr"> {rowErr(r)}</span>}</td></tr>
        ))}</tbody>
      </table>
    </div>
  );
}

const TABLE_COLS: Record<string, string[]> = {
  contact: ['name', 'number', 'email'],
  web: ['ts', 'title', 'url'],
  transaction: ['ts', 'direction', 'amount', 'counterparty', 'text'],
};
function TablePreview({ kind, rows }: { kind: AfKind; rows: AfRow[] }) {
  const cols = TABLE_COLS[kind] || Array.from(new Set(rows.flatMap((r) => Object.keys(r)))).filter((k) => !['rowid', 'errors', 'error', 'raw', 'ts_iso', 'ts_raw', 'ts_basis', 'recovered', 'complete', 'recovered_artifact_id'].includes(k)).slice(0, 8);
  const icon = kind === 'contact' ? <UserRound size={13} aria-hidden /> : kind === 'web' ? <Globe size={13} aria-hidden /> : kind === 'transaction' ? <IndianRupee size={13} aria-hidden /> : <MapPin size={13} aria-hidden />;
  return (
    <table className="af-table" data-testid={`preview-${kind}`}>
      <thead><tr><th>Row</th>{cols.map((c) => <th key={c}>{c === 'ts' ? 'Time' : c}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => (
        <tr key={`${r.rowid ?? i}`}>
          <td className="ui-tnum">{kind !== 'other' && i === 0 ? icon : null} {String(r.rowid ?? '')} <RecMark r={r} /></td>
          {cols.map((c) => <td key={c} className={c === 'url' || c === 'number' ? 'ui-mono af-cell-wrap' : undefined}>
            {c === 'ts' ? fmtTs(r) : c === 'direction' ? (dirOf(r) === 'out' ? <span><ArrowUpRight size={12} aria-hidden /> out</span> : dirOf(r) === 'in' ? <span><ArrowDownLeft size={12} aria-hidden /> in</span> : str(r[c])) : str(r[c])}
          </td>)}
        </tr>
      ))}</tbody>
    </table>
  );
}
