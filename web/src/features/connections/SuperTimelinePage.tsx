// Route /cases/:caseId/super-timeline?types=&evidence=&custodian=&from=&to=&around=&minutes=&folders=&deleted=&bucket=
// One chronological list of every timestamped event (file-system MACB incl. $FN, document dates, e-mails, chats,
// browser, EVTX, USN, $LogFile, LNK, Prefetch, mobile usage, locations ...) with source and time-basis notes, a density
// chart with gap / spike indicators, a ±N minutes pivot, CSV / Excel export. Backend: analyser/features/supertimeline.py.
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle, ArrowUpRight, CalendarClock, ChevronLeft, ChevronRight, Crosshair, FileSpreadsheet, FileText, RefreshCw, Route, X,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, EmptyState, PillSelect, PillTabs, Skeleton, SkeletonGroup, cx } from '../../ui';
import { useCaseId, useTrackJob } from '../../lib/hooks';
import { fmtDate, fmtNum, useCaseTz, useTzDisplay } from '../../lib/format';
import { toast } from '../../components/ui';
import { openItemWindow } from '../../examine/itemMenu';
import { ExportJobButton } from '../exports';
import { provenanceHref, stApi, type StBucket, type StDensity, type StEvent, type StFilters, type StSummary } from './api';
import '../core/core.css';
import './connections.css';

const GROUP_LABEL: Record<string, string> = {
  fs: 'File system', documents: 'Documents', email: 'E-mail', web: 'Web', chat: 'Chats & calls', windows: 'Windows',
  mobile: 'Mobile', location: 'Locations', other: 'Other',
};
const GROUP_ORDER = ['fs', 'documents', 'email', 'web', 'chat', 'windows', 'mobile', 'location', 'other'];
const groupColor = (g: string) => `var(--series-${(GROUP_ORDER.indexOf(g) % 8 + 8) % 8 + 1})`;
const BUCKETS = ['auto', 'year', 'month', 'day', 'hour', 'minute'];
const MINUTES = [1, 5, 10, 30, 60, 240];
const csvList = (s: string | null) => (s || '').split(',').map((x) => x.trim()).filter(Boolean);

export function SuperTimelinePage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const tz = useCaseTz();
  useTzDisplay();
  const [params, setParams] = useSearchParams();
  const filters: StFilters = useMemo(() => ({
    types: csvList(params.get('types')), evidence: csvList(params.get('evidence')).map(Number).filter(Boolean),
    custodian: csvList(params.get('custodian')).map(Number).filter(Boolean),
    date_from: params.get('from') || undefined, date_to: params.get('to') || undefined,
    around: params.get('around') || undefined, minutes: Number(params.get('minutes')) || 10,
    folders: params.get('folders') === '1', deleted: params.get('deleted') === '1',
  }), [params]);
  const bucket = BUCKETS.includes(params.get('bucket') || '') ? params.get('bucket')! : 'auto';
  const dir = params.get('dir') === 'desc' ? 'desc' : 'asc';
  const setParam = (patch: Record<string, string | null>, replace = false) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) { if (v == null || v === '') p.delete(k); else p.set(k, v); }
    setParams(p, { replace });
  };
  const [cursor, setCursor] = useState<{ c: string | null; d: 'asc' | 'desc' | 'before' | 'desc_before' }>({ c: null, d: dir });
  useEffect(() => { setCursor({ c: null, d: dir }); }, [params]); // eslint-disable-line react-hooks/exhaustive-deps
  const [selId, setSelId] = useState<number | null>(null);

  const sum = useQuery({ queryKey: ['case', cid, 'supertimeline', 'summary'], queryFn: () => stApi.summary(cid), meta: { silent: true } });
  const built = !!sum.data?.state.built;
  const ev = useQuery({
    queryKey: ['case', cid, 'supertimeline', 'events', filters, cursor],
    queryFn: () => stApi.events(cid, filters, cursor.c, cursor.d, 100),
    enabled: built, placeholderData: keepPreviousData, meta: { silent: true },
  });
  const dens = useQuery({
    queryKey: ['case', cid, 'supertimeline', 'density', { ...filters, around: filters.around }, bucket],
    queryFn: () => stApi.density(cid, filters, bucket),
    enabled: built, placeholderData: keepPreviousData, meta: { silent: true },
  });

  const [jobId, setJobId] = useState<number | null>(null);
  const job = useTrackJob(jobId).data;
  const rebuild = useMutation({
    mutationFn: (full: boolean) => stApi.rebuild(cid, full),
    onSuccess: (r) => setJobId(r.job_id),
    onError: (e) => toast('error', 'Could not build the super timeline', (e as Error).message),
  });
  useEffect(() => {
    if (job?.status === 'done') { toast('success', 'Super timeline built', job.message || ''); qc.invalidateQueries({ queryKey: ['case', cid, 'supertimeline'] }); setJobId(null); }
    if (job?.status === 'failed') { toast('error', 'Super timeline build failed', job.message || ''); setJobId(null); }
  }, [job?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const building = rebuild.isPending || !!jobId;

  const s = sum.data;
  const items = ev.data?.items || [];
  const sel = items.find((e) => e.id === selId) || null;
  const typeNote = (k: string) => s?.types.find((t) => t.key === k)?.note;
  const pivot = (e: StEvent, minutes = filters.minutes || 10) => { setParam({ around: `event:${e.id}`, minutes: String(minutes), from: null, to: null }); setSelId(e.id); };

  if (sum.isLoading) return <div className="fx-page ui-app"><SkeletonGroup><Skeleton lines={8} /></SkeletonGroup></div>;
  if (!built) {
    return (
      <div className="fx-page cn-page ui-app">
        <Head s={s} />
        <Card>
          <EmptyState icon={<CalendarClock />} title="The super timeline has not been built for this case"
            description={s?.state.reason ? `State: ${s.state.reason}. It is built automatically at the end of processing; build it now for cases processed earlier.` : 'It is built automatically at the end of processing.'}
            actions={<Button variant="primary" leadingIcon={<RefreshCw size={15} />} loading={building} onClick={() => rebuild.mutate(true)}>Build super timeline</Button>} />
        </Card>
      </div>
    );
  }

  const win = ev.data?.window;
  return (
    <div className="fx-page cn-page st-page ui-app">
      <Head s={s} actions={<>
        {s?.state.stale && <Badge tone="warn" variant="soft" dot title={s.state.reason || ''}>Not up to date</Badge>}
        <Button size="sm" variant={s?.state.stale ? 'primary' : 'ghost'} leadingIcon={<RefreshCw size={14} />} loading={building}
          title={s?.state.stale ? s.state.reason || '' : 'Rebuild the event table from the case data'}
          onClick={() => rebuild.mutate(!!s?.state.needs_full || !s?.state.stale)}>{s?.state.stale ? 'Update' : 'Rebuild'}</Button>
        <ExportJobButton cid={cid} label="CSV" icon={<FileText size={14} />} title="Every event matching the filters, UTC + case time zone, with source notes"
          start={() => stApi.export(cid, 'csv', filters, tz)} />
        <ExportJobButton cid={cid} label="Excel" icon={<FileSpreadsheet size={14} />} title="Excel workbook with a source & integrity sheet"
          start={() => stApi.export(cid, 'xlsx', filters, tz)} />
      </>} />

      <div className="st-cols">
        <Filters s={s!} filters={filters} setParam={setParam} />
        <div className="st-main">
          {win && (
            <div className="st-pivot" role="status">
              <Crosshair size={15} aria-hidden="true" />
              <span>±{win.minutes} min around <b>{fmtDate(win.center)}</b></span>
              <PillSelect label="Window" size="sm" value={String(filters.minutes || 10)} onChange={(v) => setParam({ minutes: v })}
                options={MINUTES.map((m) => ({ value: String(m), label: m >= 60 ? `±${m / 60} h` : `±${m} min` }))} />
              <Button size="sm" variant="ghost" leadingIcon={<X size={14} />} onClick={() => setParam({ around: null, minutes: null })}>Clear</Button>
            </div>
          )}
          <Card className="st-chart" padding="sm" title="Event density" action={
            <PillTabs aria-label="Bucket" size="sm" value={bucket} onChange={(v) => setParam({ bucket: v === 'auto' ? null : v }, true)}
              items={BUCKETS.map((b) => ({ id: b, label: b[0].toUpperCase() + b.slice(1) }))} />}>
            {dens.data ? <Density d={dens.data} onPick={(b) => setParam({ from: b.from, to: b.to, around: null, bucket: null })} /> : <Skeleton variant="rect" height={140} />}
          </Card>
          <Card className="st-list" padding="none" aria-label="Events">
            <div className="st-list__bar">
              <span className="ui-small ui-muted">{ev.data?.total != null ? `${fmtNum(ev.data.total)}${ev.data.total_capped ? '+' : ''} events` : '…'}</span>
              <PillTabs aria-label="Order" size="sm" value={dir} onChange={(v) => setParam({ dir: v === 'desc' ? 'desc' : null })}
                items={[{ id: 'asc', label: 'Oldest first' }, { id: 'desc', label: 'Newest first' }]} />
              <span className="fx-grow" />
              <Button size="sm" variant="ghost" leadingIcon={<ChevronLeft size={14} />} disabled={!ev.data?.prev_cursor}
                onClick={() => setCursor({ c: ev.data!.prev_cursor, d: dir === 'desc' ? 'desc_before' : 'before' })}>Previous</Button>
              <Button size="sm" variant="ghost" trailingIcon={<ChevronRight size={14} />} disabled={!ev.data?.next_cursor}
                onClick={() => setCursor({ c: ev.data!.next_cursor, d: dir })}>Next</Button>
            </div>
            <div className="st-table ui-scroll">
              {ev.isLoading ? <Skeleton lines={10} /> : items.length === 0 ? <EmptyState size="sm" icon={<CalendarClock />} title="No events" description="No event matches the filters." /> : (
                <table className="st-tbl">
                  <thead><tr><th>Time</th><th>Type</th><th title="MACB = Modified, Accessed, metadata Changed, Born (created)">MACB / field</th><th>Description</th><th>Evidence</th><th>Time basis</th></tr></thead>
                  <tbody>
                    {items.map((e) => (
                      <tr key={e.id} className={cx(e.id === selId && 'is-selected', win?.event_id === e.id && 'is-pivot', e.deleted && 'is-deleted')}
                        onClick={() => setSelId(e.id)} onDoubleClick={() => { if (e.item_id) openItemWindow(cid, e.item_id, e.title || undefined); }}>
                        <td className="ui-mono st-time">{fmtDate(e.ts)}</td>
                        <td><span className="st-dot" style={{ background: groupColor(e.group) }} aria-hidden="true" />{e.etype}</td>
                        <td className="ui-mono">{e.sub || ''}</td>
                        <td className="st-desc"><span className="ui-ellipsis" title={e.path || ''}>{e.title || e.path || '—'}</span>{e.deleted && <Badge size="sm" tone="alert" variant="soft">deleted</Badge>}</td>
                        <td className="ui-ellipsis">{e.evidence || ''}</td>
                        <td>{e.basis_label ? <Badge size="sm" tone={e.basis === 'local_unknown' ? 'warn' : 'neutral'} variant="soft">{e.basis_label}</Badge> : <span className="ui-small ui-muted">UTC</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </Card>
        </div>
        <Card className="st-side" padding="none" as="aside" aria-label="Event detail and notes">
          {sel ? (
            <div className="fx-nodecard">
              <div className="fx-nodecard__txt">
                <b className="fx-break">{sel.title || sel.path || sel.etype}</b>
                <span className="ui-small ui-muted">{sel.type_label}{sel.sub_label ? ` · ${sel.sub_label}` : ''}</span>
              </div>
              <dl className="fx-kv">
                <div className="fx-kv__row"><dt>Time</dt><dd>{fmtDate(sel.ts)}<div className="ui-small ui-muted">{sel.ts}</div></dd></div>
                <div className="fx-kv__row"><dt>Time basis</dt><dd>{sel.basis_label || 'UTC'}{sel.ts_basis ? <div className="ui-small ui-muted">{sel.ts_basis}</div> : null}</dd></div>
                {sel.path && <div className="fx-kv__row"><dt>Path</dt><dd className="fx-break ui-mono">{sel.path}</dd></div>}
                {sel.evidence && <div className="fx-kv__row"><dt>Evidence</dt><dd>{sel.evidence}{sel.custodian ? ` · ${sel.custodian}` : ''}</dd></div>}
                {sel.sha256 && <div className="fx-kv__row"><dt>SHA-256</dt><dd className="fx-break ui-mono">{sel.sha256}</dd></div>}
                <div className="fx-kv__row"><dt>Source</dt><dd className="ui-small">{typeNote(sel.etype)}</dd></div>
              </dl>
              <div className="fx-nodecard__actions">
                <Button size="sm" variant="primary" leadingIcon={<Crosshair size={14} />} onClick={() => pivot(sel)}>±{filters.minutes || 10} min around</Button>
                {sel.item_id && <Button size="sm" variant="secondary" leadingIcon={<ArrowUpRight size={14} />} onClick={() => openItemWindow(cid, sel.item_id!, sel.title || undefined)}>Open item</Button>}
                {(sel.artifact_id || sel.item_id) && <Button size="sm" variant="ghost" leadingIcon={<Route size={14} />}
                  onClick={() => nav(provenanceHref(cid, sel.artifact_id ? { artifact: sel.artifact_id } : { item: sel.item_id! }))}>Provenance</Button>}
              </div>
            </div>
          ) : <div className="fx-conn__intro ui-small ui-muted">Select an event for its source, time basis and actions. Double-click opens the item.</div>}
          <Notes s={s!} />
        </Card>
      </div>
    </div>
  );
}

function Head({ s, actions }: { s?: StSummary; actions?: React.ReactNode }) {
  return (
    <header className="fx-head">
      <div className="fx-head__title">
        <h1 className="ui-display-l">Super timeline</h1>
        <div className="ui-muted fx-head__sub">
          {s?.state.built ? <>{fmtNum(s.total)} events · {s.span.from ? `${fmtDate(s.span.from, { seconds: false })} – ${fmtDate(s.span.to, { seconds: false })}` : 'no dated events'} · built {fmtDate(s.state.built_at, { seconds: false })}</>
            : 'Every timestamped event of the case in one list'}
        </div>
      </div>
      {actions && <div className="fx-head__actions">{actions}</div>}
    </header>
  );
}

function Filters({ s, filters, setParam }: { s: StSummary; filters: StFilters; setParam: (p: Record<string, string | null>, r?: boolean) => void }) {
  const groups = useMemo(() => {
    const m = new Map<string, StSummary['types']>();
    s.types.forEach((t) => { if (!m.has(t.group)) m.set(t.group, []); m.get(t.group)!.push(t); });
    return GROUP_ORDER.filter((g) => m.has(g)).map((g) => [g, m.get(g)!] as const);
  }, [s.types]);
  const sel = new Set(filters.types || []);
  const setTypes = (next: Set<string>) => setParam({ types: [...next].sort().join(',') || null });
  const toggleList = (key: 'evidence' | 'custodian', id: number) => {
    const cur = new Set((filters[key] || []) as number[]);
    if (cur.has(id)) cur.delete(id); else cur.add(id);
    setParam({ [key]: [...cur].sort((a, b) => a - b).join(',') || null });
  };
  return (
    <Card className="st-filters ui-scroll" padding="sm" as="aside" aria-label="Filters">
      <div className="st-fsec">
        <div className="ui-micro ui-muted">Window</div>
        <label className="st-date"><span className="ui-small">From</span>
          <input className="fx-input" type="datetime-local" value={(filters.date_from || '').slice(0, 16)} onChange={(e) => setParam({ from: e.target.value || null, around: null })} /></label>
        <label className="st-date"><span className="ui-small">To</span>
          <input className="fx-input" type="datetime-local" value={(filters.date_to || '').slice(0, 16)} onChange={(e) => setParam({ to: e.target.value || null, around: null })} /></label>
        <span className="ui-small ui-muted">Dates are read as UTC.</span>
      </div>
      <div className="st-fsec">
        <div className="st-fsec__head"><span className="ui-micro ui-muted">Event types</span>{sel.size > 0 && <Button size="sm" variant="ghost" onClick={() => setTypes(new Set())}>All</Button>}</div>
        {groups.map(([g, ts]) => {
          const all = ts.every((t) => sel.has(t.key));
          return (
            <div key={g} className="st-group">
              <Checkbox checked={all} indeterminate={!all && ts.some((t) => sel.has(t.key))}
                label={<><span className="st-dot" style={{ background: groupColor(g) }} aria-hidden="true" /><b>{GROUP_LABEL[g] || g}</b> <span className="ui-muted">{fmtNum(ts.reduce((a, t) => a + t.count, 0))}</span></>}
                onChange={(on) => { const n = new Set(sel); ts.forEach((t) => (on ? n.add(t.key) : n.delete(t.key))); setTypes(n); }} />
              <div className="st-types">
                {ts.map((t) => (
                  <Checkbox key={t.key} checked={sel.has(t.key)} title={t.note}
                    label={<><span className="ui-mono">{t.key}</span> <span className="ui-muted">{fmtNum(t.count)}</span></>}
                    onChange={(on) => { const n = new Set(sel); if (on) n.add(t.key); else n.delete(t.key); setTypes(n); }} />
                ))}
              </div>
            </div>
          );
        })}
      </div>
      {s.evidence.length > 1 && (
        <div className="st-fsec">
          <div className="ui-micro ui-muted">Evidence</div>
          {s.evidence.map((e) => <Checkbox key={e.id} checked={(filters.evidence || []).includes(e.id)} label={<>{e.label} <span className="ui-muted">{fmtNum(e.count)}</span></>} onChange={() => toggleList('evidence', e.id)} />)}
        </div>
      )}
      {s.custodians.length > 0 && (
        <div className="st-fsec">
          <div className="ui-micro ui-muted">Custodian</div>
          {s.custodians.map((c) => <Checkbox key={c.id} checked={(filters.custodian || []).includes(c.id)} label={c.name} onChange={() => toggleList('custodian', c.id)} />)}
        </div>
      )}
      <div className="st-fsec">
        <Checkbox checked={!!filters.folders} label="Include folder times" onChange={(on) => setParam({ folders: on ? '1' : null })} />
        <Checkbox checked={!!filters.deleted} label="Deleted items only" onChange={(on) => setParam({ deleted: on ? '1' : null })} />
      </div>
    </Card>
  );
}

function Notes({ s }: { s: StSummary }) {
  return (
    <div className="st-notes ui-scroll">
      <p className="ui-small ui-muted">{s.label}</p>
      {s.evidence.map((e) => (
        <div key={e.id} className="st-note">
          <b className="ui-small">{e.label}</b>
          <span className="ui-small ui-muted">{e.timezone ? `Time zone ${e.timezone.tz_name} (${e.timezone.source})` : 'No evidence time zone set'}</span>
          <ul>{e.notes.map((n, i) => <li key={i} className="ui-small">{i < e.notes.length - 1 && <AlertTriangle size={12} aria-hidden="true" />} {n}</li>)}</ul>
        </div>
      ))}
    </div>
  );
}

const CH = 150, PL = 40, PB = 22, PT = 10;
function Density({ d, onPick }: { d: StDensity; onPick: (r: { from: string; to: string }) => void }) {
  const [w, setW] = useState(900);
  const bs = d.buckets;
  if (!bs.length) return <EmptyState size="sm" icon={<CalendarClock />} title="No dated events" description={d.out_of_range ? `${fmtNum(d.out_of_range)} event(s) have dates outside 1970–2100.` : undefined} />;
  const max = Math.max(1, ...bs.map((b) => b.count));
  const bw = Math.max(1, (w - PL - 8) / bs.length);
  const y = (n: number) => CH - PB - ((CH - PB - PT) * n) / max;
  const idx = new Map(bs.map((b, i) => [b.t, i]));
  const end = (b: StBucket, i: number) => (bs[i + 1]?.t ?? b.t);
  return (
    <div className="st-density" ref={(el) => { if (el && Math.abs(el.clientWidth - w) > 4) setW(el.clientWidth); }}>
      <svg width="100%" height={CH} viewBox={`0 0 ${w} ${CH}`} role="img" aria-label={`Event density per ${d.bucket}`}>
        {d.gaps.map((g, i) => {
          const a = idx.get(g.from) ?? 0, z = idx.get(g.to) ?? a;
          return <rect key={`g${i}`} x={PL + a * bw} y={PT} width={Math.max(1, (z - a) * bw)} height={CH - PB - PT} className="st-gap"><title>{`Gap: no events ${g.from} – ${g.to} (${g.buckets} ${d.bucket}s)`}</title></rect>;
        })}
        <line x1={PL} x2={w} y1={CH - PB} y2={CH - PB} className="st-axis" />
        <text x={PL - 6} y={PT + 8} textAnchor="end" className="st-tick">{fmtNum(max)}</text>
        <text x={PL - 6} y={CH - PB} textAnchor="end" className="st-tick">0</text>
        {bs.map((b, i) => {
          let acc = 0;
          return (
            <g key={b.t} className="st-bar" onClick={() => onPick({ from: b.t, to: end(b, i) })}>
              <title>{`${b.t} · ${fmtNum(b.count)} events${Object.entries(b.by_group).map(([g, n]) => `\n${GROUP_LABEL[g] || g}: ${fmtNum(n)}`).join('')}`}</title>
              <rect x={PL + i * bw} y={PT} width={bw} height={CH - PB - PT} fill="transparent" />
              {GROUP_ORDER.filter((g) => b.by_group[g]).map((g) => {
                const n = b.by_group[g];
                const y0 = y(acc + n), h = y(acc) - y(acc + n);
                acc += n;
                return <rect key={g} x={PL + i * bw + (bw > 3 ? 0.5 : 0)} y={y0} width={Math.max(0.8, bw - (bw > 3 ? 1 : 0))} height={Math.max(0, h)} style={{ fill: groupColor(g) }} />;
              })}
            </g>
          );
        })}
        {d.spikes.map((sp) => {
          const i = idx.get(sp.t);
          if (i == null) return null;
          const cxp = PL + i * bw + bw / 2;
          return <path key={sp.t} d={`M${cxp - 5},${PT - 2} L${cxp + 5},${PT - 2} L${cxp},${PT + 6} Z`} className="st-spike"><title>{`Spike: ${fmtNum(sp.count)} events (median ${fmtNum(sp.median)})`}</title></path>;
        })}
        <text x={PL} y={CH - 6} className="st-tick">{bs[0].t.slice(0, 16).replace('T', ' ')}</text>
        <text x={w - 4} y={CH - 6} textAnchor="end" className="st-tick">{bs[bs.length - 1].t.slice(0, 16).replace('T', ' ')}</text>
      </svg>
      <div className="st-legend ui-small">
        {GROUP_ORDER.filter((g) => bs.some((b) => b.by_group[g])).map((g) => <span key={g}><span className="st-dot" style={{ background: groupColor(g) }} />{GROUP_LABEL[g]}</span>)}
        {d.gaps.length > 0 && <span><span className="st-gapkey" />{d.gaps.length} gap{d.gaps.length > 1 ? 's' : ''}</span>}
        {d.spikes.length > 0 && <span>▼ {d.spikes.length} spike{d.spikes.length > 1 ? 's' : ''}</span>}
        <span className="ui-muted" title={`${d.method?.gap}; ${d.method?.spike}`}>Gaps / spikes: statistical indicators, not findings · click a bar to zoom (UTC buckets)</span>
      </div>
    </div>
  );
}
