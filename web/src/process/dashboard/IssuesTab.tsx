import { useEffect, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Search, TriangleAlert, X } from 'lucide-react';
import { Pager, SkeletonRows } from '../../components/ui';
import { CategoryIcon } from '../../components/CategoryIcon';
import { displayPath, fmtBytes, fmtNum } from '../../lib/format';
import { papi, type ProcStatus } from '../api';
import { STATUS_HELP, STATUS_ORDER, STATUS_TONE, SectionCard, useDebounced } from '../bits';

const PAGE = 100;

export default function IssuesTab({ cid, status, filter, setFilter }: {
  cid: string; status: ProcStatus; filter: { status?: string; evidence_id?: number }; setFilter: (f: { status?: string; evidence_id?: number }) => void;
}) {
  const [text, setText] = useState('');
  const [page, setPage] = useState(1);
  const qtext = useDebounced(text.trim(), 300);
  useEffect(() => setPage(1), [filter.status, filter.evidence_id, qtext]);
  const q = useQuery({
    queryKey: ['pissues', cid, filter.status, filter.evidence_id, qtext, page],
    queryFn: () => papi.issues(cid, { status: filter.status, evidence_id: filter.evidence_id, q: qtext || undefined, page, page_size: PAGE }),
    placeholderData: keepPreviousData,
    refetchInterval: status.active ? 4000 : false,
  });
  const counts = (q.data?.counts || {}) as Record<string, number>;
  const total = Object.values(counts).reduce((a, b) => a + (b || 0), 0);
  return (
    <div className="pp-page">
      <div className="pp-page-h">
        <h1>Problem items</h1>
        <span className="faint">Recorded in the case but not fully examined — never skipped silently.</span>
      </div>
      <div className="pp-toolbar">
        <div className="pp-stcounts">
          <button className={`pp-stc ${!filter.status ? 'on' : ''}`} onClick={() => setFilter({ ...filter, status: undefined })}><b>{fmtNum(total)}</b><span>all</span></button>
          {STATUS_ORDER.filter((s) => s !== 'ok').map((s) => (
            <button key={s} title={STATUS_HELP[s]} className={`pp-stc ${STATUS_TONE[s]} ${filter.status === s ? 'on' : ''} ${(counts[s] || 0) === 0 ? 'zero' : ''}`}
              onClick={() => setFilter({ ...filter, status: filter.status === s ? undefined : s })}>
              <b>{fmtNum(counts[s] || 0)}</b><span>{s}</span>
            </button>
          ))}
        </div>
        <div className="grow" />
        <select className="select" value={filter.evidence_id ?? ''} onChange={(e) => setFilter({ ...filter, evidence_id: e.target.value ? Number(e.target.value) : undefined })}>
          <option value="">All evidence</option>
          {status.evidence.map((e) => <option key={e.id} value={e.id}>#{e.id} {e.label}</option>)}
        </select>
        <div className="row" style={{ gap: 4 }}>
          <Search size={14} className="faint" />
          <input className="input" value={text} onChange={(e) => setText(e.target.value)} placeholder="Filter path or reason…" />
          {text && <button className="btn ghost sm icon" onClick={() => setText('')}><X size={13} /></button>}
        </div>
      </div>
      {filter.status && <div className="faint small" style={{ marginBottom: 10 }}><TriangleAlert size={12} style={{ verticalAlign: -2 }} /> <b>{filter.status}</b>: {STATUS_HELP[filter.status]}</div>}
      <SectionCard title={`${fmtNum(q.data?.total ?? 0)} item${q.data?.total === 1 ? '' : 's'}`} bodyClass="flush"
        right={q.data && q.data.total > PAGE ? <Pager page={page} pageSize={PAGE} total={q.data.total} onPage={setPage} /> : null}>
        {q.isLoading ? <SkeletonRows n={8} /> : !q.data?.items.length ? (
          <div className="faint" style={{ padding: 24, textAlign: 'center' }}>{total ? 'No items match the filter.' : 'No problem items — everything was processed normally.'}</div>
        ) : (
          <table className="tbl">
            <thead><tr><th>Status</th><th>Item</th><th>Reason / detail</th><th>Evidence</th><th className="num">Size</th><th className="num">Depth</th></tr></thead>
            <tbody>
              {q.data.items.map((i) => (
                <tr key={i.id}>
                  <td><span className={`badge ${STATUS_TONE[i.status] || ''}`}>{i.status}</span></td>
                  <td style={{ maxWidth: 520 }}>
                    <div className="row" style={{ gap: 6 }}>{i.category && <CategoryIcon category={i.category} size={12} />}<b className="ellipsis">{i.name}</b><span className="faint tiny">#{i.id}</span></div>
                    <div className="mono faint tiny ellipsis" title={i.vpath}>{displayPath(i.vpath)}</div>
                  </td>
                  <td className="small" style={{ maxWidth: 420 }}>{i.detail || <span className="faint">—</span>}</td>
                  <td className="small">{status.evidence.find((e) => e.id === i.evidence_id)?.label || i.evidence_id}</td>
                  <td className="num small">{fmtBytes(i.size)}</td>
                  <td className="num small">{i.depth}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </SectionCard>
    </div>
  );
}
