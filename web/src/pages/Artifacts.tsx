import { useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Globe, Search, X, ArrowRight } from 'lucide-react';
import { api } from '../api/client';
import type { Artifact } from '../api/types';
import { fmtDate, fmtNum } from '../lib/format';
import { qk, useCaseId, useDebounced } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { CategoryIcon } from '../components/CategoryIcon';
import { Empty, Pager, SkeletonRows } from '../components/ui';
import { SEP, useContextMenu } from '../components/Menu';
import { copyItem, openItemWindow } from '../examine/itemMenu';

const TYPE_LABEL: Record<string, string> = {
  'web.visit': 'Web visits', 'web.download': 'Downloads', 'web.search': 'Web searches', 'web.bookmark': 'Bookmarks', 'chat.message': 'Chat messages',
  contact: 'Contacts', 'calendar.event': 'Calendar events', 'media.gps': 'GPS locations', 'db.table': 'Database tables', 'log.event': 'Log events',
};

function Value({ v }: { v: unknown }) {
  if (v === null || v === undefined) return <span className="faint">—</span>;
  if (typeof v === 'string' && /^https?:\/\//.test(v)) return <span className="mono" style={{ wordBreak: 'break-all' }}>{v}</span>;
  if (typeof v === 'object') return <pre className="mono" style={{ margin: 0, whiteSpace: 'pre-wrap', fontSize: 11.5 }}>{JSON.stringify(v, null, 2)}</pre>;
  return <>{String(v)}</>;
}

function Drawer({ a, onClose }: { a: Artifact; onClose: () => void }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const gps = a.type === 'media.gps' && a.data && typeof a.data.lat === 'number' ? a.data as { lat: number; lon: number } : null;
  return (
    <div className="drawer">
      <div className="dp-h" style={{ paddingBottom: 12 }}>
        <div className="row"><span className="badge info">{TYPE_LABEL[a.type] ?? a.type}</span><span className="grow" /><button className="btn ghost sm icon" onClick={onClose} aria-label="Close"><X size={15} /></button></div>
        <h2 style={{ margin: '8px 0 4px', fontSize: 15 }}>{a.title || '(untitled)'}</h2>
        <div className="faint small">{fmtDate(a.ts)}</div>
      </div>
      <div className="dp-body">
        <div className="kv-sec section-title">Record</div>
        <div className="kv">
          {Object.entries(a.data || {}).map(([k, v]) => [<div key={k + 'k'}>{k}</div>, <div key={k + 'v'}><Value v={v} /></div>])}
          <div>Locator</div><div className="mono">{a.locator || '—'}</div>
          <div>Artifact ID</div><div>{a.id}</div>
        </div>
        {gps && <div style={{ padding: 14 }} className="small muted">Coordinates: <span className="mono">{gps.lat.toFixed(5)}, {gps.lon.toFixed(5)}</span></div>}
        <div className="kv-sec section-title">Source item</div>
        <div className="mini-item" onClick={() => nav(analyseHref(cid, { filters: { ids: [a.item_id] }, item: a.item_id }))}>
          <CategoryIcon category={a.category} size={12} /><span className="grow ellipsis">{a.item_name}</span><ArrowRight size={13} />
        </div>
      </div>
    </div>
  );
}

export default function Artifacts() {
  const cid = useCaseId();
  const [params, setParams] = useSearchParams();
  const type = params.get('type') || '';
  const [q, setQ] = useState('');
  const dq = useDebounced(q);
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<Artifact | null>(null);
  const ctx = useContextMenu();
  const nav = useNavigate();
  const rowMenu = (e: React.MouseEvent, a: Artifact) => { setOpen(a); ctx(e, [
    { label: 'Open source item', onClick: () => nav(analyseHref(cid, { filters: { ids: [a.item_id] }, item: a.item_id })) },
    { label: 'Open source item in new window', onClick: () => openItemWindow(cid, a.item_id, a.item_name) },
    SEP,
    { label: 'Copy', submenu: [copyItem('Title', () => a.title), copyItem('Timestamp', () => a.ts), copyItem('Record (JSON)', () => JSON.stringify(a.data, null, 2)), copyItem('Locator', () => a.locator)] },
  ]); };
  const { data, isLoading } = useQuery({
    queryKey: qk.sub(cid, 'artifacts', type, dq, page),
    queryFn: () => api.artifacts(cid, { type: type || undefined, q: dq || undefined, page, page_size: 100, sort: 'ts', dir: 'desc' }),
    placeholderData: (p) => p,
  });
  const all = (data?.types || []).reduce((s, t) => s + t.count, 0);
  return (
    <div className="page">
      <div className="page-h"><h1>Artifacts</h1><span className="sub">Records parsed from inside files — browser history, chats, contacts, calendars, GPS.</span></div>
      <div style={{ display: 'grid', gridTemplateColumns: '220px 1fr', gap: 14, alignItems: 'start' }}>
        <div className="card" style={{ padding: 6 }}>
          <div className={`cat-row ${!type ? 'active' : ''}`} style={{ paddingLeft: 10 }} onClick={() => { setParams({}); setPage(1); }}>All artifacts<span className="cnt">{fmtNum(all)}</span></div>
          {(data?.types || []).map((t) => (
            <div key={t.value} className={`cat-row ${type === t.value ? 'active' : ''}`} style={{ paddingLeft: 10 }} onClick={() => { setParams({ type: t.value }); setPage(1); }}>
              <span className="ellipsis">{TYPE_LABEL[t.value] ?? t.label ?? t.value}</span><span className="cnt">{fmtNum(t.count)}</span>
            </div>
          ))}
        </div>
        <div>
          <div className="row" style={{ marginBottom: 10 }}>
            <div style={{ position: 'relative', width: 380 }}>
              <Search size={14} style={{ position: 'absolute', left: 10, top: 8, color: 'var(--text-3)' }} />
              <input className="input" style={{ width: '100%', paddingLeft: 30 }} placeholder="Search titles and record fields…" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
            </div>
            <span className="faint small">{fmtNum(data?.total ?? 0)} records</span>
          </div>
          <div className="card" style={{ overflow: 'hidden' }}>
            {isLoading ? <SkeletonRows n={12} /> : !data?.items.length ? <Empty icon={<Globe size={22} />} title="No artifacts">{dq ? 'Nothing matches.' : 'No parsed records in this case yet.'}</Empty> : (
              <table className="tbl">
                <thead><tr><th style={{ width: 170 }}>Time (UTC)</th><th style={{ width: 140 }}>Type</th><th>Title</th><th style={{ width: 200 }}>Source item</th></tr></thead>
                <tbody>{data.items.map((a) => (
                  <tr key={a.id} className={`click ${open?.id === a.id ? 'sel' : ''}`} onClick={() => setOpen(a)} onContextMenu={(e) => rowMenu(e, a)}>
                    <td className="mono small" style={{ whiteSpace: 'nowrap' }}>{fmtDate(a.ts, { zone: false })}</td>
                    <td><span className="badge">{TYPE_LABEL[a.type] ?? a.type}</span></td>
                    <td className="ellipsis" style={{ maxWidth: 520 }}>{a.title || <span className="faint">(untitled)</span>}</td>
                    <td className="small muted ellipsis" style={{ maxWidth: 200 }}>{a.item_name}</td>
                  </tr>
                ))}</tbody>
              </table>
            )}
          </div>
          {data && data.total > 100 && <Pager page={page} pageSize={100} total={data.total} onPage={setPage} />}
        </div>
      </div>
      {open && <Drawer a={open} onClose={() => setOpen(null)} />}
    </div>
  );
}
