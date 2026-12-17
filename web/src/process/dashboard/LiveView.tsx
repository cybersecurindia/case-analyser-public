import { useEffect, useRef } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
  Ban, Boxes, CircleCheck, CircleX, Clock, Database, ExternalLink, FileDown, Gauge, HardDrive, Hourglass, Layers, ListOrdered, LoaderCircle,
  Mail, Play, Plus, ScanText, ScrollText, Timer, Trash2, TriangleAlert, X,
} from 'lucide-react';
import { CategoryIcon } from '../../components/CategoryIcon';
import { BarList } from '../../components/charts';
import { Progress, useToast } from '../../components/ui';
import { categoryColor } from '../../lib/palette';
import { displayPath, fmtBytes, fmtNum } from '../../lib/format';
import { isActive, papi, type ProcStatus } from '../api';
import { Kpi, PhaseTrack, SectionCard, StatusCounts, STATUS_TONE, clock, fmtRate, fmtSecs } from '../bits';
import { setQueue, type QueueState } from '../queue';
import type { RunRow, RunSummary } from './run';

interface Props {
  cid: string; status: ProcStatus; rows: RunRow[]; isRun: boolean; sum: RunSummary; queue: QueueState | null; done: boolean;
  onIssues: (f: { status?: string; evidence_id?: number }) => void; onLog: (jobId: number | null) => void;
  onExport: () => void; onExamine: () => void; onAdd: () => void; exporting: boolean;
}

const PHASE_WORD: Record<string, string> = { scan: 'Scanning folders', process: 'Processing items', finalise: 'Finalising', done: 'Done' };

function Overall({ status, sum, queue, rows }: { status: ProcStatus; sum: RunSummary; queue: QueueState | null; rows: RunRow[] }) {
  const t = status.totals;
  const aj = sum.activeRow?.job;
  const idx = sum.activeRow ? rows.indexOf(sum.activeRow) + 1 : 0;
  const problems = Object.entries(t.by_status).reduce((a, [k, v]) => a + (k === 'ok' ? 0 : v), 0);
  const processed = t.files - t.pending;
  const paused = !!queue?.paused && !aj;
  const headline = aj
    ? <>Processing <b>{idx}</b> of <b>{sum.total}</b> — <span className="accent">{sum.activeRow!.label}</span></>
    : paused ? <>Queue paused — <b>{sum.pending}</b> source{sum.pending === 1 ? '' : 's'} waiting</>
      : sum.pending ? <>Starting next source…</> : <>Idle</>;
  return (
    <section className="card pp-overall">
      <div className="pp-overall-h">
        <span className={`pp-pulse ${aj ? 'on' : paused ? 'paused' : ''}`}>{aj ? <LoaderCircle size={18} className="spin" /> : paused ? <Clock size={18} /> : <Hourglass size={18} />}</span>
        <div className="grow" style={{ minWidth: 0 }}>
          <div className="pp-headline">{headline}</div>
          <div className="faint small">
            {aj ? `${PHASE_WORD[aj.phase || 'scan'] || aj.phase} · ${aj.message || ''}` : `${sum.finished} of ${sum.total} sources finished`}
          </div>
        </div>
        <div className="pp-bigpct">{Math.floor(sum.fraction * 100)}<span>%</span></div>
      </div>
      <div className="pp-overall-bar"><div style={{ width: `${Math.max(1, sum.fraction * 100)}%` }} /></div>
      <div className="pp-srcticks">
        {rows.map((r, i) => {
          const j = r.job;
          const st = r.kind === 'pending' ? 'wait' : !j ? 'wait' : isActive(j) ? 'run' : j.status === 'done' ? 'ok' : 'bad';
          return <span key={r.key} className={`tick ${st}`} title={`${i + 1}. ${r.label} — ${r.kind === 'pending' ? 'waiting' : j?.status}`}>{i + 1}. {r.label}</span>;
        })}
      </div>
      <div className="pp-kpis">
        <Kpi icon={<Layers size={13} />} label="Items processed" value={fmtNum(processed)} sub={t.pending ? `${fmtNum(t.pending)} discovered, not yet processed` : `${fmtNum(t.folders)} folders`} />
        <Kpi icon={<Gauge size={13} />} label="Items / sec" value={aj ? fmtRate(aj.items_per_sec) : '—'} sub={aj?.avg_items_per_sec ? `average ${fmtRate(aj.avg_items_per_sec)} in this phase` : 'current throughput'} />
        <Kpi icon={<Timer size={13} />} label="Elapsed" value={fmtSecs(sum.elapsedSeconds)} sub={aj?.elapsed != null ? `current source ${fmtSecs(aj.elapsed)}` : 'whole run'} />
        <Kpi icon={<Hourglass size={13} />} label="Remaining (est.)" value={sum.etaSeconds != null ? `≈ ${fmtSecs(sum.etaSeconds)}` : '—'} sub={aj?.eta_seconds != null ? `current source ≈ ${fmtSecs(aj.eta_seconds)}` : aj?.phase === 'scan' ? 'estimating after scan' : 'all queued sources'} />
        <Kpi icon={<HardDrive size={13} />} label="Data processed" value={fmtBytes(sum.bytesDone)} sub={sum.bytesTotal ? `of ${fmtBytes(sum.bytesTotal)} source data` : 'source data'} />
        <Kpi icon={<TriangleAlert size={13} />} label="Problem items" value={fmtNum(problems)} tone={problems ? 'warn' : undefined}
          sub={problems ? `${fmtNum(t.by_status.encrypted)} encrypted · ${fmtNum(t.by_status.error + t.by_status.corrupt)} errors` : 'none so far'} />
      </div>
    </section>
  );
}

function Completion({ status, sum, onExport, onExamine, onAdd, onIssues, exporting, isRun }: {
  status: ProcStatus; sum: RunSummary; onExport: () => void; onExamine: () => void; onAdd: () => void; exporting: boolean; isRun: boolean;
  onIssues: (f: { status?: string }) => void;
}) {
  const t = status.totals;
  const problems = Object.entries(t.by_status).reduce((a, [k, v]) => a + (k === 'ok' ? 0 : v), 0);
  const ok = sum.failed === 0;
  const facts: [string, string, JSX.Element][] = [
    ['Items', fmtNum(t.items), <Layers size={14} key="i" />],
    ['Containers expanded', fmtNum(t.expanded), <Boxes size={14} key="c" />],
    ['Nested items', fmtNum(t.nested), <Database size={14} key="n" />],
    ['E-mails', fmtNum(t.emails), <Mail size={14} key="m" />],
    ['OCR documents / pages', `${fmtNum(t.ocr_docs)} / ${fmtNum(t.ocr_pages)}`, <ScanText size={14} key="o" />],
    ['Source data', fmtBytes(t.source_bytes), <HardDrive size={14} key="b" />],
    ['Duplicates', fmtNum(t.duplicates), <ListOrdered size={14} key="d" />],
    ['Processing time', fmtSecs(isRun ? sum.elapsedSeconds : status.processing_seconds), <Timer size={14} key="t" />],
  ];
  return (
    <section className={`card pp-complete ${ok ? '' : 'warn'}`}>
      <div className="pp-complete-h">
        <span className="ic">{ok ? <CircleCheck size={26} /> : <TriangleAlert size={26} />}</span>
        <div className="grow">
          <h2>{ok ? 'Processing complete' : 'Processing finished with failures'}</h2>
          <div className="muted">
            {sum.total} evidence source{sum.total === 1 ? '' : 's'} · {fmtNum(t.items)} items · {fmtBytes(t.source_bytes)}
            {sum.failed ? ` · ${sum.failed} failed or cancelled` : ''}
            {t.needs_ocr ? ` · ${fmtNum(t.needs_ocr)} scanned document(s) need OCR` : ''}
          </div>
        </div>
        <div className="row" style={{ gap: 8 }}>
          <button className="btn" onClick={onAdd}><Plus size={14} /> Add evidence</button>
          <button className="btn" onClick={onExport} disabled={exporting}><FileDown size={14} /> {exporting ? 'Preparing…' : 'Export processing report'}</button>
          <button className="btn primary" onClick={onExamine}><ExternalLink size={14} /> Open in Case Examiner</button>
        </div>
      </div>
      <div className="pp-facts">
        {facts.map(([l, v, ic]) => <div key={l} className="pp-fact"><span className="l">{ic}{l}</span><b>{v}</b></div>)}
      </div>
      {problems > 0 && (
        <div className="pp-reasons">
          <div className="section-title" style={{ marginBottom: 6 }}>Items that could not be fully examined</div>
          {status.issue_reasons.slice(0, 6).map((r) => (
            <button key={`${r.status}-${r.reason}`} className="pp-reason" onClick={() => onIssues({ status: r.status })}>
              <span className={`badge ${STATUS_TONE[r.status] || ''}`}>{r.status}</span>
              <span className="grow ellipsis" title={r.reason}>{r.reason || 'no detail recorded'}</span>
              <b>{fmtNum(r.count)}</b>
            </button>
          ))}
        </div>
      )}
    </section>
  );
}

function SourceCard({ cid, row, n, waitingFor, onIssues, onLog, queue, casePath }: {
  cid: string; row: RunRow; n: number; waitingFor: string | null; onIssues: (f: { status?: string; evidence_id?: number }) => void; onLog: (id: number | null) => void;
  queue: QueueState | null; casePath: string;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const j = row.job;
  const cancel = useMutation({
    mutationFn: () => papi.cancelJob(cid, j!.id),
    onSuccess: () => {
      if (queue?.pending.length) setQueue(casePath, cid, (s) => ({ ...s, paused: true }));
      toast('info', 'Cancellation requested', queue?.pending.length ? 'The queue is paused — resume it to continue with the next source.' : undefined);
      qc.invalidateQueries({ queryKey: ['pstatus', cid] });
    },
  });
  const active = !!j && isActive(j);
  const ev = row.evidence;
  const stats = ev?.stats;
  const problems = stats?.by_status ? Object.entries(stats.by_status).reduce((a, [k, v]) => a + (k === 'ok' ? 0 : v), 0) : 0;
  const state = row.kind === 'pending' ? 'pending' : !j ? 'unknown' : j.status;
  const icon = state === 'pending' || state === 'queued' ? <Clock size={16} color="var(--text-3)" />
    : state === 'running' ? <LoaderCircle size={16} className="spin" color="var(--accent)" />
      : state === 'done' ? <CircleCheck size={16} color="var(--good)" />
        : state === 'cancelled' ? <Ban size={16} color="var(--text-3)" /> : <CircleX size={16} color="var(--bad)" />;
  const phasePct = j && active && j.total > 0 ? Math.min(100, (j.done / j.total) * 100) : 0;
  return (
    <div className={`card pp-srccard ${active ? 'active' : ''} ${state}`}>
      <div className="row" style={{ gap: 10 }}>
        <span className="pp-src-n sm">{n}</span>
        {icon}
        <div className="grow" style={{ minWidth: 0 }}>
          <div className="row" style={{ gap: 8 }}>
            <b className="ellipsis">{row.label}</b>
            {row.custodian && <span className="faint small ellipsis">· {row.custodian}</span>}
          </div>
          <div className="mono faint tiny ellipsis" title={row.path}>{row.path}</div>
        </div>
        {row.kind === 'pending'
          ? <button className="btn ghost sm" title="Remove from queue" onClick={() => setQueue(casePath, cid, (s) => ({ ...s, pending: s.pending.filter((p) => p.key !== row.key) }))}><Trash2 size={13} /> Remove</button>
          : active ? <button className="btn sm danger" onClick={() => cancel.mutate()} disabled={cancel.isPending || j!.status === 'cancelled'}><X size={13} /> Cancel</button>
            : j && <button className="btn ghost sm" onClick={() => onLog(j.id)}><ScrollText size={13} /> Log</button>}
      </div>
      {row.kind === 'pending' ? (
        <div className="pp-srcwait small faint">
          {queue?.paused ? 'Queue paused' : waitingFor ? `Waiting — starts after “${waitingFor}”` : 'Starting…'}
          {row.scanFiles != null && <> · {fmtNum(row.scanFiles)} files · {fmtBytes(row.scanBytes)}</>}
        </div>
      ) : j && active ? (
        <div className="pp-srclive">
          <div className="row" style={{ gap: 14, flexWrap: 'wrap' }}>
            <PhaseTrack phase={j.phase} status={j.status} />
            <div className="grow" />
            <span className="small muted">{j.status === 'queued' ? 'Starting process…' : j.message || ''}</span>
          </div>
          <div className="row" style={{ gap: 10, marginTop: 10 }}>
            <div className="grow"><Progress value={j.phase === 'scan' ? 0 : phasePct} indeterminate={j.status === 'queued' || j.phase === 'scan' || !j.total} /></div>
            <span className="small num" style={{ minWidth: 120 }}>{fmtNum(j.done)} / {fmtNum(j.total)}{j.phase !== 'scan' && j.total ? ` · ${Math.floor(phasePct)}%` : ''}</span>
          </div>
          <div className="pp-srcstats">
            <span><Gauge size={12} /> {fmtRate(j.items_per_sec)}/s</span>
            <span><Timer size={12} /> {fmtSecs(j.elapsed)}</span>
            <span><Hourglass size={12} /> {j.eta_seconds != null ? `≈ ${fmtSecs(j.eta_seconds)} left` : '—'}</span>
            <span><HardDrive size={12} /> {fmtBytes(j.bytes_done)} / {fmtBytes(j.bytes_total)}</span>
            {problems > 0 && <button className="pp-linkbtn warn" onClick={() => onIssues({ evidence_id: ev?.id })}><TriangleAlert size={12} /> {fmtNum(problems)} problem items</button>}
          </div>
          {j.current && (
            <div className="pp-current" title={j.current}>
              <span className="faint">{j.phase === 'scan' ? 'Folder' : 'Working on'}</span>
              <span className="mono ellipsis grow">{displayPath(j.current)}</span>
              {j.current_secs != null && j.current_secs >= 3 && <span className="faint small">{fmtSecs(j.current_secs)}</span>}
            </div>
          )}
          {j.alive === false && <div className="pp-warnline"><TriangleAlert size={13} /> The processing process is no longer running. It will be marked failed when the service restarts — cancel it to continue.</div>}
        </div>
      ) : j ? (
        <div className="pp-srcdone">
          <span>{fmtNum(ev?.item_count ?? stats?.items)} items</span>
          <span>{fmtBytes(ev?.total_bytes)}</span>
          <span>{fmtSecs(j.elapsed)}</span>
          {j.items_per_sec != null && <span>{fmtRate(j.items_per_sec)} items/s</span>}
          {(stats?.containers || 0) > 0 && <span>{fmtNum(stats?.containers)} containers</span>}
          {problems > 0 ? <button className="pp-linkbtn warn" onClick={() => onIssues({ evidence_id: ev?.id })}><TriangleAlert size={12} /> {fmtNum(problems)} problem items</button> : <span className="good">no problems</span>}
          {(j.status === 'failed' || j.status === 'cancelled') && <span className="bad ellipsis" title={j.message || ''} style={{ flexBasis: '100%' }}>{j.message}</span>}
        </div>
      ) : <div className="faint small">No processing job recorded.</div>}
    </div>
  );
}

function LogMini({ lines, onMore }: { lines: ProcStatus['log']['lines']; onMore: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { const el = ref.current; if (el) el.scrollTop = el.scrollHeight; }, [lines]);
  return (
    <SectionCard title="Live log" icon={<ScrollText size={15} />} right={<button className="btn ghost sm" onClick={onMore}>Full log</button>} bodyClass="flush">
      <div className="pp-log mini" ref={ref}>
        {lines.length === 0 ? <div className="faint">No log lines yet.</div> : lines.map((l, i) => (
          <div key={i} className={`ln ${l.level}`}><span className="tm">{clock(l.t, l.clock)}</span><span className="msg">{l.msg}</span></div>
        ))}
      </div>
    </SectionCard>
  );
}

export default function LiveView(p: Props) {
  const { status: s, rows, sum } = p;
  const t = s.totals;
  const showComplete = p.done && (sum.complete || !p.isRun);
  const cats = s.by_category.filter((c) => c.category !== 'Folder').slice(0, 12);
  const activeIdx = rows.findIndex((r) => r.job && isActive(r.job));
  return (
    <div className="pp-live-wrap">
      {p.queue?.error && (
        <div className="pp-banner bad">
          <TriangleAlert size={16} /><span className="grow">{p.queue.error}</span>
          <button className="btn sm" onClick={() => setQueue(s.case.path, p.cid, (x) => ({ ...x, error: null, paused: false }))}><Play size={13} /> Retry</button>
          <button className="btn sm ghost" onClick={() => setQueue(s.case.path, p.cid, (x) => ({ ...x, error: null, pending: x.pending.slice(1), paused: false }))}><Trash2 size={13} /> Skip this source</button>
        </div>
      )}
      {showComplete
        ? <Completion status={s} sum={sum} onExport={p.onExport} onExamine={p.onExamine} onAdd={p.onAdd} exporting={p.exporting} isRun={p.isRun} onIssues={p.onIssues} />
        : <Overall status={s} sum={sum} queue={p.queue} rows={rows} />}
      <div className="pp-livegrid">
        <div className="col" style={{ gap: 10, minWidth: 0 }}>
          <div className="pp-coltitle">
            <span className="section-title">{p.isRun ? 'Evidence in this run' : 'Evidence in this case'}</span>
            <span className="faint small">{sum.finished}/{sum.total} finished{sum.pending ? ` · ${sum.pending} queued` : ''}</span>
          </div>
          {rows.map((r, i) => (
            <SourceCard key={r.key} cid={p.cid} row={r} n={i + 1} queue={p.queue} casePath={s.case.path} onIssues={p.onIssues} onLog={p.onLog}
              waitingFor={r.kind === 'pending' ? (rows[i - 1]?.label ?? (activeIdx >= 0 ? rows[activeIdx].label : null)) : null} />
          ))}
        </div>
        <div className="col" style={{ gap: 12, minWidth: 0 }}>
          <SectionCard title="Items by category" icon={<Layers size={15} />} sub={t.pending ? `${fmtNum(t.pending)} still to categorise` : `${fmtNum(t.files)} files`}>
            {cats.length === 0 ? <div className="faint small">Categories appear as items are processed.</div> : (
              <BarList labelWidth={150} data={cats.map((c) => ({
                key: c.category, value: c.count, color: categoryColor(c.category), extra: fmtBytes(c.bytes),
                label: <><CategoryIcon category={c.category} size={12} boxed={false} />{c.category}</>,
              }))} />
            )}
          </SectionCard>
          <SectionCard title="Item status" icon={<CircleCheck size={15} />} sub="click to list problem items">
            <StatusCounts counts={t.by_status} onPick={(st) => st !== 'ok' && p.onIssues({ status: st })} />
            <div className="pp-minifacts">
              <span><Boxes size={12} /> {fmtNum(t.expanded)} containers expanded</span>
              <span><Mail size={12} /> {fmtNum(t.emails)} e-mails</span>
              <span><ScanText size={12} /> {fmtNum(t.ocr_pages)} OCR pages</span>
              {t.keyword_items > 0 && <span>{fmtNum(t.keyword_items)} keyword hits</span>}
            </div>
          </SectionCard>
        </div>
      </div>
      <div className="pp-livegrid bottom">
        <SectionCard title="Recent problem items" icon={<TriangleAlert size={15} />} sub={s.issues.length ? `latest ${Math.min(8, s.issues.length)} of ${fmtNum(Object.entries(t.by_status).reduce((a, [k, v]) => a + (k === 'ok' ? 0 : v), 0))}` : undefined}
          right={s.issues.length ? <button className="btn ghost sm" onClick={() => p.onIssues({})}>View all</button> : null} bodyClass="flush">
          {s.issues.length === 0 ? <div className="faint small" style={{ padding: '10px 14px' }}>No encrypted, corrupt, unsupported or failed items so far.</div> : (
            <div className="pp-issues mini">
              {s.issues.slice(0, 8).map((i) => (
                <div key={i.id} className="pp-issue">
                  <span className={`badge ${STATUS_TONE[i.status] || ''}`}>{i.status}</span>
                  <div className="grow" style={{ minWidth: 0 }}>
                    <div className="ellipsis"><b>{i.name}</b> <span className="faint small">{displayPath(i.vpath)}</span></div>
                    <div className="faint small ellipsis" title={i.detail || ''}>{i.detail || '—'}</div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
        <LogMini lines={s.log.lines.slice(-14)} onMore={() => p.onLog(s.log.job_id)} />
      </div>
    </div>
  );
}

