// Route /cases/:caseId/remote-access?ev=&tab=&sel= — Remote access & file transfers (analyser/features/remote_access.py).
// Sessions (AnyDesk, TeamViewer, RDP, AirDroid …) per device as a swimlane timeline, files sent / received with where
// each file is in the case (named rule + confidence), files not found, and fraud indicators labelled as investigative
// leads. Detail panel: raw log lines with source file + line; open the log item; open the matched file / provenance.
import { useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle, ArrowDownLeft, ArrowUpRight, ArrowLeftRight, FileSearch, FileX2, MonitorSmartphone, RefreshCw, Route,
  ShieldAlert, Unplug, X,
} from 'lucide-react';
import { Badge, Button, Card, EmptyState, PillSelect, PillTabs, SearchField, Skeleton, cx } from '../../ui';
import { toast } from '../../components/ui';
import { qk, useCaseId } from '../../lib/hooks';
import { fmtBytes, fmtDate, fmtNum, tzLabel, useTzDisplay } from '../../lib/format';
import { analyseHref } from '../../lib/searchState';
import { openItemWindow } from '../../examine/itemMenu';
import { provenanceHref } from '../connections/api';
import { XlsxButton } from '../exports/XlsxButton';
import { raApi, type Confidence, type RaLead, type RaSession, type RaSource, type RaSummary, type RaTransfer } from './api';
import '../core/core.css';
import '../extra/extra.css';
import './remoteaccess.css';

type Tab = 'timeline' | 'transfers' | 'leads' | 'tools';
const FOUND_LABEL: Record<string, string> = {
  found: 'In the case', found_deleted: 'Deleted entry only', trace_only: 'Not found · traces only', not_found: 'Not found', unknown: 'Folder / no name',
};
const FOUND_TONE: Record<string, 'success' | 'warn' | 'alert' | 'neutral'> = {
  found: 'success', found_deleted: 'warn', trace_only: 'alert', not_found: 'alert', unknown: 'neutral',
};
const CONF_TONE: Record<Confidence, 'success' | 'warn' | 'neutral'> = { high: 'success', medium: 'warn', low: 'neutral' };
const iso = (t?: number | null) => (t == null ? null : new Date(t * 1000).toISOString());

export function RemoteAccessPage() {
  const cid = useCaseId();
  useTzDisplay();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const ev = Number(params.get('ev')) || undefined;
  const tab = (['timeline', 'transfers', 'leads', 'tools'].includes(params.get('tab') || '') ? params.get('tab') : 'timeline') as Tab;
  const set = (patch: Record<string, string | null>) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) { if (v == null || v === '') p.delete(k); else p.set(k, v); }
    setParams(p, { replace: true });
  };
  const [sel, setSel] = useState<{ kind: 'transfer' | 'session'; id: number } | null>(null);
  const sum = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'summary', ev ?? 0), queryFn: () => raApi.summary(cid, ev) });
  const all = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'summary', 0), queryFn: () => raApi.summary(cid), enabled: !!ev });
  const rebuild = useMutation({
    mutationFn: () => raApi.rebuild(cid, { fraud_window_min: Number(params.get('win')) || sum.data?.params?.fraud_window_min || 60 }),
    onSuccess: (r) => {
      toast('success', 'Remote-access analysis updated', `${r.result.sessions} session(s), ${r.result.transfers} transfer(s), ${r.result.leads} lead(s)`);
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'remote-access') });
    },
    onError: (e) => toast('error', 'Analysis failed', (e as Error).message),
  });
  const s = sum.data;
  const evs = (all.data ?? s)?.evidence ?? [];

  return (
    <div className="fx-page ra-page ui-app">
      <header className="fx-head">
        <div className="fx-head__title">
          <h1 className="ui-display-l">Remote access</h1>
          <div className="ui-muted fx-head__sub">Remote-control sessions and files moved through AnyDesk, TeamViewer, Remote Desktop, AirDroid and similar tools — each file tied to the case by a named rule</div>
        </div>
        <div className="fx-head__actions">
          <PillSelect label="Device / evidence" size="sm" value={String(ev ?? '')} onChange={(v) => { set({ ev: v || null }); setSel(null); }}
            options={[{ value: '', label: 'All devices' }, ...evs.map((e) => ({ value: String(e.evidence_id), label: e.label || `Evidence ${e.evidence_id}` }))]} />
          <PillSelect label="Fraud window" size="sm" value={String(Number(params.get('win')) || s?.params?.fraud_window_min || 60)} onChange={(v) => set({ win: v })}
            options={[15, 30, 60, 120, 240].map((m) => ({ value: String(m), label: `Leads: ${m} min` }))} />
          {s?.stale && <Badge tone="warn" variant="soft" dot title="Records were added after the last analysis">Not up to date</Badge>}
          {s?.live && <Badge tone="info" variant="soft" title="Computed now; not stored (read-only case or not analysed yet)">Live</Badge>}
          <Button size="sm" variant={s?.stale || s?.live ? 'primary' : 'ghost'} leadingIcon={<RefreshCw size={14} />} loading={rebuild.isPending}
            title="Re-run the correlation with the parameters shown (audited)" onClick={() => rebuild.mutate()}>Re-run analysis</Button>
          <XlsxButton cid={cid} kind="remote_access" params={{ evidence_id: ev }} variant="secondary"
            title="Sessions, file transfers, matches and leads with time basis and source records — Excel with a source & integrity sheet" />
        </div>
      </header>
      {sum.isLoading ? <SkeletonCards /> : s ? <SummaryCards s={s} onPick={(t, f) => { set({ tab: t, found: f ?? null }); }} /> : null}
      {s && s.zone_unknown > 0 && (
        <div className="ra-warn" role="note"><AlertTriangle size={15} aria-hidden="true" /> {fmtNum(s.zone_unknown)} time(s) are local times with no known zone — no UTC was derived for them and time-window rules were not applied. Set the evidence time zone (View › Time zones…) and re-run.</div>
      )}
      <div className="ra-tabs">
        <PillTabs aria-label="Remote access view" size="sm" variant="outline" value={tab} onChange={(v) => { set({ tab: v }); setSel(null); }}
          items={[
            { id: 'timeline', label: `Sessions${s ? ` · ${s.sessions.total}` : ''}`, icon: <MonitorSmartphone size={14} /> },
            { id: 'transfers', label: `File transfers${s ? ` · ${s.transfers.total}` : ''}`, icon: <ArrowLeftRight size={14} /> },
            { id: 'leads', label: `Fraud leads${s ? ` · ${s.fraud_leads}` : ''}`, icon: <ShieldAlert size={14} /> },
            { id: 'tools', label: 'Tools & settings', icon: <Unplug size={14} /> },
          ]} />
      </div>
      <div className={cx('ra-cols', sel && 'has-side')}>
        <div className="ra-main ui-scroll">
          {tab === 'timeline' && <Timeline cid={cid} ev={ev} sel={sel} onSelect={setSel} />}
          {tab === 'transfers' && <Transfers cid={cid} ev={ev} s={s} sel={sel} onSelect={setSel} params={params} set={set} />}
          {tab === 'leads' && <Leads cid={cid} ev={ev} note={s?.lead_note} onSession={(id) => setSel({ kind: 'session', id })} />}
          {tab === 'tools' && <Tools cid={cid} ev={ev} />}
        </div>
        {sel && (
          <Card className="ra-side ui-scroll" padding="none" as="aside" aria-label="Details">
            <div className="ra-side__close"><Button size="sm" variant="ghost" aria-label="Close details" leadingIcon={<X size={14} />} onClick={() => setSel(null)}>Close</Button></div>
            {sel.kind === 'transfer' ? <TransferDetail cid={cid} id={sel.id} onSession={(id) => setSel({ kind: 'session', id })} />
              : <SessionDetail cid={cid} id={sel.id} onTransfer={(id) => setSel({ kind: 'transfer', id })} />}
          </Card>
        )}
      </div>
    </div>
  );
}

function SkeletonCards() {
  return <div className="ra-cards">{[0, 1, 2, 3, 4, 5].map((i) => <Card key={i} padding="sm"><Skeleton lines={2} /></Card>)}</div>;
}

function SummaryCards({ s, onPick }: { s: RaSummary; onPick: (tab: Tab, found?: string) => void }) {
  const card = (key: string, label: string, value: number | string, sub: string, tab: Tab, tone?: string, found?: string) => (
    <button key={key} type="button" className={cx('ra-card', tone && `is-${tone}`)} onClick={() => onPick(tab, found)} data-card={key}>
      <span className="ui-micro ui-muted">{label}</span>
      <span className="ra-card__num ui-tnum">{value}</span>
      <span className="ui-small ui-muted ra-card__sub">{sub}</span>
    </button>
  );
  return (
    <div className="ra-cards" aria-label="Summary">
      {card('apps', 'Remote tools', s.apps_found, s.apps.join(', ') || 'none found', 'tools')}
      {card('sessions', 'Sessions', s.sessions.total, `${s.sessions.incoming} incoming · ${s.sessions.outgoing} outgoing`, 'timeline')}
      {card('transfers', 'File transfers', s.transfers.total, `${s.transfers.to_this_device} in · ${s.transfers.from_this_device} out${s.transfers.inferred ? ` · ${s.transfers.inferred} inferred` : ''}`, 'transfers')}
      {card('notfound', 'Files not found', s.files_not_found, s.files_deleted ? `${s.files_deleted} only as deleted entries` : 'possibly deleted, moved or not acquired', 'transfers', s.files_not_found ? 'alert' : undefined, 'not_found,trace_only')}
      {card('leads', 'Fraud leads', s.fraud_leads, 'investigative leads, not evidence', 'leads', s.fraud_leads ? 'warn' : undefined)}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ swimlane timeline
function Timeline({ cid, ev, sel, onSelect }: { cid: string; ev?: number; sel: { kind: string; id: number } | null; onSelect: (s: { kind: 'transfer' | 'session'; id: number }) => void }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'sessions', ev ?? 0), queryFn: () => raApi.sessions(cid, { evidence_id: ev }) });
  const tq = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'transfers', ev ?? 0, 'all'), queryFn: () => raApi.transfers(cid, { evidence_id: ev }) });
  const sessions = q.data?.sessions ?? [];
  const transfers = tq.data?.transfers ?? [];
  const model = useMemo(() => {
    const dated = sessions.filter((x) => x.start_utc != null);
    const times = [...dated.flatMap((x) => [x.start_utc!, x.end_utc ?? x.start_utc!]), ...transfers.filter((t) => t.ts_utc != null).map((t) => t.ts_utc!)];
    if (!times.length) return null;
    let lo = Math.min(...times); let hi = Math.max(...times);
    const pad = Math.max(60, (hi - lo) * 0.04); lo -= pad; hi += pad;
    const lanes = new Map<string, { label: string; sessions: RaSession[]; transfers: RaTransfer[] }>();
    const key = (app: string, e: number, label?: string | null) => (ev ? app : `${app} · ${label || `Evidence ${e}`}`);
    dated.forEach((x) => { const k = key(x.app, x.evidence_id, x.evidence); if (!lanes.has(k)) lanes.set(k, { label: k, sessions: [], transfers: [] }); lanes.get(k)!.sessions.push(x); });
    transfers.filter((t) => t.ts_utc != null).forEach((t) => { const k = key(t.app, t.evidence_id, t.evidence); if (!lanes.has(k)) lanes.set(k, { label: k, sessions: [], transfers: [] }); lanes.get(k)!.transfers.push(t); });
    const ticks = Array.from({ length: 5 }, (_, i) => lo + ((hi - lo) * i) / 4);
    return { lo, hi, lanes: [...lanes.values()].sort((a, b) => a.label.localeCompare(b.label)), ticks };
  }, [sessions, transfers, ev]);
  if (q.isLoading) return <Card padding="md"><Skeleton lines={5} /></Card>;
  if (!sessions.length) return <EmptyState icon={<MonitorSmartphone size={22} />} title="No remote-access sessions found"
    description="Logs, configuration and databases of AnyDesk, TeamViewer, UltraViewer, RustDesk, AirDroid, Remote Desktop (event logs), ScreenConnect and others are read during processing." />;
  const undated = sessions.filter((x) => x.start_utc == null);
  const pct = (t: number) => (model ? ((t - model.lo) / (model.hi - model.lo)) * 100 : 0);
  return (
    <div className="ra-stack">
      {model && (
        <Card padding="md" title="Sessions over time" subtitle={`One lane per tool (and device). Bars = sessions (dashed = inferred), ◆ = file transfers. Click for details. Axis times: ${tzLabel()}.`}>
          <div className="ra-swim" role="list" aria-label="Session swimlanes">
            {model.lanes.map((ln) => (
              <div key={ln.label} className="ra-lane" role="listitem">
                <div className="ra-lane__label ui-small" title={ln.label}>{ln.label}</div>
                <div className="ra-lane__track">
                  {ln.sessions.map((x) => {
                    const l = pct(x.start_utc!);
                    const w = Math.max(0.6, pct(x.end_utc ?? x.start_utc!) - l);
                    return [
                      <span key={`l${x.id}`} className="ra-bar__lbl ui-small" aria-hidden="true" style={l + w > 82 ? { right: `${100 - l + 0.4}%` } : { left: `calc(${l + w}% + 5px)` }}>
                        {x.remote_id || x.remote_name || x.remote_ip || x.direction}</span>,
                      <button key={`s${x.id}`} type="button" className={cx('ra-bar', `is-${x.direction}`, x.inferred && 'is-inferred', sel?.kind === 'session' && sel.id === x.id && 'is-selected')}
                        style={{ left: `${l}%`, width: `${w}%` }} onClick={() => onSelect({ kind: 'session', id: x.id })}
                        title={`${x.direction} ${x.app} session ${x.remote_id || x.remote_ip || ''} — ${fmtDate(x.start_iso)}`}
                        aria-label={`${x.direction} session ${x.remote_id || x.remote_name || x.remote_ip || ''} ${fmtDate(x.start_iso)}`}>
                      </button>,
                    ];
                  })}
                  {ln.transfers.map((t) => (
                    <button key={`t${t.id}`} type="button" className={cx('ra-tick', t.found !== 'found' && 'is-missing', t.inferred && 'is-inferred')}
                      style={{ left: `${pct(t.ts_utc!)}%` }} onClick={() => onSelect({ kind: 'transfer', id: t.id })}
                      title={`${t.direction === 'to_this_device' ? 'Received' : t.direction === 'from_this_device' ? 'Sent' : 'Transferred'} ${t.file_name || t.folder || ''} — ${fmtDate(t.ts_iso)}`}
                      aria-label={`Transfer ${t.file_name || t.folder || t.id}`} />
                  ))}
                </div>
              </div>
            ))}
            <div className="ra-axis" aria-hidden="true">
              {model.ticks.map((t, i) => <span key={i} className="ui-small ui-muted" style={{ left: `${pct(t)}%` }}>{fmtDate(iso(t), { seconds: false, zone: false })}</span>)}
            </div>
          </div>
          <div className="ra-legend ui-small ui-muted">
            <span><i className="ra-sw is-incoming" />Incoming</span><span><i className="ra-sw is-outgoing" />Outgoing</span>
            <span><i className="ra-sw is-unknown" />Direction unknown</span><span><i className="ra-sw is-inferred" />Inferred (e.g. RDP from event logs)</span>
            <span><i className="ra-dia" />Transfer</span><span><i className="ra-dia is-missing" />File not in the case</span>
          </div>
        </Card>
      )}
      <Card padding="none">
        <div className="ra-tablehead">Sessions</div>
        <div className="xa-tablewrap">
          <table className="xa-table ra-table">
            <thead><tr><th>Start</th><th>Tool</th><th>Dir.</th><th>Remote ID / name</th><th>Remote IP</th><th>Duration</th><th>Files</th><th>Evidence</th></tr></thead>
            <tbody>
              {[...sessions.filter((x) => x.start_utc != null), ...undated].map((x) => (
                <tr key={x.id} className={cx('ra-row', sel?.kind === 'session' && sel.id === x.id && 'is-selected')} onClick={() => onSelect({ kind: 'session', id: x.id })} tabIndex={0}
                  onKeyDown={(e) => { if (e.key === 'Enter') onSelect({ kind: 'session', id: x.id }); }}>
                  <td className="ra-nowrap"><Time iso={x.start_iso} raw={x.start_raw} basis={x.utc_basis} /></td>
                  <td>{x.app}{x.inferred && <Badge tone="lavender" variant="soft" size="sm" title={x.inference_rule || ''}> inferred</Badge>}</td>
                  <td><Dir d={x.direction} /></td>
                  <td className="ui-mono">{x.remote_id || '—'}{x.remote_name ? <div className="ui-small ui-muted">{x.remote_name}</div> : null}</td>
                  <td className="ui-mono">{x.remote_ip || '—'}</td>
                  <td className="is-num">{x.duration_s != null ? fmtDur(x.duration_s) : '—'}</td>
                  <td className="is-num">{x.transfers || 0}</td>
                  <td className="ui-small">{x.evidence}{x.sources.length > 1 ? <div className="ui-small ui-muted">{x.sources.length} log records grouped</div> : null}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

const fmtDur = (s: number) => (s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min` : s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`);

function Time({ iso: i, raw, basis }: { iso?: string | null; raw?: string | null; basis?: string | null }) {
  if (!i) return <span title={basis || ''}>{raw || '—'} <Badge tone="warn" variant="soft" size="sm">zone unknown</Badge></span>;
  return <span title={`${basis || ''}${raw ? `\nAs recorded: ${raw}` : ''}`}>{fmtDate(i)}{basis && !/^UTC(?: as recorded| :)/.test(basis) && <span className="ra-basis ui-small ui-muted">{basis.startsWith('derived') ? 'derived' : basis.includes('ASSUMED') ? 'UTC assumed' : ''}</span>}</span>;
}

function Dir({ d }: { d: string }) {
  if (d === 'incoming' || d === 'to_this_device') return <span className="ra-dir is-in" title={d === 'incoming' ? 'Incoming: someone connected TO this device' : 'Received by this device'}><ArrowDownLeft size={15} aria-hidden="true" />{d === 'incoming' ? 'in' : 'received'}</span>;
  if (d === 'outgoing' || d === 'from_this_device') return <span className="ra-dir is-out" title={d === 'outgoing' ? 'Outgoing: this device connected to another' : 'Sent from this device'}><ArrowUpRight size={15} aria-hidden="true" />{d === 'outgoing' ? 'out' : 'sent'}</span>;
  return <span className="ra-dir ui-muted" title="Direction not recorded">?</span>;
}

// ------------------------------------------------------------------------------------------------ transfers table
function Transfers({ cid, ev, s, sel, onSelect, params, set }: {
  cid: string; ev?: number; s?: RaSummary; sel: { kind: string; id: number } | null; onSelect: (s: { kind: 'transfer'; id: number }) => void;
  params: URLSearchParams; set: (p: Record<string, string | null>) => void;
}) {
  const nav = useNavigate();
  const f = { evidence_id: ev, app: params.get('app') || undefined, direction: params.get('dir') || undefined, found: params.get('found') || undefined,
    confidence: params.get('conf') || undefined, inferred: params.get('inf') || undefined, q: params.get('q') || undefined };
  const q = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'transfers', f), queryFn: () => raApi.transfers(cid, f) });
  const rows = q.data?.transfers ?? [];
  return (
    <div className="ra-stack">
      <div className="ra-filters" aria-label="Filters">
        <SearchField size="sm" placeholder="File, path, app…" value={params.get('q') || ''} onChange={(v: string) => set({ q: v || null })} aria-label="Search transfers" />
        <PillSelect label="Tool" size="sm" value={params.get('app') || ''} onChange={(v) => set({ app: v || null })}
          options={[{ value: '', label: 'All tools' }, ...(s?.apps ?? []).map((a) => ({ value: a, label: a }))]} />
        <PillSelect label="Direction" size="sm" value={params.get('dir') || ''} onChange={(v) => set({ dir: v || null })}
          options={[{ value: '', label: 'Both directions' }, { value: 'to_this_device', label: '↙ Received' }, { value: 'from_this_device', label: '↗ Sent' }, { value: 'unknown', label: 'Unknown' }]} />
        <PillSelect label="In the case" size="sm" value={params.get('found') || ''} onChange={(v) => set({ found: v || null })}
          options={[{ value: '', label: 'Any status' }, { value: 'found', label: 'In the case' }, { value: 'not_found,trace_only', label: 'Not found' }, { value: 'found_deleted', label: 'Deleted entry only' }]} />
        <PillSelect label="Confidence" size="sm" value={params.get('conf') || ''} onChange={(v) => set({ conf: v || null })}
          options={[{ value: '', label: 'Any confidence' }, { value: 'high', label: 'High' }, { value: 'medium', label: 'Medium' }, { value: 'low', label: 'Low' }, { value: 'none', label: 'No match' }]} />
        <PillSelect label="Inferred" size="sm" value={params.get('inf') || ''} onChange={(v) => set({ inf: v || null })}
          options={[{ value: '', label: 'Logged + inferred' }, { value: '0', label: 'Logged only' }, { value: '1', label: 'Inferred only (RDP)' }]} />
      </div>
      <Card padding="none">
        {q.isLoading ? <div className="ra-pad"><Skeleton lines={5} /></div> : !rows.length ? (
          <EmptyState icon={<ArrowLeftRight size={22} />} title="No file transfers" description="No transfer matches the filters." />
        ) : (
          <div className="xa-tablewrap">
            <table className="xa-table ra-table ra-ttable" aria-label="File transfers">
              <thead><tr><th>Dir.</th><th>File</th><th>In the case</th><th>Time</th><th>Path</th><th className="is-num">Size</th><th>Tool</th><th>Status</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.id} className={cx('ra-row', sel?.kind === 'transfer' && sel.id === t.id && 'is-selected')} onClick={() => onSelect({ kind: 'transfer', id: t.id })} tabIndex={0}
                    onKeyDown={(e) => { if (e.key === 'Enter') onSelect({ kind: 'transfer', id: t.id }); }} data-found={t.found}>
                    <td><Dir d={t.direction} /></td>
                    <td className="ra-file"><b className="fx-break">{t.file_name || (t.folder ? `folder: ${t.folder}` : '—')}</b>
                      {t.inferred && <div><Badge tone="lavender" variant="soft" size="sm" title={t.inference_rule || ''}>Inferred · RDP</Badge></div>}</td>
                    <td>
                      <Badge tone={FOUND_TONE[t.found]} variant="soft" size="sm" title={t.found_note || ''}>{FOUND_LABEL[t.found] || t.found}</Badge>
                      {t.matched && <div className="ra-match ui-small"><Badge tone={CONF_TONE[t.matched.confidence]} variant="outline" size="sm">{t.matched.confidence}</Badge> <span className="ui-muted" title={s?.rules[t.matched.rule]?.label || ''}>{t.matched.rule}</span></div>}
                    </td>
                    <td className="ra-nowrap"><Time iso={t.ts_iso} raw={t.ts_raw} basis={t.utc_basis} /></td>
                    <td className="ui-mono ui-small fx-break ra-path">{t.dst_path && <div title="Destination">→ {t.dst_path}</div>}{t.src_path && <div title="Source">← {t.src_path}</div>}</td>
                    <td className="is-num">{t.size != null ? fmtBytes(t.size) : '—'}</td>
                    <td className="ui-small">{t.app}</td>
                    <td className="ui-small">{t.status || '—'}</td>
                    <td className="ra-actions" onClick={(e) => e.stopPropagation()}>
                      {t.matched && <>
                        <Button size="sm" variant="ghost" leadingIcon={<ArrowUpRight size={14} />} onClick={() => openItemWindow(cid, t.matched!.item_id, t.file_name || undefined)}>Open item</Button>
                        <Button size="sm" variant="ghost" leadingIcon={<Route size={14} />} onClick={() => nav(provenanceHref(cid, { item: t.matched!.item_id }))}>Provenance</Button>
                      </>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      {s && s.transfers.inferred > 0 && <div className="ra-note ui-small">{s.inferred_note}</div>}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ detail panels
function Sources({ cid, sources, term }: { cid: string; sources: RaSource[]; term?: string | null }) {
  const nav = useNavigate();
  const [open, setOpen] = useState<number | null>(null);
  return (
    <div className="ra-sources">
      <div className="ui-micro ui-muted">Source records ({sources.length})</div>
      {sources.map((x) => (
        <div key={`${x.artifact_id}-${x.locator}`} className="ra-src">
          <div className="ra-src__head ui-small">
            <span className="ui-mono fx-break">{(x.log_path || '').split(/[\\/]/).pop()}{x.line ? `:${x.line}` : ''}</span>
            <span className="ui-muted">{x.source || ''}{x.time_basis ? ` · ${x.time_basis}` : ''}</span>
          </div>
          {x.raw_line && <pre className="ra-raw" title="Raw log line as recorded">{x.raw_line}</pre>}
          <div className="ra-src__actions">
            {x.line != null && <Button size="sm" variant="ghost" leadingIcon={<FileSearch size={14} />} onClick={() => setOpen(open === x.artifact_id ? null : x.artifact_id)}>{open === x.artifact_id ? 'Hide context' : 'Lines around'}</Button>}
            <Button size="sm" variant="ghost" leadingIcon={<ArrowUpRight size={14} />} title="Open the log file at this line (the line's text is highlighted)"
              onClick={() => nav(analyseHref(cid, { item: x.item_id, q: term ? `"${term.replace(/"/g, '')}"` : '' }))}>Open log item</Button>
          </div>
          {open === x.artifact_id && <RawLines cid={cid} itemId={x.item_id} line={x.line} />}
        </div>
      ))}
    </div>
  );
}

function RawLines({ cid, itemId, line }: { cid: string; itemId: number; line?: number | null }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'raw', itemId, line), queryFn: () => raApi.raw(cid, itemId, line, 5) });
  if (q.isLoading) return <Skeleton lines={3} />;
  if (!q.data?.available) return <div className="ui-small ui-muted">{q.data?.note || 'Text not available.'}</div>;
  return (
    <ol className="ra-lines" aria-label={`Lines of ${q.data.name}`}>
      {q.data.lines.map((l) => <li key={l.n} className={cx(l.hit && 'is-hit')}><span className="ra-lines__n">{l.n}</span><code>{l.text}</code></li>)}
    </ol>
  );
}

function TransferDetail({ cid, id, onSession }: { cid: string; id: number; onSession: (id: number) => void }) {
  const nav = useNavigate();
  const q = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'transfer', id), queryFn: () => raApi.transfer(cid, id) });
  if (q.isLoading || !q.data) return <div className="ra-pad"><Skeleton lines={6} /></div>;
  const { transfer: t, matches, session } = q.data;
  return (
    <div className="fx-nodecard ra-detail">
      <div className="fx-nodecard__txt">
        <div className="ra-detail__title"><Dir d={t.direction} /> <b className="fx-break">{t.file_name || t.folder || 'Transfer'}</b></div>
        <span className="ui-small ui-muted">{t.app} · {t.evidence}</span>
        {t.inferred && <div className="ra-note ui-small"><b>Inferred, not logged by the tool.</b> {t.inference_rule}</div>}
      </div>
      <dl className="fx-kv">
        <div className="fx-kv__row"><dt>Time</dt><dd>{t.ts_iso ? fmtDate(t.ts_iso) : `${t.ts_raw || '—'} (zone unknown)`}<div className="ui-small ui-muted">{t.utc_basis}</div>{t.ts_raw && <div className="ui-small ui-muted">As recorded: {t.ts_raw}</div>}</dd></div>
        {t.dst_path && <div className="fx-kv__row"><dt>Destination</dt><dd className="ui-mono fx-break">{t.dst_path}</dd></div>}
        {t.src_path && <div className="fx-kv__row"><dt>Source</dt><dd className="ui-mono fx-break">{t.src_path}</dd></div>}
        {t.folder && <div className="fx-kv__row"><dt>Folder</dt><dd className="ui-mono fx-break">{t.folder}{t.files_count ? ` (${t.files_count} files)` : ''}</dd></div>}
        <div className="fx-kv__row"><dt>Size</dt><dd>{t.size != null ? `${fmtNum(t.size)} bytes` : 'not recorded'}</dd></div>
        <div className="fx-kv__row"><dt>Status (log)</dt><dd>{t.status || '—'}{t.method ? ` · ${t.method}` : ''}</dd></div>
        <div className="fx-kv__row"><dt>In the case</dt><dd><Badge tone={FOUND_TONE[t.found]} variant="soft" size="sm">{FOUND_LABEL[t.found]}</Badge><div className="ui-small ui-muted">{t.found_note}</div></dd></div>
        {session && <div className="fx-kv__row"><dt>Session</dt><dd><button type="button" className="ra-link" onClick={() => onSession(session.id)}>{session.app} {session.direction} {session.remote_id || session.remote_ip || ''} · {fmtDate(session.start_iso)}</button>
          <div className="ui-small ui-muted">linked by {t.session_rule === 'session_key' ? 'session key in the log' : 'time window'}</div></dd></div>}
      </dl>
      <div className="ra-matches">
        <div className="ui-micro ui-muted">Correlation with the case ({matches.length})</div>
        {!matches.length && <div className="ui-small ra-missing"><FileX2 size={14} aria-hidden="true" /> {t.found_note}</div>}
        {matches.map((m, i) => (
          <div key={i} className="ra-m">
            <div className="ra-m__top"><Badge tone={CONF_TONE[m.confidence]} variant="soft" size="sm">{m.confidence}</Badge><b className="ui-small">{m.rule}</b>{m.deleted && <Badge tone="alert" variant="soft" size="sm">deleted{m.overwrite ? ` · ${m.overwrite}` : ''}</Badge>}</div>
            <div className="ui-small ui-muted">{m.rule_label}</div>
            <div className="ui-small fx-break">{m.item ? m.item.vpath : m.record ? `${m.record.type}: ${m.record.title || ''}` : ''}{m.detail ? <div className="ui-muted">{m.detail}</div> : null}</div>
            <div className="ra-m__actions">
              {m.item_id != null && <Button size="sm" variant="secondary" leadingIcon={<ArrowUpRight size={14} />} onClick={() => openItemWindow(cid, m.item_id!, m.item?.name)}>Open item</Button>}
              {m.item_id != null && <Button size="sm" variant="ghost" leadingIcon={<Route size={14} />} onClick={() => nav(provenanceHref(cid, { item: m.item_id! }))}>Open in provenance</Button>}
              {m.record && <Button size="sm" variant="ghost" leadingIcon={<ArrowUpRight size={14} />} onClick={() => openItemWindow(cid, m.record!.item_id, m.record!.type)}>Open record source</Button>}
            </div>
          </div>
        ))}
      </div>
      {t.notes?.length > 0 && <ul className="ra-notes ui-small ui-muted">{t.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>}
      <Sources cid={cid} sources={t.sources} term={t.file_name} />
    </div>
  );
}

function SessionDetail({ cid, id, onTransfer }: { cid: string; id: number; onTransfer: (id: number) => void }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'session', id), queryFn: () => raApi.session(cid, id) });
  if (q.isLoading || !q.data) return <div className="ra-pad"><Skeleton lines={6} /></div>;
  const { session: x, transfers, leads } = q.data;
  return (
    <div className="fx-nodecard ra-detail">
      <div className="fx-nodecard__txt">
        <div className="ra-detail__title"><Dir d={x.direction} /> <b>{x.app} session</b></div>
        <span className="ui-small ui-muted">{x.evidence}</span>
        {x.inferred && <div className="ra-note ui-small"><b>Inferred.</b> {x.inference_rule}</div>}
      </div>
      <dl className="fx-kv">
        <div className="fx-kv__row"><dt>Start</dt><dd>{x.start_iso ? fmtDate(x.start_iso) : `${x.start_raw || '—'} (zone unknown)`}<div className="ui-small ui-muted">{x.utc_basis}</div>{x.start_raw && <div className="ui-small ui-muted">As recorded: {x.start_raw}</div>}</dd></div>
        {x.end_iso && <div className="fx-kv__row"><dt>End</dt><dd>{fmtDate(x.end_iso)}{x.duration_s != null ? ` (${fmtDur(x.duration_s)})` : ''}</dd></div>}
        <div className="fx-kv__row"><dt>Remote ID</dt><dd className="ui-mono">{x.remote_id || '—'}</dd></div>
        {x.remote_name && <div className="fx-kv__row"><dt>Remote name</dt><dd>{x.remote_name}</dd></div>}
        <div className="fx-kv__row"><dt>Remote IP</dt><dd className="ui-mono">{x.remote_ip || '—'}{x.remote_port ? `:${x.remote_port}` : ''}</dd></div>
        {x.local_id && <div className="fx-kv__row"><dt>Local ID</dt><dd className="ui-mono">{x.local_id}</dd></div>}
        {x.user && <div className="fx-kv__row"><dt>User</dt><dd>{x.user}</dd></div>}
        {x.auth && <div className="fx-kv__row"><dt>Authentication</dt><dd>{x.auth}</dd></div>}
        {x.session_type && <div className="fx-kv__row"><dt>Type</dt><dd>{x.session_type}</dd></div>}
        {x.merge_rule && <div className="fx-kv__row"><dt>Grouped</dt><dd className="ui-small">{x.sources.length} records — {x.merge_rule}</dd></div>}
      </dl>
      {transfers.length > 0 && (
        <div className="ra-matches">
          <div className="ui-micro ui-muted">Files in this session ({transfers.length})</div>
          {transfers.map((t) => (
            <button key={t.id} type="button" className="ra-link ra-tlink" onClick={() => onTransfer(t.id)}>
              <Dir d={t.direction} /> <span className="fx-break">{t.file_name || t.folder}</span>
              <Badge tone={FOUND_TONE[t.found]} variant="soft" size="sm">{FOUND_LABEL[t.found]}</Badge>
            </button>
          ))}
        </div>
      )}
      {leads.length > 0 && (
        <div className="ra-matches">
          <div className="ui-micro ui-muted">Investigative leads ({leads.length})</div>
          {leads.map((l, i) => <div key={i} className="ui-small ra-leadline"><ShieldAlert size={13} aria-hidden="true" /> {l.title}</div>)}
        </div>
      )}
      <Sources cid={cid} sources={x.sources} term={x.remote_id} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ leads + tools
function Leads({ cid, ev, note, onSession }: { cid: string; ev?: number; note?: string; onSession: (id: number) => void }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'leads', ev ?? 0), queryFn: () => raApi.leads(cid, ev) });
  const rows: RaLead[] = q.data?.leads ?? [];
  return (
    <div className="ra-stack">
      <div className="ra-warn" role="note"><ShieldAlert size={15} aria-hidden="true" /> <span><b>Investigative leads, not evidence.</b> {note || q.data?.note}</span></div>
      <Card padding="none">
        {q.isLoading ? <div className="ra-pad"><Skeleton lines={4} /></div> : !rows.length ? (
          <EmptyState icon={<ShieldAlert size={22} />} title="No fraud indicators" description="Incoming sessions followed by debits / OTP / bank SMS / app installs, remote apps installed just before use, accessibility or screen-capture permissions, unattended access, and remote IDs seen on several devices or cases." />
        ) : (
          <div className="xa-tablewrap">
            <table className="xa-table ra-table" aria-label="Fraud leads">
              <thead><tr><th>Indicator</th><th>Lead</th><th>When</th><th>Evidence</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {rows.map((l, i) => (
                  <tr key={i} data-kind={l.kind}>
                    <td><Badge tone="warn" variant="soft" size="sm">{l.label}</Badge></td>
                    <td className="fx-break">{l.title}</td>
                    <td className="ra-nowrap">{l.ts_iso ? fmtDate(l.ts_iso) : '—'}</td>
                    <td className="ui-small">{l.evidence}</td>
                    <td className="ra-actions">
                      {l.session_id != null && <Button size="sm" variant="ghost" onClick={() => onSession(l.session_id!)}>Session</Button>}
                      {l.item_id != null && <Button size="sm" variant="ghost" leadingIcon={<ArrowUpRight size={14} />} onClick={() => openItemWindow(cid, l.item_id!, l.label)}>Open record</Button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

function Tools({ cid, ev }: { cid: string; ev?: number }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'remote-access', 'tools', ev ?? 0), queryFn: () => raApi.tools(cid, ev) });
  const rows = q.data?.tools ?? [];
  if (q.isLoading) return <Card padding="md"><Skeleton lines={4} /></Card>;
  if (!rows.length) return <EmptyState icon={<Unplug size={22} />} title="No remote-tool installation or configuration records" description="Installed programs / packages, configuration files (ID, alias, unattended access) and permissions of remote tools appear here." />;
  return (
    <Card padding="none">
      <div className="xa-tablewrap">
        <table className="xa-table ra-table" aria-label="Remote tools">
          <thead><tr><th>Tool</th><th>Record</th><th>Local ID / package</th><th>Settings of note</th><th>Evidence</th><th aria-label="Actions" /></tr></thead>
          <tbody>
            {rows.map((t) => (
              <tr key={t.artifact_id}>
                <td><b>{t.app}</b>{t.version ? <div className="ui-small ui-muted">v{t.version}</div> : null}</td>
                <td className="ui-small fx-break">{t.title}</td>
                <td className="ui-mono ui-small">{t.local_id || t.package || '—'}</td>
                <td>{Object.entries(t.flags).map(([k, v]) => <div key={k}><Badge tone="warn" variant="soft" size="sm">{k.replace(/_/g, ' ')}</Badge> <span className="ui-small ui-muted">{String(v)}</span></div>)}</td>
                <td className="ui-small">{t.evidence}</td>
                <td className="ra-actions"><Button size="sm" variant="ghost" leadingIcon={<ArrowUpRight size={14} />} onClick={() => openItemWindow(cid, t.item_id, t.app)}>Open source</Button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
