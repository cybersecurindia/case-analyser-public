import { useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Fingerprint, Search, X, ArrowRight } from 'lucide-react';
import { api } from '../api/client';
import { displayPath, fmtBytes, fmtDate, fmtNum } from '../lib/format';
import { qk, useCaseId, useDebounced } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { CategoryIcon } from '../components/CategoryIcon';
import { Empty, Pager, SkeletonRows } from '../components/ui';
import { useEntityMenu, useItemMenu } from '../examine/itemMenu';

export const ENTITY_LABELS: Record<string, string> = {
  person: 'People', email: 'Email addresses', phone: 'Phone numbers', url: 'URLs', domain: 'Domains', ip: 'IP addresses',
  iban: 'IBANs', card: 'Card numbers', btc: 'Bitcoin', eth: 'Ethereum',
};

function EntityDrawer({ id, onClose }: { id: number; onClose: () => void }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'entity', id), queryFn: () => api.entity(cid, id) });
  const itemMenu = useItemMenu({ onOpen: (iid) => nav(analyseHref(cid, { filters: { entity: [id] }, item: iid })) });
  return (
    <div className="drawer">
      <div className="dp-h" style={{ paddingBottom: 12 }}>
        <div className="row">
          <span className="badge">{data?.entity.type ?? '…'}</span>
          <b className="grow ellipsis mono" style={{ fontSize: 14 }}>{data?.entity.display}</b>
          <button className="btn ghost sm icon" onClick={onClose} aria-label="Close"><X size={15} /></button>
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <span className="muted small">{fmtNum(data?.entity.items ?? 0)} items · {fmtNum(data?.entity.hits ?? 0)} occurrences</span>
          <div style={{ flex: 1 }} />
          <button className="btn sm primary" onClick={() => nav(analyseHref(cid, { filters: { entity: [id] } }))}>Open in Analyse <ArrowRight size={13} /></button>
        </div>
      </div>
      <div className="dp-body">
        {isLoading ? <SkeletonRows /> : (
          <div className="mini-list">
            {(data?.items || []).map((it) => (
              <div key={it.id} className="mini-item" onClick={() => nav(analyseHref(cid, { filters: { entity: [id] }, item: it.id }))} onContextMenu={(e) => itemMenu(e, it)}>
                <CategoryIcon category={it.category} size={12} />
                <div className="grow"><div className="ellipsis">{it.email?.subject || it.name}</div><div className="faint tiny ellipsis">{displayPath(it.vpath)}</div></div>
                <div className="faint tiny" style={{ textAlign: 'right' }}>{fmtDate(it.doc_time || it.mtime, { seconds: false, zone: false })}<br />{fmtBytes(it.size)}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default function Entities() {
  const cid = useCaseId();
  const [params, setParams] = useSearchParams();
  const type = params.get('type') || '';
  const [q, setQ] = useState(params.get('q') || '');
  const dq = useDebounced(q, 250);
  const [page, setPage] = useState(1);
  const [sort, setSort] = useState<'items' | 'value'>('items');
  const [open, setOpen] = useState<number | null>(null);
  const emenu = useEntityMenu();
  const { data, isLoading, isFetching } = useQuery({
    queryKey: qk.sub(cid, 'entities', type, dq, page, sort),
    queryFn: () => api.entities(cid, { type: type || undefined, q: dq || undefined, page, page_size: 100, sort }),
    placeholderData: (p) => p,
  });
  const totalAll = (data?.types || []).reduce((s, t) => s + t.count, 0);
  return (
    <div className="page">
      <div className="page-h"><h1>Entities</h1><span className="sub">Identifiers extracted from text: people, emails, phones, accounts, crypto wallets…</span></div>
      <div className="tabs" style={{ borderBottom: '1px solid var(--border)', marginBottom: 12 }}>
        <button className={`tab ${!type ? 'active' : ''}`} onClick={() => { setParams({}); setPage(1); }}>All <span className="n">{fmtNum(totalAll)}</span></button>
        {(data?.types || []).map((t) => (
          <button key={t.value} className={`tab ${type === t.value ? 'active' : ''}`} onClick={() => { setParams({ type: t.value }); setPage(1); }}>
            {ENTITY_LABELS[t.value] ?? t.label ?? t.value} <span className="n">{fmtNum(t.count)}</span>
          </button>
        ))}
      </div>
      <div className="row" style={{ marginBottom: 10 }}>
        <div style={{ position: 'relative', width: 360 }}>
          <Search size={14} style={{ position: 'absolute', left: 10, top: 8, color: 'var(--text-3)' }} />
          <input className="input" style={{ width: '100%', paddingLeft: 30 }} placeholder="Filter values…" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
        </div>
        {isFetching && <span className="faint small">loading…</span>}
        <div style={{ flex: 1 }} />
        <div className="seg"><button className={sort === 'items' ? 'on' : ''} onClick={() => setSort('items')}>Most items</button><button className={sort === 'value' ? 'on' : ''} onClick={() => setSort('value')}>A–Z</button></div>
      </div>
      <div className="card" style={{ overflow: 'hidden' }}>
        {isLoading ? <SkeletonRows n={12} /> : !data?.items.length ? <Empty icon={<Fingerprint size={22} />} title="No entities">{dq ? 'Nothing matches that filter.' : 'No identifiers were extracted yet.'}</Empty> : (
          <table className="tbl">
            <thead><tr><th style={{ width: 120 }}>Type</th><th>Value</th><th className="num">Items</th><th className="num">Occurrences</th><th>Custodians</th><th /></tr></thead>
            <tbody>
              {data.items.map((e) => (
                <tr key={e.id} className={`click ${open === e.id ? 'sel' : ''}`} onClick={() => setOpen(e.id)} onContextMenu={(ev) => { setOpen(e.id); emenu(ev, e); }}>
                  <td><span className="badge">{e.type}</span></td>
                  <td className="mono" style={{ wordBreak: 'break-all' }}>{e.display}</td>
                  <td className="num"><b>{fmtNum(e.items)}</b></td>
                  <td className="num muted">{fmtNum(e.hits)}</td>
                  <td className="small muted">{Array.isArray(e.custodians) ? e.custodians.join(', ') : e.custodians || '—'}</td>
                  <td style={{ width: 30 }}><ArrowRight size={13} color="var(--text-3)" /></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      {data && data.total > 100 && <Pager page={page} pageSize={100} total={data.total} onPage={setPage} />}
      {open != null && <EntityDrawer id={open} onClose={() => setOpen(null)} />}
    </div>
  );
}
