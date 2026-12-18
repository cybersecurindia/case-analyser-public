import { useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { ArrowRight, Clock, MousePointerClick, ZoomOut } from 'lucide-react';
import { api } from '../api/client';
import type { Bucket, TimelineEvent } from '../api/types';
import { fmtDate, fmtNum, tzLabel, useTzMode } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { GROUPS, GROUP_OF } from '../lib/palette';
import { toCss } from '../lib/zoom';
import { TipRow, categorySeries, groupSeries, niceTicks, useTip } from '../components/charts';
import { useItemMenu } from '../examine/itemMenu';
import {
  Badge, Button, Card, Chip, EmptyState, ListRow, PillTabs, RowList, Skeleton, SkeletonGroup, StatNumber, useMeasure,
} from '../ui';
import { Page, PageHead, Pager } from './screenKit';
import { XlsxButton } from '../features/exports';
import './Timeline.css';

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
/** Short axis label (the tooltip shows the full one). */
function axisLabel(t: string, b: Bucket): string {
  const s = t.replace('T', ' ');
  return b === 'year' ? s.slice(0, 4) : b === 'month' ? s.slice(0, 7) : b === 'day' ? s.slice(5, 10) : `${s.slice(5, 10)} ${s.slice(11, 13)}h`;
}

const BUCKETS: { id: Bucket; label: string }[] = [
  { id: 'auto', label: 'Auto' }, { id: 'year', label: 'Year' }, { id: 'month', label: 'Month' }, { id: 'day', label: 'Day' }, { id: 'hour', label: 'Hour' },
];
const H = 260, PT = 38, PB = 30, PL = 46, PR = 8;

/** Rounded-corner rectangle path: rt = top radius, rb = bottom radius. */
function rr(x: number, y: number, w: number, h: number, rt: number, rb: number): string {
  rt = Math.max(0, Math.min(rt, w / 2, h / 2));
  rb = Math.max(0, Math.min(rb, w / 2, h / 2));
  return `M${x},${y + rt}Q${x},${y} ${x + rt},${y}H${x + w - rt}Q${x + w},${y} ${x + w},${y + rt}V${y + h - rb}Q${x + w},${y + h} ${x + w - rb},${y + h}H${x + rb}Q${x},${y + h} ${x},${y + h - rb}Z`;
}

/** Day key and header text in the current display zone (UTC or local), matching fmtDate. */
function dayOf(ts: string): string { return fmtDate(ts, { zone: false }).slice(0, 10); }
function dayTitle(day: string): string {
  const d = new Date(`${day}T12:00:00Z`);
  if (isNaN(d.getTime())) return day;
  return `${d.toLocaleDateString('en-GB', { weekday: 'short', timeZone: 'UTC' })} ${day}`;
}

export default function Timeline() {
  const cid = useCaseId();
  const nav = useNavigate();
  const tz = useTzMode();
  const [params, setParams] = useSearchParams();
  const from = params.get('from') || '';
  const to = params.get('to') || '';
  const bucketReq = (params.get('bucket') || 'auto') as Bucket;
  const offGroups = useMemo(() => (params.get('off') || '').split(',').filter(Boolean), [params]);
  // 'Folder' is not a dated event source in the unfiltered timeline; passing it explicitly would add directory
  // mtimes when a group is switched off, so the totals would no longer match the unfiltered view.
  const cats = useMemo(() => GROUPS.filter(([g]) => !offGroups.includes(g)).flatMap(([, c]) => c).filter((c) => c !== 'Folder'), [offGroups]);
  const explicitCat = params.get('category') || '';
  const catParam = explicitCat || (offGroups.length ? cats.join(',') : undefined);
  const [page, setPage] = useState(1);
  const [drag, setDrag] = useState<{ a: number; b: number } | null>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [plotRef, plotSize] = useMeasure<HTMLDivElement>();
  const { node: tip, show, hide } = useTip();
  const itemMenu = useItemMenu();

  const tl = useQuery({
    queryKey: qk.sub(cid, 'timeline', from, to, bucketReq, catParam),
    queryFn: () => api.timeline(cid, { date_from: from || undefined, date_to: to || undefined, bucket: bucketReq, category: catParam }),
    placeholderData: (p) => p,
  });
  // Whole-case per-year totals → range presets (independent of the current zoom).
  const years = useQuery({
    queryKey: qk.sub(cid, 'timeline', '', '', 'year', catParam),
    queryFn: () => api.timeline(cid, { bucket: 'year', category: catParam }),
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
  const groupTotals = useMemo(() => {
    const t: Record<string, number> = {};
    for (const s of stacks) for (const [g, n] of Object.entries(s.byG)) t[g] = (t[g] || 0) + n;
    return t;
  }, [stacks]);
  const colTotal = (s: (typeof stacks)[number]) => groupsOn.reduce((a, g) => a + (s.byG[g] || 0), 0);
  const ticks = niceTicks(Math.max(1, ...stacks.map(colTotal)), 4);
  const top = ticks[ticks.length - 1] || 1;
  const totalEvents = buckets.reduce((s, b) => s + b.count, 0);
  const peak = stacks.reduce<{ i: number; n: number }>((m, s, i) => { const n = colTotal(s); return n > m.n ? { i, n } : m; }, { i: -1, n: 0 });

  // geometry at the real (CSS-pixel) width → crisp text, no stretched SVG
  const W = Math.max(360, Math.round(toCss(plotSize.width)) || 1000);
  const innerW = W - PL - PR;
  const bw = buckets.length ? innerW / buckets.length : innerW;
  const gap = Math.max(1, Math.min(10, bw * 0.32));
  const barW = Math.max(1.5, Math.min(26, bw - gap));
  const plotH = H - PT - PB;
  const yOf = (v: number) => PT + plotH - (plotH * v) / top;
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
  const every = Math.max(1, Math.ceil(buckets.length / Math.max(4, Math.floor(innerW / 76))));

  // range presets: whole case + each year that has events
  const yearRows = (years.data?.buckets || []).filter((b) => b.count > 0);
  const presetOf = (t: string) => ({ from: t, to: bucketEnd(t, 'year') });
  const rangeSel = !from && !to ? 'all' : yearRows.find((y) => { const p = presetOf(y.t); return p.from === from && p.to === to; })?.t ?? 'custom';
  const rangeTabs = [
    { id: 'all', label: 'Entire case', count: years.data ? fmtNum(yearRows.reduce((s, y) => s + y.count, 0)) : undefined },
    ...yearRows.map((y) => ({ id: y.t, label: y.t.slice(0, 4), count: fmtNum(y.count) })),
    ...(rangeSel === 'custom' ? [{ id: 'custom', label: 'Zoomed' }] : []),
  ];

  const toggleGroup = (g: string) => { const n = offGroups.includes(g) ? offGroups.filter((x) => x !== g) : [...offGroups, g]; set({ off: n.join(',') || undefined }); };
  const openRange = () => nav(analyseHref(cid, { filters: { date_from: from || undefined, date_to: to || undefined, category: explicitCat ? explicitCat.split(',') : offGroups.length ? cats : undefined } }));

  // events grouped by day (display zone)
  const days = useMemo(() => {
    const out: { day: string; items: TimelineEvent[] }[] = [];
    for (const e of ev.data?.items || []) {
      const d = dayOf(e.ts);
      if (!out.length || out[out.length - 1].day !== d) out.push({ day: d, items: [] });
      out[out.length - 1].items.push(e);
    }
    return out;
  }, [ev.data, tz]);

  const hovered = hoverIdx != null ? stacks[hoverIdx] : null;

  return (
    <Page className="tl-page">
      <PageHead title="Timeline"
        subtitle={<>Item dates and artifact timestamps ({tzLabel()}). Drag across the chart to zoom into a period; click a column to open that {bucket}.</>}
        actions={<>
          {(from || to) && <Button variant="secondary" leadingIcon={<ZoomOut />} onClick={() => set({ from: undefined, to: undefined, bucket: undefined })}>Reset zoom</Button>}
          <XlsxButton cid={cid} kind="timeline" variant="secondary" label="Excel" params={{ date_from: from || undefined, date_to: to || undefined, category: catParam }} title="Every event in the current range and categories to Excel (time, kind, title, path, SHA-256)" />
          <Button variant="secondary" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/super-timeline`)} title="Every timestamped event incl. file-system MACB / $FN times, logs and records, with time-basis notes">Super timeline</Button>
          <Button variant="primary" trailingIcon={<ArrowRight />} onClick={openRange}>Open range in Analyse</Button>
        </>} />

      <Card className="tl-chartcard" padding="lg">
        <div className="tl-top">
          <div className="tl-hero">
            <StatNumber size="xl" value={fmtNum(totalEvents)} label={<>events<br />{from || to ? 'in the selected range' : 'across the case'}</>} labelPosition="right" />
            <div className="tl-range ui-tnum">
              <Clock size={14} aria-hidden="true" />
              {from || to ? <>{fmtDate(from || null, { seconds: false })} → {fmtDate(to || null, { seconds: false })}</> : 'Entire case'}
              <span className="tl-range__per">· per {bucket}{bucketReq === 'auto' ? ' (auto)' : ''}</span>
            </div>
          </div>
          <PillTabs aria-label="Bucket size" size="sm" items={BUCKETS.map((b) => ({ id: b.id, label: b.label }))} value={bucketReq}
            onChange={(id) => set({ bucket: id === 'auto' ? undefined : id })} />
        </div>

        <div className="tl-presets">
          <span className="ui-micro xs-muted">Range</span>
          <PillTabs aria-label="Range preset" variant="outline" size="sm" items={rangeTabs} value={rangeSel}
            onChange={(id) => { if (id === 'all') set({ from: undefined, to: undefined, bucket: undefined }); else if (id !== 'custom') set({ ...presetOf(id), bucket: undefined }); }} />
          {explicitCat && <Chip tone="lavender" size="sm" onRemove={() => set({ category: undefined })} removeLabel="Clear category">Category: {explicitCat}</Chip>}
        </div>

        <div className="tl-plot" ref={plotRef}>
          {tl.isLoading ? <SkeletonGroup><Skeleton variant="rect" height={H} /></SkeletonGroup> : !buckets.length ? (
            <EmptyState icon={<Clock />} title="No dated events" description="Nothing in this range. Reset the zoom or re-enable categories." />
          ) : (
            <svg ref={svgRef} className="tl-svg" width="100%" height={H} viewBox={`0 0 ${W} ${H}`} role="img"
              aria-label={`Events per ${bucket}: ${fmtNum(totalEvents)} in total${peak.i >= 0 ? `, peak ${fmtNum(peak.n)} in ${bucketLabel(stacks[peak.i].t, bucket)}` : ''}`}
              onMouseDown={(e) => { if (e.button !== 0) return; const i = idxAt(e.clientX); setDrag({ a: i, b: i }); }}
              onMouseMove={(e) => { const i = idxAt(e.clientX); setHoverIdx(i); if (drag) setDrag({ ...drag, b: i }); }}
              onMouseUp={commitDrag} onMouseLeave={() => { if (drag) commitDrag(); setHoverIdx(null); hide(); }}>
              {ticks.map((t) => (
                <g key={t}>
                  <line x1={PL} x2={W - PR} y1={yOf(t)} y2={yOf(t)} className={t === 0 ? 'tl-base' : 'tl-grid'} />
                  <text x={PL - 10} y={yOf(t) + 4} textAnchor="end" className="tl-tick">{fmtNum(t)}</text>
                </g>
              ))}
              {drag && (
                <rect className="tl-brush" x={PL + Math.min(drag.a, drag.b) * bw} y={PT - 10}
                  width={(Math.abs(drag.b - drag.a) + 1) * bw} height={plotH + 10} rx={12} />
              )}
              {stacks.map((s, i) => {
                const x = PL + i * bw + (bw - barW) / 2;
                const segs = groupsOn.map((g) => ({ g, n: s.byG[g] || 0 })).filter((x2) => x2.n);
                const tot = segs.reduce((a, x2) => a + x2.n, 0);
                const dim = hoverIdx != null && hoverIdx !== i && !drag;
                let y = yOf(0);
                const r = Math.min(barW / 2, 7);
                return (
                  <g key={s.t} className="tl-col" opacity={dim ? 0.45 : 1}
                    onMouseMove={(e) => show(e, <>
                      <b>{bucketLabel(s.t, bucket)}</b> · {fmtNum(tot)} event{tot === 1 ? '' : 's'}
                      {segs.map((x2) => <TipRow key={x2.g} color={groupSeries(x2.g)} label={x2.g} value={fmtNum(x2.n)} />)}
                      {!drag && tot > 0 && <div className="xs-tip__sub" style={{ marginTop: 4 }}>click to zoom · drag to select a range</div>}
                    </>)}>
                    <rect x={PL + i * bw} y={PT - 10} width={bw} height={plotH + 10} fill="transparent" />
                    {tot === 0 && <circle cx={x + barW / 2} cy={yOf(0) - 3} r={Math.min(2.5, barW / 2)} className="tl-zero" />}
                    {segs.map((sg, si) => {
                      const h = Math.max(si === segs.length - 1 && segs.length === 1 ? 3 : 1.5, (plotH * sg.n) / top);
                      y -= h;
                      const isTop = si === segs.length - 1, isBottom = si === 0;
                      return <path key={sg.g} d={rr(x, y, barW, Math.max(0.5, h - (isTop ? 0 : 1.5)), isTop ? r : 0, isBottom ? r : 0)} fill={groupSeries(sg.g)} />;
                    })}
                    {i % every === 0 && <text x={PL + i * bw + bw / 2} y={H - 8} textAnchor="middle" className="tl-xlabel">{axisLabel(s.t, bucket)}</text>}
                  </g>
                );
              })}
              {hovered && !drag && (() => {
                const tot = colTotal(hovered);
                if (!tot) return null;
                const cx = PL + hoverIdx! * bw + bw / 2;
                const label = fmtNum(tot);
                const w = 18 + label.length * 7.4;
                const yTop = yOf(tot) - 30;
                return (
                  <g className="tl-chip" pointerEvents="none">
                    <rect x={Math.max(PL, Math.min(W - PR - w, cx - w / 2))} y={Math.max(2, yTop)} width={w} height={22} rx={11} />
                    <text x={Math.max(PL + w / 2, Math.min(W - PR - w / 2, cx))} y={Math.max(2, yTop) + 15} textAnchor="middle">{label}</text>
                  </g>
                );
              })()}
            </svg>
          )}
        </div>

        <div className="tl-legend">
          {GROUPS.map(([g]) => {
            const on = !offGroups.includes(g);
            return (
              <Chip key={g} tone="outline" size="sm" className={on ? 'tl-gchip' : 'tl-gchip is-off'} aria-pressed={on}
                title={on ? `Hide ${g}` : `Show ${g}`} onClick={() => toggleGroup(g)}
                icon={<span className="tl-gdot" style={{ background: groupSeries(g) }} />}>
                {g}{on && groupTotals[g] ? <span className="tl-gcount ui-tnum">{fmtNum(groupTotals[g])}</span> : null}
              </Chip>
            );
          })}
          <span className="tl-hint"><MousePointerClick size={13} aria-hidden="true" /> drag to zoom · click a column for that {bucket}</span>
        </div>
      </Card>

      <Card className="tl-events" title="Events" subtitle={`${fmtNum(ev.data?.total ?? 0)} in range, oldest first · times in ${tzLabel()}`}
        action={ev.data && ev.data.total > 100 ? <Pager page={page} pageSize={100} total={ev.data.total} onPage={setPage} /> : undefined}>
        {ev.isLoading ? <SkeletonGroup><Skeleton lines={8} /></SkeletonGroup> : !ev.data?.items.length ? <EmptyState size="sm" title="No events" description="Nothing dated in this range." /> : (
          <div className="tl-days">
            {days.map((d, di) => (
              <section key={d.day} className="tl-day" aria-label={dayTitle(d.day)}>
                <header className="tl-day__head">
                  <span className="tl-day__title">{dayTitle(d.day)}</span>
                  {(() => {
                    const partial = (di === 0 && page > 1) || (di === days.length - 1 && page * 100 < ev.data!.total);
                    return <Badge tone="neutral" variant="soft" size="sm" caps={false} title={partial ? 'This day continues on the adjacent page' : undefined}>
                      {fmtNum(d.items.length)}{partial ? '+' : ''} event{d.items.length === 1 && !partial ? '' : 's'}</Badge>;
                  })()}
                </header>
                <RowList aria-label={`Events on ${d.day}`} className="tl-rows">
                  {d.items.map((e) => (
                    <ListRow key={`${e.kind}${e.id}`} dense className="tl-row"
                      leading={<span className="tl-time ui-tnum">{fmtDate(e.ts, { zone: false }).slice(11)}</span>}
                      title={e.title || <span className="xs-muted">(untitled)</span>}
                      badge={<Badge size="sm" tone="neutral" variant="soft" caps={false} icon={<span className="tl-gdot" style={{ background: categorySeries(e.category) }} />}>{e.category}</Badge>}
                      metrics={[e.kind === 'artifact'
                        ? <Badge key="s" size="sm" tone="lavender" variant="soft" caps={false} title="Artifact timestamp">{e.field || 'artifact'}</Badge>
                        : <span key="s" className="tl-src" title="Item timestamp field">{e.field || 'item'}</span>]}
                      onClick={() => nav(analyseHref(cid, { filters: { ids: [e.item_id] }, item: e.item_id }))}
                      onContextMenu={(ev2) => itemMenu(ev2, { id: e.item_id, name: e.title || `Item ${e.item_id}`, category: e.category })} />
                  ))}
                </RowList>
              </section>
            ))}
          </div>
        )}
        {ev.data && ev.data.total > 100 && <Pager page={page} pageSize={100} total={ev.data.total} onPage={setPage} />}
      </Card>
      {tip}
    </Page>
  );
}
