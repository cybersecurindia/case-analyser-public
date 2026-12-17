import { useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Clock, ZoomOut, ArrowRight, MousePointerClick, X } from 'lucide-react';
import { api } from '../api/client';
import type { Bucket } from '../api/types';
import { fmtDate, fmtNum } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { GROUPS, GROUP_OF, groupColor } from '../lib/palette';
import { CategoryIcon } from '../components/CategoryIcon';
import { useTip } from '../components/charts';
import { Empty, Pager, SkeletonRows } from '../components/ui';
import { useItemMenu } from '../examine/itemMenu';

function bucketEnd(t: string, b: Bucket): string {
  const d = new Date(t);
  if (b === 'year') d.setUTCFullYear(d.getUTCFullYear() + 1);
  else if (b === 'month') d.setUTCMonth(d.getUTCMonth() + 1);
  else if (b === 'day') d.setUTCDate(d.getUTCDate() + 1);
  else d.setUTCHours(d.getUTCHours() + 1);
  return new Date(d.getTime() - 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');
}
function bucketLabel(t: string, b: Bucket): string {
  const s = t.replace('T', ' ');
  return b === 'year' ? s.slice(0, 4) : b === 'month' ? s.slice(0, 7) : b === 'day' ? s.slice(0, 10) : `${s.slice(0, 13)}:00`;
}

const W = 1200, H = 240, PB = 26, PT = 10, PL = 44;

export default function Timeline() {
  const cid = useCaseId();
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const from = params.get('from') || '';
  const to = params.get('to') || '';
  const bucketReq = (params.get('bucket') || 'auto') as Bucket;
  const offGroups = useMemo(() => (params.get('off') || '').split(',').filter(Boolean), [params]);
  const cats = useMemo(() => GROUPS.filter(([g]) => !offGroups.includes(g)).flatMap(([, c]) => c), [offGroups]);
  const explicitCat = params.get('category') || '';
  const catParam = explicitCat || (offGroups.length ? cats.join(',') : undefined);
  const [page, setPage] = useState(1);
  const [drag, setDrag] = useState<{ a: number; b: number } | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const { node: tip, show, hide } = useTip();
  const itemMenu = useItemMenu();

  const tl = useQuery({
    queryKey: qk.sub(cid, 'timeline', from, to, bucketReq, catParam),
    queryFn: () => api.timeline(cid, { date_from: from || undefined, date_to: to || undefined, bucket: bucketReq, category: catParam }),
    placeholderData: (p) => p,
  });
  const ev = useQuery({
    queryKey: qk.sub(cid, 'timeline-events', from, to, catParam, page),
    queryFn: () => api.timelineEvents(cid, { date_from: from || undefined, date_to: to || undefined, category: catParam, page, page_size: 100 }),
    placeholderData: (p) => p,
  });

  const set = (patch: Record<string, string | undefined>) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) { if (v) p.set(k, v); else p.delete(k); }
    setParams(p); setPage(1);
  };

  const buckets = tl.data?.buckets || [];
  const bucket = tl.data?.bucket || 'year';
  const groupsOn = GROUPS.map(([g]) => g).filter((g) => !offGroups.includes(g));
  const stacks = useMemo(() => buckets.map((b) => {
    const byG: Record<string, number> = {};
    for (const [c, n] of Object.entries(b.by_category || {})) { const g = GROUP_OF[c] ?? 'Other'; byG[g] = (byG[g] || 0) + n; }
    return { ...b, byG };
  }), [buckets]);
  const max = Math.max(1, ...stacks.map((s) => groupsOn.reduce((a, g) => a + (s.byG[g] || 0), 0)));
  const bw = buckets.length ? (W - PL) / buckets.length : 1;
  const gap = Math.min(4, bw * 0.2);
  const idxAt = (clientX: number) => {
    const r = svgRef.current!.getBoundingClientRect();
    const x = ((clientX - r.left) / r.width) * W - PL;
    return Math.max(0, Math.min(buckets.length - 1, Math.floor(x / bw)));
  };
  const commitDrag = () => {
    if (!drag) return;
    const [a, b] = [Math.min(drag.a, drag.b), Math.max(drag.a, drag.b)];
    setDrag(null);
    if (!buckets[a]) return;
    set({ from: buckets[a].t, to: bucketEnd(buckets[b].t, bucket), bucket: undefined });
  };
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((k) => Math.round(max * k));
  const every = Math.max(1, Math.ceil(buckets.length / 14));
  const totalEvents = buckets.reduce((s, b) => s + b.count, 0);

  return (
    <div className="page">
      <div className="page-h"><h1>Timeline</h1><span className="sub">Item dates and artifact timestamps (UTC). Drag across the chart to zoom into a period.</span></div>
      <div className="card" style={{ marginBottom: 12 }}>
        <div className="card-h">
          <Clock size={14} />
          <span>{from || to ? `${fmtDate(from || null, { seconds: false })} → ${fmtDate(to || null, { seconds: false })}` : 'Entire case'}</span>
          <span className="sub">{fmtNum(totalEvents)} events · per {bucket}</span>
          <div style={{ flex: 1 }} />
          <select className="select" style={{ height: 26 }} value={bucketReq} onChange={(e) => set({ bucket: e.target.value === 'auto' ? undefined : e.target.value })} aria-label="Bucket size">
            {['auto', 'year', 'month', 'day', 'hour'].map((b) => <option key={b} value={b}>{b === 'auto' ? 'Auto bucket' : `Per ${b}`}</option>)}
          </select>
          {(from || to) && <button className="btn sm" onClick={() => set({ from: undefined, to: undefined, bucket: undefined })}><ZoomOut size={13} /> Reset zoom</button>}
          <button className="btn sm primary" onClick={() => nav(analyseHref(cid, { filters: { date_from: from || undefined, date_to: to || undefined, category: explicitCat ? explicitCat.split(',') : offGroups.length ? cats : undefined } }))}>Open range in Analyse <ArrowRight size={13} /></button>
        </div>
        <div className="card-b">
          <div className="legend" style={{ marginBottom: 8 }}>
            {GROUPS.map(([g]) => (
              <span key={g} className={`li ${offGroups.includes(g) ? 'off' : ''}`} title="Toggle category group"
                onClick={() => { const n = offGroups.includes(g) ? offGroups.filter((x) => x !== g) : [...offGroups, g]; set({ off: n.join(',') || undefined }); }}>
                <span className="sw" style={{ background: groupColor(g) }} />{g}
              </span>
            ))}
            {explicitCat && <span className="chip"><span className="k">Category</span>{explicitCat}<button aria-label="Clear category" onClick={() => set({ category: undefined })}><X size={12} /></button></span>}
            <span className="faint" style={{ marginLeft: 'auto' }}><MousePointerClick size={12} style={{ verticalAlign: -2 }} /> drag to zoom · click a bar for that {bucket}</span>
          </div>
          {tl.isLoading ? <SkeletonRows n={6} /> : !buckets.length ? <Empty icon={<Clock size={22} />} title="No dated events">Nothing in this range. Reset the zoom or re-enable categories.</Empty> : (
            <svg ref={svgRef} className="tl-chart" viewBox={`0 0 ${W} ${H}`} width="100%" height={H} preserveAspectRatio="none"
              onMouseDown={(e) => { const i = idxAt(e.clientX); setDrag({ a: i, b: i }); }}
              onMouseMove={(e) => drag && setDrag({ ...drag, b: idxAt(e.clientX) })}
              onMouseUp={commitDrag} onMouseLeave={() => { if (drag) commitDrag(); hide(); }}>
              {ticks.map((t, i) => {
                const y = H - PB - ((H - PB - PT) * t) / max;
                return <g key={i}><line x1={PL} x2={W} y1={y} y2={y} stroke="var(--grid)" /><text x={PL - 6} y={y + 4} textAnchor="end" fontSize={11} fill="var(--text-3)">{fmtNum(t)}</text></g>;
              })}
              {stacks.map((s, i) => {
                let y = H - PB;
                const x = PL + i * bw + gap / 2; const w = Math.max(1, bw - gap);
                const segs = groupsOn.map((g) => ({ g, n: s.byG[g] || 0 })).filter((x) => x.n);
                return (
                  <g key={s.t} onMouseMove={(e) => show(e, <><b>{bucketLabel(s.t, bucket)}</b> · {fmtNum(segs.reduce((a, x) => a + x.n, 0))} events{segs.map((x) => <div key={x.g} className="row small" style={{ gap: 6 }}><span className="dot" style={{ background: groupColor(x.g) }} />{x.g}<span style={{ marginLeft: 'auto' }}>{fmtNum(x.n)}</span></div>)}</>)}>
                    <rect x={PL + i * bw} y={0} width={bw} height={H - PB} fill="transparent" />
                    {segs.map((sg, si) => {
                      const h = ((H - PB - PT) * sg.n) / max;
                      y -= h;
                      const top = si === segs.length - 1;
                      const r = top ? Math.min(3, w / 2, h) : 0;
                      return <path key={sg.g} d={`M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h} Z`} fill={groupColor(sg.g)} stroke="var(--panel)" strokeWidth={h > 3 ? 1 : 0} />;
                    })}
                    {i % every === 0 && <text x={x + w / 2} y={H - 8} textAnchor="middle" fontSize={11} fill="var(--text-3)">{bucketLabel(s.t, bucket)}</text>}
                  </g>
                );
              })}
              {drag && <rect className="brush" x={PL + Math.min(drag.a, drag.b) * bw} y={PT - 6} width={(Math.abs(drag.b - drag.a) + 1) * bw} height={H - PB - PT + 6} rx={3} />}
            </svg>
          )}
        </div>
      </div>

      <div className="card" style={{ overflow: 'hidden' }}>
        <div className="card-h" style={{ paddingBottom: 10 }}>Events <span className="sub">{fmtNum(ev.data?.total ?? 0)} in range, oldest first</span></div>
        {ev.isLoading ? <SkeletonRows /> : !ev.data?.items.length ? <Empty title="No events" /> : (
          <table className="tbl">
            <thead><tr><th style={{ width: 190 }}>Time (UTC)</th><th style={{ width: 150 }}>Category</th><th>Event</th><th style={{ width: 130 }}>Source</th></tr></thead>
            <tbody>
              {ev.data.items.map((e) => (
                <tr key={`${e.kind}${e.id}`} className="click" onClick={() => nav(analyseHref(cid, { filters: { ids: [e.item_id] }, item: e.item_id }))}
                  onContextMenu={(ev) => itemMenu(ev, { id: e.item_id, name: e.title || `Item ${e.item_id}`, category: e.category })}>
                  <td className="mono small" style={{ whiteSpace: 'nowrap' }}>{fmtDate(e.ts, { zone: false })}</td>
                  <td style={{ whiteSpace: 'nowrap' }}><span className="row" style={{ gap: 6 }}><CategoryIcon category={e.category} size={11} />{e.category}</span></td>
                  <td className="ellipsis" style={{ maxWidth: 600 }}>{e.title || <span className="faint">(untitled)</span>}</td>
                  <td className="small muted">{e.kind === 'artifact' ? <span className="badge">{e.field || 'artifact'}</span> : <span className="faint">{e.field || 'item'}</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      {ev.data && ev.data.total > 100 && <Pager page={page} pageSize={100} total={ev.data.total} onPage={setPage} />}
      {tip}
    </div>
  );
}
