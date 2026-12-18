// Processing dashboard view: overall progress (or the completion summary), a scope switch ("This run" |
// "Whole case", see Dashboard), one accurate item-status breakdown, problems grouped by reason (with retry),
// per-evidence rows, categories and, while processing, per-source phase trees and the live log.
import { useEffect, useMemo, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Ban, Check, CircleCheck, ExternalLink, FileDown, HardDrive, LoaderCircle, Pause, Play, Plus, ScrollText, Trash2, TriangleAlert, X,
} from 'lucide-react';
import { Button, Card, Chip, StatNumber, StripedProgress, TaskTree, type TaskGroup } from '../../ui';
import { displayPath, fmtBytes, fmtNum } from '../../lib/format';
import { isActive, papi, type ProcEvidence, type ProcStatus, type ProcTotals } from '../api';
import {
  Note, RunBadge, clock, fmtClock, fmtRate, fmtSecs, jobState, phaseNodes, problemCount, splitUnit,
  type RunState,
} from '../bits';
import { CategoryList, EvidenceRows, ProblemsSummary, StatusBreakdown, ThroughputCard, type IssueFilter } from './Panels';
import { setQueue, type QueueState } from '../queue';
import { useNotify } from '../notify';
import { jobFraction, type RunRow, type RunSummary } from './run';

interface Props {
  cid: string; status: ProcStatus; rows: RunRow[]; isRun: boolean; sum: RunSummary; queue: QueueState | null; done: boolean;
  scope: Scope; runIds: number[];
  onIssues: (f: IssueFilter) => void; onLog: (jobId: number | null) => void; onOpenEvidence: (id: number) => void;
  onExport: () => void; onExamine: () => void; onAdd: () => void; onTogglePause: () => void; exporting: boolean;
}

const PHASE_WORD: Record<string, string> = { scan: 'Scanning folders', process: 'Processing items', finalise: 'Finalising', done: 'Done' };
const TILE: Record<RunState, 'cyan' | 'lime' | 'red' | 'lavender' | 'neutral'> = {
  running: 'cyan', starting: 'cyan', done: 'lime', failed: 'red', cancelled: 'neutral', waiting: 'lavender', unknown: 'neutral',
};
const CHIP: Record<RunState, 'cyan' | 'lime' | 'orange' | 'lavender' | 'neutral'> = {
  running: 'cyan', starting: 'cyan', done: 'lime', failed: 'orange', cancelled: 'neutral', waiting: 'lavender', unknown: 'neutral',
};

const rowState = (r: RunRow, jobs: ProcStatus['jobs']): RunState => (r.kind === 'pending' ? 'waiting' : jobState(r.job, jobs));

// ------------------------------------------------------------------ overall
function Overall({ status, sum, queue, rows, onTogglePause, onCancel, cancelling }: {
  status: ProcStatus; sum: RunSummary; queue: QueueState | null; rows: RunRow[]; onTogglePause: () => void; onCancel: (() => void) | null; cancelling: boolean;
}) {
  const aj = sum.activeRow?.job;
  const idx = sum.activeRow ? rows.indexOf(sum.activeRow) + 1 : 0;
  const ajWaiting = !!aj && jobState(aj, status.jobs) === 'waiting';
  const paused = !!queue?.paused && !aj;
  const headline = aj
    ? <>Processing {idx} of {sum.total} <span className="pp-overall__sep">—</span> <span className="pp-overall__label">{sum.activeRow!.label}</span></>
    : paused ? <>Queue paused <span className="pp-overall__sep">—</span> {sum.pending} source{sum.pending === 1 ? '' : 's'} waiting</>
      : sum.pending ? <>Starting next source…</> : <>Idle</>;
  const sub = aj
    ? (aj.status === 'queued' ? (ajWaiting ? 'Waiting — will start automatically when the running job of this case finishes' : 'Starting the processing service…')
      : `${PHASE_WORD[aj.phase || 'scan'] || aj.phase}${aj.message ? ` · ${aj.message}` : ''}`)
    : `${sum.finished} of ${sum.total} sources finished`;
  const pct = Math.floor(sum.fraction * 100);
  const hasQueue = !!queue && (queue.pending.length > 0 || queue.paused);
  return (
    <Card variant="floating" padding="lg" className="pp-overall" aria-label="Overall progress"
      eyebrow="Overall progress"
      title={headline}
      subtitle={sub}
      action={<div className="pp-overall__actions">
        {hasQueue && (
          <Button variant="secondary" size="sm" leadingIcon={queue!.paused ? <Play size={14} /> : <Pause size={14} />} onClick={onTogglePause}
            title={queue!.paused ? 'Start the next queued source when nothing is running' : 'No new source is started; the running source (if any) continues'}>
            {queue!.paused ? 'Resume queue' : 'Pause queue'}
          </Button>
        )}
        {onCancel && <Button variant="danger" size="sm" leadingIcon={<X size={14} />} onClick={onCancel} loading={cancelling}>Cancel current</Button>}
      </div>}>
      <div className="pp-overall__bar">
        <StripedProgress value={sum.fraction * 100} valueText={`${pct}%`} animated={!!aj && aj.status === 'running'} height={30} label="Overall processing progress" />
      </div>
      <div className="pp-overall__foot">
        <div className="pp-overall__eta ui-tnum">
          <span><span className="ui-muted">Remaining</span> <b>{sum.etaSeconds != null ? `≈ ${fmtSecs(sum.etaSeconds)}` : aj?.phase === 'scan' ? 'estimating…' : '—'}</b></span>
          <span><span className="ui-muted">Elapsed</span> <b>{fmtSecs(sum.elapsedSeconds)}</b></span>
          {hasQueue && <span><span className="ui-muted">Queue</span> <b>{queue!.paused ? 'paused' : `${queue!.pending.length} waiting`}</b></span>}
        </div>
        <div className="pp-chips pp-overall__ticks" aria-label="Sources in this run">
          {rows.map((r, i) => {
            const st = rowState(r, status.jobs);
            return (
              <Chip key={r.key} tone={CHIP[st]} size="sm" dot={st === 'running' || st === 'starting' ? 'cyan' : undefined}
                icon={st === 'done' ? <Check size={12} strokeWidth={3} /> : st === 'failed' ? <TriangleAlert size={12} /> : undefined}
                title={`${i + 1}. ${r.label} — ${st}`}>
                {i + 1}. {r.label}
              </Chip>
            );
          })}
        </div>
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ completion
function Completion({ status, sum, totals, scope, scopeCount, onExport, onExamine, onAdd, exporting, isRun }: {
  status: ProcStatus; sum: RunSummary; totals: ProcTotals; scope: Scope; scopeCount: number;
  onExport: () => void; onExamine: () => void; onAdd: () => void; exporting: boolean; isRun: boolean;
}) {
  const t = totals;
  const problems = problemCount(t.by_status);
  const ok = sum.failed === 0;
  const [src, srcUnit] = splitUnit(fmtBytes(t.source_bytes));
  const nEv = status.evidence.length;
  const facts: { label: string; value: string; unit?: string }[] = [
    { label: 'items', value: fmtNum(t.items) },
    { label: 'source data', value: src, unit: srcUnit },
    { label: 'e-mails', value: fmtNum(t.emails) },
    { label: 'containers expanded', value: fmtNum(t.expanded) },
    { label: 'nested items', value: fmtNum(t.nested) },
    { label: 'duplicates', value: fmtNum(t.duplicates) },
    { label: 'OCR docs / pages', value: `${fmtNum(t.ocr_docs)} / ${fmtNum(t.ocr_pages)}` },
    { label: 'processing time', value: fmtSecs(scope === 'run' && isRun ? sum.elapsedSeconds : status.processing_seconds) },
  ];
  const caseItems = status.totals.items;
  return (
    <Card variant="floating" padding="md" className={`pp-complete ${ok ? '' : 'is-warn'}`} aria-label="Processing summary">
      <div className="pp-complete__head">
        <span className={`pp-complete__mark ${ok ? '' : 'is-warn'}`} aria-hidden="true">{ok ? <Check size={26} strokeWidth={3} /> : <TriangleAlert size={24} />}</span>
        <div className="pp-complete__titles">
          <div className="ui-micro ui-muted">{ok ? 'Processing complete' : 'Processing finished with failures'} · {scope === 'run' ? 'this run' : 'whole case'}</div>
          <h2 className="ui-display-m pp-complete__title">
            {scope === 'run' ? <>{fmtNum(t.items)} items processed in this run</> : <>{fmtNum(t.items)} items ready for examination</>}
          </h2>
          <div className="pp-complete__sub">
            {scope === 'run'
              ? `${scopeCount} of ${nEv} evidence sources · whole case now ${fmtNum(caseItems)} items`
              : `${nEv} evidence source${nEv === 1 ? '' : 's'} · ${fmtBytes(t.source_bytes)}`}
            {sum.failed ? ` · ${sum.failed} failed or cancelled` : ''}
            {problems ? ` · ${fmtNum(problems)} not fully examined` : ' · no problem items'}
            {t.needs_ocr ? ` · ${fmtNum(t.needs_ocr)} scanned document(s) need OCR` : ''}
          </div>
        </div>
        <div className="pp-complete__actions">
          <Button variant="primary" leadingIcon={<ExternalLink size={16} />} onClick={onExamine}>Open in Case Examiner</Button>
          <div className="pp-complete__secondary">
            <Button variant="secondary" size="sm" leadingIcon={<FileDown size={14} />} onClick={onExport} loading={exporting}>{exporting ? 'Preparing…' : 'Processing report'}</Button>
            <Button variant="ghost" size="sm" leadingIcon={<Plus size={14} />} onClick={onAdd}>Add evidence</Button>
          </div>
        </div>
      </div>
      <div className="pp-facts">
        {facts.map((f) => <StatNumber key={f.label} size="s" value={f.value} unit={f.unit} label={f.label} />)}
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ one evidence source
function SourceBlock({ cid, row, n, waitingFor, onIssues, onLog, queue, casePath, status, expand }: {
  cid: string; row: RunRow; n: number; waitingFor: string | null; onIssues: (f: { status?: string; evidence_id?: number }) => void; onLog: (id: number | null) => void;
  queue: QueueState | null; casePath: string; status: ProcStatus; expand: boolean;
}) {
  const qc = useQueryClient();
  const toast = useNotify();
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
  const problems = problemCount(stats?.by_status);
  const st = rowState(row, status.jobs);
  const showPhases = !!j && st !== 'waiting' && (active || expand || st === 'failed');
  const group: TaskGroup = {
    id: row.key,
    title: <span className="pp-run__title"><span className="ui-ellipsis">{n}. {row.label}</span><RunBadge state={st} /></span>,
    icon: st === 'done' ? <Check strokeWidth={3} /> : st === 'failed' ? <TriangleAlert /> : st === 'cancelled' ? <Ban /> : st === 'running' ? <LoaderCircle className="pp-spin" /> : <HardDrive />,
    iconTone: TILE[st] === 'neutral' ? 'neutral' : TILE[st],
    progress: j && st !== 'waiting' && st !== 'unknown' ? jobFraction(j) : undefined,
    duration: j?.elapsed != null && st !== 'waiting' ? fmtSecs(j.elapsed) : undefined,
    children: showPhases ? phaseNodes(j, { queuedText: 'Waiting — will start automatically' }) : [],
  };
  const waitText = row.kind === 'pending'
    ? (queue?.paused ? 'Queue paused — resume the queue to start this source' : waitingFor ? `Waiting — starts after “${waitingFor}”` : 'Starting…')
    : st === 'waiting' ? 'Waiting — will start automatically' : st === 'starting' ? 'Starting the processing service…' : null;

  return (
    <div className={`pp-run is-${st}`}>
      <TaskTree mode="status" groups={[group]} className={showPhases ? '' : 'pp-run__flat'} />
      {j && active && j.current && (
        <div className="pp-current" title={j.current}>
          <span className="ui-micro ui-muted">{j.phase === 'scan' ? 'Folder' : 'Working on'}</span>
          <span className="ui-mono ui-ellipsis pp-grow">{displayPath(j.current)}</span>
          {j.current_secs != null && j.current_secs >= 3 && <span className="ui-small ui-muted ui-tnum">{fmtSecs(j.current_secs)}</span>}
        </div>
      )}
      {j?.alive === false && <Note tone="alert" icon={<TriangleAlert size={15} />}>The processing process is no longer running. It will be marked failed when the service restarts — cancel it to continue.</Note>}
      {(j?.status === 'failed' || j?.status === 'cancelled') && j.message && <Note tone={j.status === 'failed' ? 'alert' : 'info'} icon={<TriangleAlert size={15} />}>{j.message}</Note>}
      {!showPhases && j && st === 'done' && Object.keys(j.phases || {}).length > 0 && (
        <div className="pp-run__phases ui-tnum" aria-label="Phase durations">
          {(['scan', 'process', 'finalise'] as const).filter((k) => j.phases[k] != null).map((k) => (
            <span key={k}><Check size={12} strokeWidth={3} aria-hidden="true" /> {k === 'scan' ? 'Scan' : k === 'process' ? 'Process' : 'Finalise'} {fmtClock(j.phases[k])}</span>
          ))}
        </div>
      )}
      <div className="pp-run__foot">
        <div className="pp-run__where">
          <span className="ui-mono ui-ellipsis" title={row.path}>{row.path}</span>
          {row.custodian && <span className="pp-run__cust">{row.custodian}</span>}
        </div>
        <div className="pp-run__stats ui-tnum">
          {waitText ? (
            <span className="ui-muted">{waitText}{row.scanFiles != null ? ` · ${fmtNum(row.scanFiles)} files · ${fmtBytes(row.scanBytes)}` : ''}</span>
          ) : j && active ? (
            <>
              <span>{fmtRate(j.items_per_sec)}/s</span>
              <span>{fmtBytes(j.bytes_done)} / {fmtBytes(j.bytes_total)}</span>
              <span>{j.eta_seconds != null ? `≈ ${fmtSecs(j.eta_seconds)} left` : '—'}</span>
            </>
          ) : j ? (
            <>
              <span>{fmtNum(ev?.item_count ?? stats?.items)} items</span>
              <span>{fmtBytes(ev?.total_bytes)}</span>
              {j.items_per_sec != null && <span>{fmtRate(j.items_per_sec)} items/s</span>}
              {(stats?.containers || 0) > 0 && <span>{fmtNum(stats?.containers)} containers</span>}
            </>
          ) : <span className="ui-muted">No processing job recorded.</span>}
          {problems > 0
            ? <button type="button" className="pp-linkbtn is-warn" onClick={() => onIssues({ evidence_id: ev?.id })}><TriangleAlert size={13} aria-hidden="true" /> {fmtNum(problems)} problem item{problems === 1 ? '' : 's'}</button>
            : j && !active && st === 'done' ? <span className="pp-oktext"><CircleCheck size={13} aria-hidden="true" /> no problems</span> : null}
        </div>
        <div className="pp-run__actions">
          {row.kind === 'pending'
            ? <Button variant="ghost" size="sm" leadingIcon={<Trash2 size={14} />} onClick={() => setQueue(casePath, cid, (s) => ({ ...s, pending: s.pending.filter((p) => p.key !== row.key) }))}>Remove</Button>
            : active ? <Button variant="danger" size="sm" leadingIcon={<X size={14} />} onClick={() => cancel.mutate()} loading={cancel.isPending} disabled={j!.status === 'cancelled'}>Cancel</Button>
              : j && <Button variant="ghost" size="sm" leadingIcon={<ScrollText size={14} />} onClick={() => onLog(j.id)}>Log</Button>}
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ log
function LogMini({ lines, onMore }: { lines: ProcStatus['log']['lines']; onMore: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { const el = ref.current; if (el) el.scrollTop = el.scrollHeight; }, [lines]);
  return (
    <Card title="Live log" subtitle="Latest lines of the current job" padding="md"
      action={<Button variant="ghost" size="sm" leadingIcon={<ScrollText size={14} />} onClick={onMore}>Full log</Button>}>
      <div className="pp-log is-mini ui-scroll" ref={ref} role="log" aria-live="off">
        {lines.length === 0 ? <div className="ui-muted">No log lines yet.</div> : lines.map((l, i) => (
          <div key={i} className={`pp-log__ln is-${l.level}`}><span className="pp-log__tm">{clock(l.t, l.clock)}</span><span className="pp-log__msg">{l.msg}</span></div>
        ))}
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ view
export type Scope = 'run' | 'case';

/** Totals for the "This run" scope until the server aggregate arrives: summed from per-evidence stats. */
function sumEvidence(evs: ProcEvidence[]): ProcTotals {
  const z = { ok: 0, encrypted: 0, corrupt: 0, limit: 0, unsupported: 0, error: 0 };
  const t: ProcTotals = { files: 0, folders: 0, items: 0, pending: 0, bytes: 0, source_bytes: 0, nested: 0, containers: 0, duplicates: 0,
    by_status: { ...z }, expanded: 0, ocr_docs: 0, ocr_pages: 0, needs_ocr: 0, emails: 0, artifacts: 0, keyword_items: 0 };
  for (const e of evs) {
    const st = e.stats || {};
    for (const k of ['files', 'folders', 'items', 'pending', 'bytes', 'source_bytes', 'nested', 'containers', 'duplicates'] as const) t[k] += st[k] || 0;
    for (const k of Object.keys(z) as (keyof typeof z)[]) t.by_status[k] += st.by_status?.[k] || 0;
  }
  return t;
}

export default function LiveView(p: Props) {
  const { status: s, rows, sum, scope, runIds } = p;
  const qc = useQueryClient();
  const toast = useNotify();
  const showComplete = p.done && (sum.complete || !p.isRun);
  const activeIdx = rows.findIndex((r) => r.job && isActive(r.job));
  const aj = sum.activeRow?.job;

  const runQ = useQuery({
    queryKey: ['pscope', p.cid, runIds.join(',')],
    queryFn: () => papi.scopeStats(p.cid, runIds),
    enabled: scope === 'run' && runIds.length > 0,
    refetchInterval: s.active ? 1500 : false,
    meta: { silent: true },
  });
  const runEv = useMemo(() => s.evidence.filter((e) => runIds.includes(e.id)), [s.evidence, runIds]);
  const t: ProcTotals = scope === 'run' ? (runQ.data?.totals ?? sumEvidence(runEv)) : s.totals;
  const cats = scope === 'run' ? (runQ.data?.by_category ?? []) : s.by_category;
  const scopeIds = scope === 'run' ? runIds : null;
  const scopeLabel = scope === 'run' ? 'This run' : 'Whole case';
  const scopeEv = scope === 'run' ? runEv : s.evidence;
  const problems = problemCount(t.by_status);
  const processed = t.files - t.pending;

  const cancelCurrent = useMutation({
    mutationFn: () => papi.cancelJob(p.cid, aj!.id),
    onSuccess: () => {
      if (p.queue?.pending.length) setQueue(s.case.path, p.cid, (x) => ({ ...x, paused: true }));
      toast('info', 'Cancellation requested', p.queue?.pending.length ? 'The queue is paused — resume it to continue with the next source.' : undefined);
      qc.invalidateQueries({ queryKey: ['pstatus', p.cid] });
    },
  });

  const [bd, bdUnit] = splitUnit(fmtBytes(sum.bytesDone));
  const sl = scope === 'run' ? 'this run' : 'whole case';

  return (
    <div className="pp-stack">
      {p.queue?.error && (
        <Note tone="alert" icon={<TriangleAlert size={16} />}>
          <span className="pp-grow">{p.queue.error}</span>
          <span className="pp-note__actions">
            <Button size="sm" variant="secondary" leadingIcon={<Play size={14} />} onClick={() => setQueue(s.case.path, p.cid, (x) => ({ ...x, error: null, paused: false }))}>Retry</Button>
            <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={14} />} onClick={() => setQueue(s.case.path, p.cid, (x) => ({ ...x, error: null, pending: x.pending.slice(1), paused: false }))}>Skip this source</Button>
          </span>
        </Note>
      )}

      {showComplete
        ? <Completion status={s} sum={sum} totals={t} scope={scope} scopeCount={runEv.length} onExport={p.onExport} onExamine={p.onExamine} onAdd={p.onAdd} exporting={p.exporting} isRun={p.isRun} />
        : <Overall status={s} sum={sum} queue={p.queue} rows={rows} onTogglePause={p.onTogglePause}
            onCancel={aj ? () => cancelCurrent.mutate() : null} cancelling={cancelCurrent.isPending} />}

      {!showComplete && (
        <div className="pp-statgrid">
          <Card padding="md" eyebrow="Throughput · current job" className="pp-stat">
            <StatNumber size="l" value={aj && aj.status === 'running' ? fmtRate(aj.items_per_sec) : '—'} unit={aj && aj.status === 'running' && aj.items_per_sec != null ? '/s' : undefined} label={aj?.avg_items_per_sec ? `items per second · average ${fmtRate(aj.avg_items_per_sec)} in this phase` : 'items per second'} />
          </Card>
          <Card padding="md" eyebrow={`Items processed · ${sl}`} className="pp-stat">
            <StatNumber size="l" value={fmtNum(processed)} label={t.pending ? `${fmtNum(t.pending)} discovered, not yet processed` : `${fmtNum(t.folders)} folders`} />
          </Card>
          <Card padding="md" eyebrow="Data processed · this run" className="pp-stat">
            <StatNumber size="l" value={bd} unit={bdUnit} label={sum.bytesTotal ? `of ${fmtBytes(sum.bytesTotal)} source data` : 'source data'} />
          </Card>
          <Card padding="md" eyebrow={`Not fully examined · ${sl}`} className="pp-stat">
            <StatNumber size="l" value={fmtNum(problems)} label={problems ? `${fmtNum(t.by_status.limit)} limit · ${fmtNum(t.by_status.encrypted)} encrypted · ${fmtNum(t.by_status.corrupt + t.by_status.error)} damaged/errors` : 'none so far'} />
          </Card>
        </div>
      )}

      <div className="pp-dash2">
        <div className="pp-stack pp-dash2__main">
          {!showComplete && (
            <Card title={p.isRun ? 'Evidence in this run' : 'Evidence in this case'} padding="md"
              subtitle={`${sum.finished} of ${sum.total} finished${sum.pending ? ` · ${sum.pending} queued` : ''} — processed one after another`}>
              <div className="pp-runs">
                {rows.map((r, i) => (
                  <SourceBlock key={r.key} cid={p.cid} row={r} n={i + 1} queue={p.queue} casePath={s.case.path} onIssues={p.onIssues} onLog={p.onLog} status={s}
                    expand={rows.length <= 2}
                    waitingFor={r.kind === 'pending' ? (rows[i - 1]?.label ?? (activeIdx >= 0 ? rows[activeIdx].label : null)) : null} />
                ))}
              </div>
            </Card>
          )}
          <StatusBreakdown totals={t} scopeLabel={scopeLabel} onPick={(f) => p.onIssues({ ...f, evidence_id: scopeEv.length === 1 && scope === 'run' ? scopeEv[0].id : undefined })} />
          <ProblemsSummary cid={p.cid} scopeIds={scopeIds} scopeLabel={scopeLabel} active={s.active} evidence={s.evidence}
            onIssues={(f) => p.onIssues({ ...f, evidence_id: scopeEv.length === 1 && scope === 'run' ? scopeEv[0].id : undefined })} />
        </div>
        <div className="pp-stack pp-dash2__side">
          {showComplete && <EvidenceRows status={s} evidence={scopeEv} scopeLabel={scopeLabel} onIssues={p.onIssues} onLog={p.onLog} onOpen={p.onOpenEvidence} />}
          <CategoryList cid={p.cid} cats={cats} scopeIds={scopeIds} scopeLabel={scopeLabel} pending={t.pending} />
          {showComplete && <ThroughputCard status={s} evidence={scopeEv} scopeLabel={scopeLabel} />}
          {!showComplete && <LogMini lines={s.log.lines.slice(-14)} onMore={() => p.onLog(s.log.job_id)} />}
        </div>
      </div>
    </div>
  );
}
