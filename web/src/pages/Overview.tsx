// Examiner Overview (docs/DESIGN.md, ref1 composition). Every figure comes from the API (/overview, /cases/{c},
// /process/info, /timeline, /entities, /keyword-lists, /findings); a widget whose data is unavailable is hidden.
import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Boxes, CircleAlert, FileText, HardDrive, Info, ListChecks, TriangleAlert } from 'lucide-react';
import { api } from '../api/client';
import type { CaseDetail, Insight, Job, Overview as OverviewData, TimelineResponse } from '../api/types';
import { fmtBytes, fmtDate, fmtNum, useTzMode } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { actionHref } from '../lib/actions';
import { GROUPS, categoryColor, groupColor } from '../lib/palette';
import { insightKey, useReviewed } from '../lib/reviewed';
import { CategoryIcon } from '../components/CategoryIcon';
import {
  Avatar, AvatarStack, Badge, Button, Card, ChecklistItem, Dialog, EmptyState, IconButton, MiniBars, ProgressLine, RingProgress,
  SegmentedPillBar, Skeleton, SkeletonGroup, StatNumber, WeekCalendar, type CalendarEvent, type PillSegment,
} from '../ui';
import { useDensity, densityScale } from '../lib/density';
import { useShell } from '../examine/shell';
import { useEntityMenu } from '../examine/itemMenu';
import { useWorkbench } from '../examine/workbench';
import './Overview.css';
import { RecoveryCounts, type RecoverySummary } from '../features/images/recovery';
import { TagsOverviewCard } from '../features/tagkeys';
import { AppFinderOverviewCard } from '../features/appfinder/widgets';

const ENTITY_LABEL: Record<string, string> = { email: 'E-mail', phone: 'Phone', url: 'URL', domain: 'Domain', ip: 'IP', iban: 'IBAN', card: 'Card', btc: 'BTC', eth: 'ETH', person: 'Person' };
const FINANCIAL = new Set(['iban', 'card', 'btc', 'eth']);
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const BLOCKS = ['00–06', '06–12', '12–18', '18–24'];
const DAY = 86_400_000;

// ---------------------------------------------------------------- date helpers (YYYY-MM-DD strings are zone-free)
const pad = (n: number) => String(n).padStart(2, '0');
const ymd = (ms: number) => { const d = new Date(ms); return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`; };
const msOf = (day: string) => Date.parse(`${day}T00:00:00Z`);
const mondayOf = (day: string) => { const ms = msOf(day); return ymd(ms - ((new Date(ms).getUTCDay() + 6) % 7) * DAY); };
const addDays = (day: string, n: number) => ymd(msOf(day) + n * DAY);
const shortDay = (day: string) => { const d = new Date(msOf(day)); return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()].slice(0, 3)}`; };
const longDay = (day: string) => { const d = new Date(msOf(day)); return `${WEEKDAYS[(d.getUTCDay() + 6) % 7]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`; };
function weekTitle(mon: string) {
  const a = new Date(msOf(mon)); const b = new Date(msOf(addDays(mon, 6)));
  const sameMonth = a.getUTCMonth() === b.getUTCMonth();
  return `${a.getUTCDate()}${sameMonth ? '' : ` ${MONTHS[a.getUTCMonth()].slice(0, 3)}`} – ${b.getUTCDate()} ${MONTHS[b.getUTCMonth()].slice(0, 3)} ${b.getUTCFullYear()}`;
}
const monthSpan = (a: string, b: string) => {
  const m = (t: string) => MONTHS[Number(t.slice(5, 7)) - 1].slice(0, 3);
  return a.slice(0, 4) === b.slice(0, 4) ? `${m(a)}–${m(b)} ${b.slice(0, 4)}` : `${m(a)} ${a.slice(0, 4)} – ${m(b)} ${b.slice(0, 4)}`;
};
/** Share of a total that never claims "<1%" for an exact zero or "100%" while anything else exists. */
const pctOf = (n: number, total: number) => {
  if (!n || !total) return '0%';
  if (n >= total) return '100%';
  const p = (n / total) * 100;
  if (p < 1) return '<1%';
  if (p >= 99.5) return '>99%';
  return `${Math.round(p)}%`;
};
/** Full digits below a million (225,420); 1.2M above — the exact value goes in the tooltip/aria-label. */
const fmtBig = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e8 ? 0 : 1).replace(/\.0$/, '')}M` : fmtNum(n));
/** Processing statuses as stored by ingest (items.status), in bar order. */
const STATUS_GROUPS: { value: string; label: string; style: PillSegment['style'] }[] = [
  { value: 'ok', label: 'OK', style: 'solid' },
  { value: 'limit', label: 'Limit reached', style: 'lavender' },
  { value: 'encrypted', label: 'Encrypted', style: 'white' },
  { value: 'corrupt', label: 'Damaged', style: 'hatch' },
  { value: 'unsupported', label: 'Unsupported', style: 'outline' },
  { value: 'error', label: 'Error', style: 'lime' },
];

// ---------------------------------------------------------------- shared bits
function DrillButton({ label, onClick }: { label: string; onClick: () => void }) {
  return <IconButton glyph="arrow" variant="soft" size="sm" label={label} onClick={onClick} />;
}

/** Clickable bar row (category, file type, entity type…). */
function BarRow({ label, value, max, color, extra, onClick, title, onContextMenu }: {
  label: ReactNode; value: number; max: number; color?: string; extra?: ReactNode; onClick?: () => void; title?: string; onContextMenu?: (e: React.MouseEvent) => void;
}) {
  const w = max > 0 ? Math.max(2, (value / max) * 100) : 0;
  const body = (
    <>
      <span className="ov-bar__label">{label}</span>
      <span className="ov-bar__track"><span className="ov-bar__fill" style={{ width: `${w}%`, background: color ?? 'var(--contrast)' }} /></span>
      <span className="ov-bar__value ui-tnum">{fmtNum(value)}</span>
      {extra != null && <span className="ov-bar__extra ui-tnum">{extra}</span>}
    </>
  );
  return onClick
    ? <button type="button" className="ov-bar is-click" title={title} onClick={onClick} onContextMenu={onContextMenu}>{body}</button>
    : <div className="ov-bar" title={title}>{body}</div>;
}

// ---------------------------------------------------------------- hero: title, status pills, items
function Hero({ o, cs, cid }: { o: OverviewData; cs?: CaseDetail; cid: string }) {
  const nav = useNavigate();
  const shell = useShell();
  const compact = useDensity()[0] === 'compact';
  const info = useQuery({ queryKey: qk.sub(cid, 'info'), queryFn: () => api.caseInfo(cid), retry: false, meta: { silent: true } });
  const jobs = useQuery({ queryKey: qk.sub(cid, 'jobs'), queryFn: () => api.jobs(cid) });
  useTzMode();
  const lastProcessed = useMemo(() => {
    const done = (jobs.data || []).filter((j: Job) => j.kind === 'ingest' && j.status === 'done' && j.finished_at).map((j) => j.finished_at!);
    const ev = (cs?.evidence || []).map((e) => e.added_at).filter(Boolean) as string[];
    const all = done.length ? done : ev;
    return all.length ? all.reduce((a, b) => (a > b ? a : b)) : null;
  }, [jobs.data, cs?.evidence]);
  const i = info.data;
  const agency = i ? [i.agency, i.unit].filter(Boolean).join(' / ') : '';
  const nEv = cs?.evidence.length ?? 0;
  const sub = [
    i?.case_number || null,
    agency || null,
    i?.offence || null,
    cs ? `${nEv} evidence source${nEv === 1 ? '' : 's'}` : null,
    `${fmtBytes(o.totals.bytes)} indexed`,
    lastProcessed ? `last processed ${fmtDate(lastProcessed, { seconds: false })}` : null,
  ].filter(Boolean) as string[];

  const total = o.by_status.reduce((a, s) => a + s.count, 0);
  const count = (v: string) => o.by_status.find((s) => s.value === v)?.count ?? 0;
  // one segment per stored status — never merged, so the bar, its legend and the Analyse filter always agree
  const shown = STATUS_GROUPS.map((g) => ({ ...g, count: count(g.value) })).filter((g) => g.count > 0 || g.value === 'ok');
  const segments: PillSegment[] = shown.map((g) => ({
    id: g.value, label: g.label, value: g.count, style: g.style, inside: pctOf(g.count, total),
    description: `${g.label}: ${fmtNum(g.count)} item${g.count === 1 ? "" : "s"} (${pctOf(g.count, total)}) — show in Analyse`,
  }));
  const known = new Set(STATUS_GROUPS.map((g) => g.value));
  const other = o.by_status.filter((s) => !known.has(s.value) && s.count > 0);
  const retryable = count('limit') + count('error');
  const canRetry = retryable > 0 && !cs?.read_only && !cs?.portable_of;
  const byStatus = (v: string) => nav(analyseHref(cid, { filters: { status: [v] } }));
  const stats: { key: string; value: number; label: ReactNode; aria: string; title: string; go: () => void; size: 'xl' | 'l'; cls?: string }[] = [
    { key: 'items', value: o.totals.items, size: 'xl', cls: 'ov-items', label: <><FileText size={13} strokeWidth={1.8} aria-hidden="true" />Items</>, aria: 'items', title: 'Show all items in Analyse', go: () => nav(analyseHref(cid, {})) },
    { key: 'emails', value: o.totals.emails, size: 'l', label: 'E-mails', aria: 'e-mails', title: 'Show e-mails in Analyse', go: () => nav(analyseHref(cid, { filters: { category: ['Email'] } })) },
    { key: 'entities', value: o.totals.entities, size: 'l', label: 'Entities', aria: 'entities', title: 'Open Entities', go: () => nav(`/cases/${encodeURIComponent(cid)}/entities`) },
    { key: 'dups', value: o.totals.duplicates, size: 'l', label: 'Duplicates', aria: 'duplicates', title: 'Show exact duplicates in Analyse', go: () => nav(analyseHref(cid, { q: 'dup:yes' })) },
  ];

  return (
    <div className="ov-hero">
      <h1 className="ui-display-xl ov-title">{cs?.name ?? i?.name ?? 'Case'}</h1>
      {(cs?.read_only || cs?.portable_of || cs?.self_contained === false) && (
        <p className="ov-flags">
          {(cs?.read_only || cs?.portable_of) && <Badge tone="info" variant="soft" shape="pill" title={cs?.portable_of ? `Portable copy of “${cs.portable_of}” — examination only, nothing can be changed` : 'This case is read-only'}>Read-only portable case</Badge>}
          {cs?.self_contained === false && <Badge tone="warn" variant="soft" shape="pill" title="Some evidence was indexed without stored originals: the source media is still needed to open or export those files">Not self-contained — source evidence still required</Badge>}
        </p>
      )}
      <p className="ov-sub">{sub.map((s, k) => <span key={k}>{s}</span>)}</p>
      <div className="ov-status">
        <div className="ov-status__bar">
          <SegmentedPillBar aria-label="Processing status (click to filter)" segments={segments} labelStyle="none" minPillWidth={compact ? 52 : 64} height={compact ? 30 : 40}
            onSegmentClick={(s) => byStatus(String(s.id))} />
          <div className="ov-status__counts ui-tnum">
            {shown.map((g) => (
              <button type="button" key={g.value} className="ov-status__count" onClick={() => byStatus(g.value)} title={`Show ${g.label.toLowerCase()} items in Analyse`}>
                <i className={`ov-dot ov-dot--${g.value}`} aria-hidden="true" />{g.label} <b>{fmtNum(g.count)}</b>
              </button>
            ))}
            {other.map((s) => (
              <button type="button" key={s.value} className="ov-status__count" onClick={() => byStatus(s.value)}>{s.label ?? s.value} <b>{fmtNum(s.count)}</b></button>
            ))}
            {canRetry && (
              <button type="button" className="ov-link ov-status__retry" onClick={() => shell.openProcessor(cs?.path)}
                title={`${fmtNum(retryable)} item${retryable === 1 ? '' : 's'} stopped at a safety limit or failed — re-process them with other limits or tools`}>
                Retry problem items in Case Processor ↗
              </button>
            )}
          </div>
        </div>
        <div className="ov-stats" role="group" aria-label="Case totals">
          {stats.map((x) => (
            <button type="button" key={x.key} className={`ov-stat ${x.cls ?? ''}`} onClick={x.go} title={`${x.title} (${fmtNum(x.value)})`}>
              <StatNumber value={fmtBig(x.value)} size={x.size} aria-label={`${fmtNum(x.value)} ${x.aria}`} />
              <span className="ov-stat__label">{x.label}</span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- floating "This case" card
function ThisCase({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  const [reviewed] = useReviewed(cid);
  const findings = useQuery({ queryKey: qk.sub(cid, 'findings-summary'), queryFn: () => api.findingsSummary(cid), retry: false, meta: { silent: true } });
  const keyFindings = useQuery({ queryKey: qk.sub(cid, 'findings-summary', 'key'), queryFn: () => api.findingsSummary(cid, 'key'), retry: false, meta: { silent: true }, enabled: !!findings.data });
  const lists = useQuery({ queryKey: qk.sub(cid, 'keyword-lists'), queryFn: () => api.keywordLists(cid) });
  const rset = new Set(reviewed);
  const insightsDone = o.insights.filter((x) => rset.has(insightKey(x))).length;
  const run = (lists.data || []).filter((l) => l.last_run).length;
  const hasFindings = findings.data != null;
  const big = hasFindings ? findings.data!.total : o.totals.tagged;
  const go = (v: string) => nav(`/cases/${encodeURIComponent(cid)}/${v}`);
  return (
    <Card variant="floating" className="ov-thiscase" title="This case" headingLevel={2}
      action={<DrillButton label={hasFindings ? 'Open findings' : 'Open tags & export'} onClick={() => go(hasFindings ? 'findings' : 'tags')} />}>
      <StatNumber value={fmtNum(big)} size="xl" labelPosition="right"
        label={hasFindings
          ? <>findings bookmarked{keyFindings.data ? <><br /><span className="ov-ink">{fmtNum(keyFindings.data.total)} key</span></> : null}</>
          : <>items tagged<br /><span className="ov-ink">of {fmtNum(o.totals.items)} items</span></>} />
      <div className="ov-plines">
        <ProgressLine label="Insights reviewed" value={insightsDone} max={o.insights.length} valueText={`${insightsDone} / ${o.insights.length}`} tone="lime" />
        <ProgressLine label="Items tagged" value={o.totals.tagged} max={o.totals.items} valueText={`${fmtNum(o.totals.tagged)} / ${fmtNum(o.totals.items)}`} tone="lavender" />
        {lists.data && (lists.data.length
          ? <ProgressLine label="Keyword lists run" value={run} max={lists.data.length} valueText={`${run} / ${lists.data.length}`} tone="dark" />
          : (
            <div className="ov-cta">
              <span className="ov-cta__text"><ListChecks size={15} strokeWidth={1.8} aria-hidden="true" />No keyword lists yet</span>
              <Button size="sm" variant="secondary" onClick={() => go('keywords')}>Create list</Button>
            </div>
          ))}
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------- row A
function CustodianHero({ o, cs, cid }: { o: OverviewData; cs?: CaseDetail; cid: string }) {
  const nav = useNavigate();
  const top = o.by_custodian.find((c) => c.value);
  if (!top) return null;
  const name = top.label ?? top.value;
  const ev = (cs?.evidence || []).filter((e) => e.custodian === top.value).length;
  const go = () => nav(analyseHref(cid, { filters: { custodian: [top.value] } }));
  return (
    <Card padding="none" className="ov-person" aria-label={`Main custodian ${name}`}>
      <div className="ov-person__portrait" aria-hidden="true">{name.split(/\s+/).map((w) => w[0]).join('').slice(0, 2).toUpperCase()}</div>
      <div className="ov-person__foot ui-surface-dark">
        <div>
          <div className="ov-person__name">{name}</div>
          <div className="ov-person__role">Main custodian · {pctOf(top.count, o.totals.items)} of items{ev ? ` · ${ev} source${ev === 1 ? '' : 's'}` : ''}</div>
        </div>
        <button type="button" className="ov-person__chip ui-tnum" onClick={go} title={`Show ${name}'s items in Analyse`}>{fmtNum(top.count)} items</button>
      </div>
    </Card>
  );
}

function EmailsCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  const tl = useQuery({ queryKey: qk.sub(cid, 'timeline', 'ov-email-month'), queryFn: () => api.timeline(cid, { bucket: 'month', category: 'Email' }) });
  const bars = useMemo(() => {
    const b = (tl.data?.buckets || []).map((x) => ({ t: x.t.slice(0, 7), n: x.count }));
    if (!b.length) return [];
    const W = Math.min(7, b.length);
    let best = 0; let bestSum = -1;
    for (let k = 0; k + W <= b.length; k++) { const s = b.slice(k, k + W).reduce((a, x) => a + x.n, 0); if (s > bestSum) { bestSum = s; best = k; } }
    return b.slice(best, best + W);
  }, [tl.data]);
  const dk = densityScale(useDensity()[0]);
  if (!o.totals.emails) return null;
  const max = Math.max(0, ...bars.map((b) => b.n));
  const label = (t: string) => MONTHS[Number(t.slice(5, 7)) - 1];
  return (
    <Card title="E-mails" action={<DrillButton label="Show e-mails in Analyse" onClick={() => nav(analyseHref(cid, { filters: { category: ['Email'] } }))} />}>
      <StatNumber value={fmtNum(o.totals.emails)} size="l" labelPosition="right"
        label={bars.length ? <>e-mails{dk < 1 ? ' · ' : <br />}{monthSpan(bars[0].t, bars[bars.length - 1].t)}</> : 'e-mails parsed'} />
      {bars.length > 0 && (
        <MiniBars aria-label="E-mails per month" height={dk < 1 ? 46 : 96} barWidth={8}
          data={bars.map((b) => ({
            label: label(b.t)[0], title: `${label(b.t)} ${b.t.slice(0, 4)}`, value: b.n,
            state: b.n === 0 ? 'ghost' : b.n === max ? 'highlight' : 'normal', valueLabel: `${fmtNum(b.n)}`,
          }))}
          onBarClick={(bar, k) => {
            const t = bars[k].t; const y = Number(t.slice(0, 4)); const m = Number(t.slice(5, 7));
            const end = ymd(Date.UTC(y, m, 0));
            nav(analyseHref(cid, { filters: { category: ['Email'], date_from: `${t}-01`, date_to: end } }));
            void bar;
          }} />
      )}
    </Card>
  );
}

function DuplicatesCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  const t = o.totals;
  const dk = densityScale(useDensity()[0]);
  if (!t.items) return null;
  const unique = Math.max(0, t.items - t.duplicates);
  return (
    <Card title="Duplicates" action={<DrillButton label="Show duplicates in Analyse" onClick={() => nav(analyseHref(cid, { q: 'dup:yes' }))} />}>
      <div className="ov-ring">
        <RingProgress value={t.duplicates} max={t.items} size={dk < 1 ? 96 : 140} thickness={dk < 1 ? 9 : 12} tone="lavender" label={`${fmtNum(t.duplicates)} of ${fmtNum(t.items)} items are exact duplicates`}>
          <span className="ov-ring__pct ui-tnum">{pctOf(t.duplicates, t.items)}</span>
        </RingProgress>
        <span className="ov-ring__cap ui-tnum" title={`${fmtNum(t.duplicates)} of ${fmtNum(t.items)} items`}>exact duplicates of {fmtBig(t.items)} items</span>
      </div>
      <div className="ov-legend">
        <button type="button" onClick={() => nav(analyseHref(cid, { filters: { hide_duplicates: true } }))} title="Hide duplicates">
          <span className="ov-legend__l"><i style={{ background: 'var(--fill-2)' }} />Unique</span><span className="ov-legend__v ui-tnum" title={fmtNum(unique)}>{fmtBig(unique)}</span>
        </button>
        <button type="button" onClick={() => nav(analyseHref(cid, { q: 'dup:yes' }))} title="Show exact duplicates">
          <span className="ov-legend__l"><i style={{ background: 'var(--lavender)' }} />Exact</span><span className="ov-legend__v ui-tnum" title={fmtNum(t.duplicates)}>{fmtBig(t.duplicates)}</span>
        </button>
        <div title="Groups of near-duplicate documents">
          <span className="ov-legend__l"><i style={{ background: 'var(--contrast)' }} />Near groups</span><span className="ov-legend__v ui-tnum" title={fmtNum(t.near_dup_groups)}>{fmtBig(t.near_dup_groups)}</span>
        </div>
      </div>
    </Card>
  );
}

const LEVEL_ICON = { alert: CircleAlert, warn: TriangleAlert, info: Info } as const;
function InsightRow({ ins, cid, done, onToggle }: { ins: Insight; cid: string; done: boolean; onToggle: (d: boolean) => void }) {
  const nav = useNavigate();
  const I = LEVEL_ICON[ins.level] ?? Info;
  return (
    <ChecklistItem
      className={`ov-insight is-${ins.level}`}
      leading={<span className={`ov-insight__ic is-${ins.level}`}><I size={17} strokeWidth={2} aria-hidden="true" /></span>}
      title={ins.title}
      meta={ins.detail}
      done={done}
      toggleLabel={`Mark “${ins.title}” as ${done ? 'not reviewed' : 'reviewed'}`}
      onToggle={onToggle}
      onOpen={ins.action ? () => nav(actionHref(cid, ins.action!)) : undefined}
    />
  );
}

/** How many leading children of a clipped list are fully visible (re-measured on resize). */
function useFitCount(ref: React.RefObject<HTMLElement>, n: number) {
  const [fit, setFit] = useState(n);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const measure = () => {
      const limit = el.getBoundingClientRect().bottom + 1;
      let k = 0;
      for (const c of Array.from(el.children) as HTMLElement[]) { if (c.getBoundingClientRect().bottom > limit) break; k += 1; }
      setFit(Math.max(1, k));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref, n]);
  return Math.min(fit, n);
}

function InsightsCard({ insights, cid }: { insights: Insight[]; cid: string }) {
  const [reviewed, setReviewed] = useReviewed(cid);
  const [all, setAll] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  const fit = useFitCount(listRef, insights.length);
  const rset = new Set(reviewed);
  const done = insights.filter((x) => rset.has(insightKey(x))).length;
  const hidden = insights.length - fit;
  return (
    <Card variant="dark" stacked className="ov-insights" title="Insights" subtitle="Auto-generated leads — tick when reviewed"
      action={<span className="ov-count ui-tnum" aria-label={`${done} of ${insights.length} reviewed`}>{done}/{insights.length}</span>} gap={10}>
      {insights.length ? (
        <>
          <div className="ov-insights__list" role="list" ref={listRef}>
            {insights.map((ins, k) => {
              const key = insightKey(ins);
              return (
                <div role="listitem" key={key} title={ins.detail} className={k >= fit ? 'is-clipped' : undefined} aria-hidden={k >= fit || undefined}>
                  <InsightRow ins={ins} cid={cid} done={rset.has(key)} onToggle={(d) => setReviewed(key, d)} />
                </div>
              );
            })}
          </div>
          {hidden > 0 && (
            <button type="button" className="ov-insights__more" onClick={() => setAll(true)}>
              Show all {insights.length} insights <span className="ui-tnum">(+{hidden})</span>
            </button>
          )}
          <Dialog open={all} onClose={() => setAll(false)} size="lg" title={`Insights · ${done}/${insights.length} reviewed`}
            description="Auto-generated leads — tick when reviewed, click a title to open the matching items.">
            <div className="ov-insights-all" role="list">
              {insights.map((ins) => {
                const key = insightKey(ins);
                return <div role="listitem" key={key}><InsightRow ins={ins} cid={cid} done={rset.has(key)} onToggle={(d) => setReviewed(key, d)} /></div>;
              })}
            </div>
          </Dialog>
        </>
      ) : <div className="ov-muted">No notable findings yet.</div>}
    </Card>
  );
}

// ---------------------------------------------------------------- row B
function CustodiansCard({ o, cs, cid }: { o: OverviewData; cs?: CaseDetail; cid: string }) {
  const nav = useNavigate();
  const list = o.by_custodian;
  const compact = useDensity()[0] === 'compact';
  const [more, setMore] = useState(false);
  if (!list.length) return null;
  const max = Math.max(...list.map((c) => c.count));
  const CAP = 5;
  return (
    <Card title="Custodians" action={<span className="ov-muted ui-tnum">{list.filter((c) => c.value).length} total</span>} gap={12}>
      {!compact && <AvatarStack people={list.filter((c) => c.value).map((c) => ({ name: c.label ?? c.value }))} size="md" max={5} label="Custodians" />}
      <div className="ov-rows">
        {(more ? list : list.slice(0, CAP)).map((c) => {
          const name = c.label ?? (c.value || '(none)');
          const ev = (cs?.evidence || []).filter((e) => (e.custodian ?? '') === c.value).length;
          return (
            <button type="button" key={c.value} className="ov-person-row" onClick={() => nav(analyseHref(cid, { filters: { custodian: [c.value] } }))} title={`Show ${name}'s items`}>
              <Avatar name={name} size={30} />
              <span className="ov-person-row__text">
                <span className="ov-person-row__name">{name}</span>
                <span className="ov-person-row__meta">{ev ? `${ev} evidence source${ev === 1 ? '' : 's'}` : 'custodian'}</span>
              </span>
              <span className="ov-person-row__bar"><span style={{ width: `${(c.count / max) * 100}%` }} /></span>
              <span className="ov-person-row__n ui-tnum">{fmtNum(c.count)}</span>
            </button>
          );
        })}
      </div>
      {list.length > CAP && (
        <button type="button" className="ov-link ov-more" onClick={() => setMore((m) => !m)}>{more ? 'Show fewer' : `Show all ${list.length} custodians`}</button>
      )}
    </Card>
  );
}

/** Evidence sources — stands in for the custodian portrait when no custodian was recorded at processing time. */
function SourcesCard({ cs, cid }: { cs?: CaseDetail; cid: string }) {
  const nav = useNavigate();
  const [more, setMore] = useState(false);
  const ev = cs?.evidence ?? [];
  if (!ev.length) return null;
  const CAP = 5;
  const total = ev.reduce((a, e) => a + e.item_count, 0);
  return (
    <Card title="Evidence sources" action={<span className="ov-muted ui-tnum">{ev.length} total</span>} gap={12}>
      <div className="ov-rows">
        {(more ? ev : ev.slice(0, CAP)).map((e) => (
          <button type="button" key={e.id} className="ov-person-row" onClick={() => nav(analyseHref(cid, { filters: { evidence: [e.id] } }))}
            title={`${e.label}\n${e.source_root}\nShow this source's items in Analyse`}>
            <span className="ov-src-ic" aria-hidden="true"><HardDrive size={15} strokeWidth={1.8} /></span>
            <span className="ov-person-row__text">
              <span className="ov-person-row__name">{e.label}</span>
              <span className="ov-person-row__meta">{[e.custodian || 'no custodian', fmtBytes(e.total_bytes), e.status !== 'done' ? e.status : null].filter(Boolean).join(' · ')}</span>
            </span>
            <span className="ov-person-row__n ui-tnum" title={`${fmtNum(e.item_count)} items (${pctOf(e.item_count, total)})`}>{fmtNum(e.item_count)}</span>
          </button>
        ))}
      </div>
      {ev.length > CAP && (
        <button type="button" className="ov-link ov-more" onClick={() => setMore((m) => !m)}>{more ? 'Show fewer' : `Show all ${ev.length} sources`}</button>
      )}
      {!ev.some((e) => e.custodian) && (
        <p className="ov-note"><Info size={13} strokeWidth={1.8} aria-hidden="true" />No custodian was recorded for this evidence. Custodians are set when evidence is added in Case Processor.</p>
      )}
    </Card>
  );
}

interface DayAgg { day: string; total: number; blocks: number[]; cats: Record<string, number> }
function aggregateWeek(tl: TimelineResponse | undefined, mon: string, local: boolean): DayAgg[] {
  const days = Array.from({ length: 7 }, (_, k) => addDays(mon, k));
  const agg = new Map(days.map((d) => [d, { day: d, total: 0, blocks: [0, 0, 0, 0], cats: {} as Record<string, number> }]));
  for (const b of tl?.buckets || []) {
    if (!b.count) continue;
    const d = new Date(b.t);
    const key = local ? `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` : ymd(d.getTime());
    const h = local ? d.getHours() : d.getUTCHours();
    const a = agg.get(key);
    if (!a) continue;
    a.total += b.count;
    a.blocks[Math.floor(h / 6)] += b.count;
    for (const [c, n] of Object.entries(b.by_category)) a.cats[c] = (a.cats[c] ?? 0) + n;
  }
  return days.map((d) => agg.get(d)!);
}

function WeekCard({ cid }: { cid: string }) {
  const nav = useNavigate();
  const tz = useTzMode();
  const [density] = useDensity();
  const days = useQuery({ queryKey: qk.sub(cid, 'timeline', 'ov-days'), queryFn: () => api.timeline(cid, { bucket: 'day' }) });
  const range = useMemo(() => {
    const b = (days.data?.buckets || []).filter((x) => x.count > 0);
    if (!b.length) return null;
    const peak = b.reduce((a, x) => (x.count > a.count ? x : a));
    return { first: mondayOf(b[0].t.slice(0, 10)), last: mondayOf(b[b.length - 1].t.slice(0, 10)), peakWeek: mondayOf(peak.t.slice(0, 10)), peakDay: peak.t.slice(0, 10) };
  }, [days.data]);
  const [picked, setPicked] = useState<string | null>(null);
  const mon = picked ?? range?.peakWeek ?? null;
  const hours = useQuery({
    queryKey: qk.sub(cid, 'timeline', 'ov-week', mon),
    queryFn: () => api.timeline(cid, { bucket: 'hour', date_from: addDays(mon!, -1), date_to: addDays(mon!, 7) }),
    enabled: !!mon,
  });
  if (!range || !mon) return null;
  const dk = densityScale(density);
  const agg = aggregateWeek(hours.data, mon, tz === 'local');
  const weekTotal = agg.reduce((a, d) => a + d.total, 0);
  const peakIdx = agg.reduce((best, d, k) => (d.total > agg[best].total ? k : best), 0);
  const events: CalendarEvent[] = agg.flatMap((d, k) => {
    if (!d.total) return [];
    const block = d.blocks.indexOf(Math.max(...d.blocks));
    const top = Object.entries(d.cats).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([c]) => c);
    const topText = top.join(', ');
    return [{
      id: d.day, day: k, start: block, span: 1, tone: k === peakIdx ? 'dark' : 'light',
      title: d.total >= 100_000 ? fmtBig(d.total).replace(/^(\d+),\d{3}$/, '$1k') : fmtNum(d.total), subtitle: top[0] ?? '',
      'aria-label': `${longDay(d.day)}: ${fmtNum(d.total)} events, busiest ${BLOCKS[block]} ${tz === 'utc' ? 'UTC' : 'local time'}${topText ? `, mostly ${topText}` : ''}`,
    } satisfies CalendarEvent];
  });
  const prev = addDays(mon, -7); const next = addDays(mon, 7);
  const openDay = (day: string) => nav(actionHref(cid, { view: 'timeline', params: { date_from: day, date_to: day, bucket: 'hour' } }));
  return (
    <Card className="ov-week" padding="sm" aria-label="Activity week">
      <WeekCalendar
        title={<span className="ov-week__title">{weekTitle(mon)}{mon === range.peakWeek && <Badge tone="lavender" variant="soft" size="sm" shape="pill">Peak week</Badge>}</span>}
        prevLabel={`‹ ${shortDay(prev)}`} nextLabel={`${shortDay(next)} ›`}
        onPrev={prev >= range.first ? () => setPicked(prev) : undefined}
        onNext={next <= range.last ? () => setPicked(next) : undefined}
        days={agg.map((d, k) => ({ key: d.day, weekday: WEEKDAYS[k], day: new Date(msOf(d.day)).getUTCDate(), isToday: d.day === range.peakDay && tz === 'utc' }))}
        events={events}
        startHour={0} endHour={3} hourHeight={dk < 1 ? 24 : 42}
        formatHour={(h) => BLOCKS[h] ?? ''}
        onEventClick={(ev) => openDay(String(ev.id))}
      />
      <div className="ov-week__foot">
        <span className="ui-tnum">{fmtNum(weekTotal)} events this week · pill = day total in its busiest 6-hour block ({tz === 'utc' ? 'UTC' : 'local time'})</span>
        {mon !== range.peakWeek && <button type="button" className="ov-link" onClick={() => setPicked(range.peakWeek)}>Back to peak week</button>}
        <button type="button" className="ov-link" onClick={() => nav(actionHref(cid, { view: 'timeline', params: { date_from: mon, date_to: addDays(mon, 6), bucket: 'day' } }))}>Open in Timeline ↗</button>
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------- row C / D (breakdowns)
function CategoriesCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  const cats = [...o.by_category].sort((a, b) => b.count - a.count);
  if (!cats.length) return null;
  const max = cats[0].count;
  const groupTotals = GROUPS.map(([g]) => ({ g, n: o.by_category.filter((c) => c.group === g).reduce((s, c) => s + c.count, 0) })).filter((x) => x.n);
  const half = Math.ceil(cats.length / 2);
  const col = (xs: typeof cats) => (
    <div className="ov-rows">
      {xs.map((c) => (
        <BarRow key={c.category} title={`${c.category} (${c.group}) — ${fmtNum(c.count)} items, ${fmtBytes(c.bytes)}`}
          label={<><CategoryIcon category={c.category} size={12} />{c.category}</>} value={c.count} max={max} color={categoryColor(c.category)}
          extra={fmtBytes(c.bytes)} onClick={() => nav(analyseHref(cid, { filters: { category: [c.category] } }))} />
      ))}
    </div>
  );
  return (
    <Card className="ov-cats" title="Categories" subtitle="Items per category — click to filter"
      action={<div className="ov-groups">{groupTotals.map(({ g, n }) => (
        <button type="button" key={g} className="ov-group" onClick={() => nav(analyseHref(cid, { filters: { group: [g] } }))} title={`Show ${g}`}>
          <i style={{ background: groupColor(g) }} />{g}<b className="ui-tnum">{fmtNum(n)}</b>
        </button>
      ))}</div>}>
      <div className="ov-cats__cols">{col(cats.slice(0, half))}{col(cats.slice(half))}</div>
    </Card>
  );
}

function EntityTypesCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  const q = useQuery({ queryKey: qk.sub(cid, 'entities', 'ov-types'), queryFn: () => api.entities(cid, { page_size: 1 }) });
  const types = [...(q.data?.types || [])].sort((a, b) => b.count - a.count);
  if (!o.totals.entities && !types.length) return null;
  const max = Math.max(1, ...types.map((t) => t.count));
  return (
    <Card title="Entities" subtitle={types.some((t) => FINANCIAL.has(t.value)) ? <><span className="ov-fin" style={{ display: 'inline-block', marginRight: 6 }} />financial identifiers</> : undefined} action={<DrillButton label="Open Entities" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/entities`)} />}>
      <StatNumber value={fmtNum(o.totals.entities)} size="l" label="distinct identifiers extracted" labelPosition="right" />
      <div className="ov-rows">
        {types.map((t) => (
          <BarRow key={t.value} label={<>{FINANCIAL.has(t.value) && <span className="ov-fin" title="Financial identifier" />}{ENTITY_LABEL[t.value] ?? t.label ?? t.value}</>}
            value={t.count} max={max} color={FINANCIAL.has(t.value) ? 'var(--orange)' : 'var(--contrast)'}
            onClick={() => nav(`/cases/${encodeURIComponent(cid)}/entities?type=${encodeURIComponent(t.value)}`)} />
        ))}
      </div>
    </Card>
  );
}

function SendersCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  if (!o.top_senders.length) return null;
  return (
    <Card title="Top e-mail senders" gap={10}>
      <div className="ov-rows">
        {o.top_senders.map((s) => (
          <button type="button" key={s.address} className="ov-person-row" title={s.address}
            onClick={() => nav(analyseHref(cid, { filters: { category: ['Email'], from: [s.address] } }))}>
            <Avatar name={s.name || s.address} size={28} />
            <span className="ov-person-row__text">
              <span className="ov-person-row__name">{s.name || s.address}</span>
              <span className="ov-person-row__meta">{s.address}</span>
            </span>
            <span className="ov-person-row__n ui-tnum">{fmtNum(s.count)}</span>
          </button>
        ))}
      </div>
    </Card>
  );
}

function TopEntitiesCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  const emenu = useEntityMenu();
  if (!o.top_entities.length) return null;
  const max = Math.max(...o.top_entities.map((e) => e.items));
  return (
    <Card title="Top entities" subtitle="By distinct items · right-click for more" gap={10}>
      <div className="ov-rows">
        {o.top_entities.map((e) => (
          <BarRow key={`${e.type}:${e.value}`} title={`${ENTITY_LABEL[e.type] ?? e.type}: ${e.display} — ${fmtNum(e.items)} items`}
            label={<><Badge tone={FINANCIAL.has(e.type) ? 'warn' : 'neutral'} variant="soft" size="sm">{ENTITY_LABEL[e.type] ?? e.type}</Badge><span className="ui-ellipsis">{e.display}</span></>}
            value={e.items} max={max} color="var(--lavender)"
            onContextMenu={(ev) => emenu(ev, e)}
            onClick={() => { if (e.id) nav(analyseHref(cid, { filters: { entity: [e.id] } })); else nav(`/cases/${encodeURIComponent(cid)}/entities?type=${e.type}&q=${encodeURIComponent(e.value)}`); }} />
        ))}
      </div>
    </Card>
  );
}

function RecoveryCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  if (!o.recovery) return null;
  return (
    <Card title="Signatures & deleted files" subtitle="Signature analysis · deleted-file status · metadata carving — click to filter" gap={10}>
      <RecoveryCounts data={o.recovery as RecoverySummary} onOpen={(filters) => nav(analyseHref(cid, { filters }))} />
    </Card>
  );
}

function FileTypesCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  if (!o.top_ext.length) return null;
  const max = Math.max(...o.top_ext.map((e) => e.count));
  return (
    <Card title="File types" subtitle="Top extensions" gap={10}>
      <div className="ov-rows">
        {o.top_ext.map((e) => (
          <BarRow key={e.value} label={<span className="mono">{e.value ? `.${e.value}` : '(none)'}</span>} value={e.count} max={max}
            onClick={() => nav(analyseHref(cid, { filters: { ext: [e.value] } }))} />
        ))}
      </div>
    </Card>
  );
}

function YearsCard({ o, cid }: { o: OverviewData; cid: string }) {
  const nav = useNavigate();
  const [density] = useDensity();
  if (!o.by_year.length) return null;
  const max = Math.max(...o.by_year.map((y) => y.count));
  const peak = o.by_year.find((y) => y.count === max)!;
  const dk = densityScale(density);
  return (
    <Card className="ov-years" title="Activity by year" subtitle="Document date, else modified — click a year to filter"
      action={<DrillButton label="Open Timeline" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/timeline`)} />}>
      <StatNumber value={String(peak.year)} size="m" label={<>busiest year · {fmtNum(peak.count)} items</>} labelPosition="right" />
      <MiniBars aria-label="Items per year" height={Math.round(110 * dk)} barWidth={10}
        data={o.by_year.map((y) => ({ label: String(y.year), value: y.count, state: y.count === max ? 'highlight' : 'normal', valueLabel: fmtNum(y.count) }))}
        onBarClick={(b) => nav(analyseHref(cid, { filters: { date_from: `${b.label}-01-01`, date_to: `${b.label}-12-31` } }))} />
    </Card>
  );
}

// ---------------------------------------------------------------- page
function Loading() {
  return (
    <SkeletonGroup label="Loading case overview…" className="ov">
      <Skeleton variant="rect" width="56%" height={60} style={{ borderRadius: 16 }} />
      <Skeleton variant="text" width="38%" style={{ marginTop: 14 }} />
      <Skeleton variant="pill" width="62%" height={44} style={{ marginTop: 28 }} />
      <div className="ov-grid" style={{ marginTop: 28 }}>
        {Array.from({ length: 4 }, (_, k) => <Skeleton key={k} variant="card" height={280} />)}
      </div>
    </SkeletonGroup>
  );
}

export default function Overview() {
  const cid = useCaseId();
  const shell = useShell();
  const wb = useWorkbench();
  const { data: o, isLoading, error } = useQuery({ queryKey: qk.sub(cid, 'overview'), queryFn: () => api.overview(cid) });
  const cs = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid), retry: false, meta: { silent: true } }).data;

  if (error) {
    return (
      <div className="ov">
        <Card><EmptyState icon={<TriangleAlert size={22} />} title="Could not load the overview" description={(error as Error).message} /></Card>
      </div>
    );
  }
  if (isLoading || !o) return <Loading />;
  if (!o.totals.items) {
    return (
      <div className="ov">
        <h1 className="ui-display-xl ov-title">{cs?.name ?? 'Case'}</h1>
        <Card className="ov-empty">
          <EmptyState icon={<HardDrive size={22} />} title="This case has no processed evidence yet"
            description="Evidence folders are added and processed in Case Processor. When processing finishes, press F5 here to refresh."
            actions={<Button variant="primary" leadingIcon={<Boxes />} onClick={() => shell.openProcessor(wb?.caseInfo?.path)}>Add evidence in Case Processor</Button>} />
        </Card>
      </div>
    );
  }
  // Which cards have data decides the grid (no empty slots): row A = portrait (or evidence sources), e-mails,
  // duplicates; row B = custodian list + activity week. A missing card hands its space to its neighbours.
  const hasPerson = o.by_custodian.some((c) => c.value);
  const nEv = cs?.evidence.length ?? 0;
  const rowA = [
    hasPerson ? <div key="p" className="ov-a1"><CustodianHero o={o} cs={cs} cid={cid} /></div>
      : nEv > 0 ? <div key="s" className="ov-a1"><SourcesCard cs={cs} cid={cid} /></div> : null,
    o.totals.emails ? <div key="e" className="ov-a2"><EmailsCard o={o} cid={cid} /></div> : null,
    <div key="d" className="ov-a3"><DuplicatesCard o={o} cid={cid} /></div>,
  ].filter(Boolean);
  const rowB = [
    hasPerson ? <div key="c" className="ov-b1"><CustodiansCard o={o} cs={cs} cid={cid} /></div> : null,
    <div key="w" className="ov-b2"><WeekCard cid={cid} /></div>,
  ].filter(Boolean);
  return (
    <div className="ov">
      <div className="ov-grid">
        <Hero o={o} cs={cs} cid={cid} />
        <div className="ov-side">
          <ThisCase o={o} cid={cid} />
          <div className="ov-ins"><InsightsCard insights={o.insights} cid={cid} /></div>
          <AppFinderOverviewCard cid={cid} />{/* features/appfinder: only when new candidates exist */}
        </div>
        <div className="ov-main">
          <div className="ov-row ov-row--a">{rowA}</div>
          <div className="ov-row ov-row--b">{rowB}</div>
        </div>
      </div>
      <div className="ov-section ui-micro">Breakdown</div>
      <div className="ov-grid ov-grid--breakdown">
        <div className="ov-c1"><CategoriesCard o={o} cid={cid} /></div>
        <div><EntityTypesCard o={o} cid={cid} /></div>
        <div><SendersCard o={o} cid={cid} /></div>
        <div><TopEntitiesCard o={o} cid={cid} /></div>
        <div><FileTypesCard o={o} cid={cid} /></div>
        {o.recovery ? <div><RecoveryCard o={o} cid={cid} /></div> : null}
        {o.totals.tagged ? <div><TagsOverviewCard cid={cid} /></div> : null}
        <div className="ov-c2"><YearsCard o={o} cid={cid} /></div>
      </div>
    </div>
  );
}
