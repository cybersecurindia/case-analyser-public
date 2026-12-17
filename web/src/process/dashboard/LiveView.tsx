// Live processing view (ref2): overall striped progress + ETA, hero numbers, per-evidence phase trees,
// processed vs remaining, items per evidence (dark card), item status, categories, problems and the live log.
import { useEffect, useRef } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
  Ban, Check, CircleCheck, ExternalLink, FileDown, HardDrive, LoaderCircle, Pause, Play, Plus, ScrollText, Trash2, TriangleAlert, X,
} from 'lucide-react';
import {
  Button, Card, Chip, HatchBarPair, ListRow, ProgressLine, SegmentBars, SegmentedPillBar, StatNumber, StripedProgress, TaskTree,
  type PillSegment, type TaskGroup,
} from '../../ui';
import { iconFor } from '../../components/CategoryIcon';
import { displayPath, fmtBytes, fmtNum } from '../../lib/format';
import { isActive, papi, type ProcStatus } from '../api';
import {
  IconTile, ItemStatusBadge, Note, RunBadge, STATUS_HELP, STATUS_LABEL, clock, fmtClock, fmtRate, fmtSecs, jobState, phaseNodes, problemCount, splitUnit,
  type RunState,
} from '../bits';
import { setQueue, type QueueState } from '../queue';
import { useNotify } from '../notify';
import { jobFraction, type RunRow, type RunSummary } from './run';

interface Props {
  cid: string; status: ProcStatus; rows: RunRow[]; isRun: boolean; sum: RunSummary; queue: QueueState | null; done: boolean;
  onIssues: (f: { status?: string; evidence_id?: number }) => void; onLog: (jobId: number | null) => void;
  onExport: () => void; onExamine: () => void; onAdd: () => void; onTogglePause: () => void; exporting: boolean;
}

const PHASE_WORD: Record<string, string> = { scan: 'Scanning folders', process: 'Processing items', finalise: 'Finalising', done: 'Done' };
const TILE: Record<RunState, 'cyan' | 'lime' | 'red' | 'lavender' | 'neutral'> = {
  running: 'cyan', starting: 'cyan', done: 'lime', failed: 'red', cancelled: 'neutral', waiting: 'lavender', unknown: 'neutral',
};
const CHIP: Record<RunState, 'cyan' | 'lime' | 'orange' | 'lavender' | 'neutral'> = {
  running: 'cyan', starting: 'cyan', done: 'lime', failed: 'orange', cancelled: 'neutral', waiting: 'lavender', unknown: 'neutral',
};

/** Round up to a readable axis maximum (1, 1.5, 2, 2.5 … × 10^k). */
function niceMax(v: number): number {
  const p = 10 ** Math.floor(Math.log10(v));
  return ([1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((m) => m * p >= v) ?? 10) * p;
}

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
function Completion({ status, sum, onExport, onExamine, onAdd, onIssues, exporting, isRun }: {
  status: ProcStatus; sum: RunSummary; onExport: () => void; onExamine: () => void; onAdd: () => void; exporting: boolean; isRun: boolean;
  onIssues: (f: { status?: string }) => void;
}) {
  const t = status.totals;
  const problems = problemCount(t.by_status);
  const ok = sum.failed === 0;
  const [src, srcUnit] = splitUnit(fmtBytes(t.source_bytes));
  const facts: { label: string; value: string; unit?: string }[] = [
    { label: 'items', value: fmtNum(t.items) },
    { label: 'containers expanded', value: fmtNum(t.expanded) },
    { label: 'nested items', value: fmtNum(t.nested) },
    { label: 'e-mails', value: fmtNum(t.emails) },
    { label: 'OCR documents / pages', value: `${fmtNum(t.ocr_docs)} / ${fmtNum(t.ocr_pages)}` },
    { label: 'source data', value: src, unit: srcUnit },
    { label: 'duplicates', value: fmtNum(t.duplicates) },
    { label: 'processing time', value: fmtSecs(isRun ? sum.elapsedSeconds : status.processing_seconds) },
  ];
  return (
    <Card variant="floating" padding="lg" className={`pp-complete ${ok ? '' : 'is-warn'}`} aria-label="Processing summary">
      <div className="pp-complete__head">
        <span className={`pp-complete__mark ${ok ? '' : 'is-warn'}`} aria-hidden="true">{ok ? <Check size={30} strokeWidth={3} /> : <TriangleAlert size={28} />}</span>
        <div className="pp-complete__titles">
          <div className="ui-micro ui-muted">{ok ? 'Processing complete' : 'Processing finished with failures'}</div>
          <h2 className="ui-display-m pp-complete__title">{fmtNum(t.items)} items ready for examination</h2>
          <div className="pp-complete__sub">
            {sum.total} evidence source{sum.total === 1 ? '' : 's'} · {fmtBytes(t.source_bytes)}
            {sum.failed ? ` · ${sum.failed} failed or cancelled` : ''}
            {problems ? ` · ${fmtNum(problems)} problem item${problems === 1 ? '' : 's'}` : ' · no problem items'}
            {t.needs_ocr ? ` · ${fmtNum(t.needs_ocr)} scanned document(s) need OCR` : ''}
          </div>
        </div>
        <div className="pp-complete__actions">
          <Button variant="primary" size="lg" leadingIcon={<ExternalLink size={17} />} onClick={onExamine}>Open in Case Examiner</Button>
          <div className="pp-complete__secondary">
            <Button variant="secondary" leadingIcon={<FileDown size={15} />} onClick={onExport} loading={exporting}>{exporting ? 'Preparing…' : 'Export processing report'}</Button>
            <Button variant="ghost" leadingIcon={<Plus size={15} />} onClick={onAdd}>Add evidence</Button>
          </div>
        </div>
      </div>
      <div className="pp-facts">
        {facts.map((f) => <StatNumber key={f.label} size="m" value={f.value} unit={f.unit} label={f.label} />)}
      </div>
      {problems > 0 && (
        <div className="pp-reasons">
          <div className="ui-micro ui-muted">Items that could not be fully examined — recorded in the case, not skipped</div>
          <div className="pp-rows">
            {status.issue_reasons.slice(0, 6).map((r) => (
              <ListRow key={`${r.status}-${r.reason}`} dense onClick={() => onIssues({ status: r.status })}
                title={r.reason || 'No detail recorded'} badge={<ItemStatusBadge status={r.status} />}
                metrics={[`${fmtNum(r.count)} item${r.count === 1 ? '' : 's'}`]}
                secondary={STATUS_HELP[r.status]} />
            ))}
          </div>
        </div>
      )}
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
export default function LiveView(p: Props) {
  const { status: s, rows, sum } = p;
  const qc = useQueryClient();
  const toast = useNotify();
  const t = s.totals;
  const showComplete = p.done && (sum.complete || !p.isRun);
  const activeIdx = rows.findIndex((r) => r.job && isActive(r.job));
  const aj = sum.activeRow?.job;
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

  // ref1 4-pill distribution: OK / Encrypted / Damaged / Unsupported (+ limit & error as chips)
  const seg: PillSegment[] = [
    { id: 'ok', label: 'OK', value: t.by_status.ok, style: 'solid' },
    { id: 'encrypted', label: 'Encrypted', value: t.by_status.encrypted, style: 'white' },
    { id: 'corrupt', label: 'Damaged', value: t.by_status.corrupt, style: 'hatch' },
    { id: 'unsupported', label: 'Unsupported', value: t.by_status.unsupported, style: 'outline' },
  ];
  const cats = s.by_category.filter((c) => c.category !== 'Folder').slice(0, 8);
  const catMax = Math.max(1, ...cats.map((c) => c.count));
  const evBars = s.evidence.map((e) => {
    const n = e.item_count || e.stats?.items || 0;
    return { label: e.label, value: n, tone: n ? undefined : ('muted' as const), avatar: { name: e.custodian || e.label } };
  });
  const totalItems = evBars.reduce((a, b) => a + b.value, 0);
  const barMax = niceMax(Math.max(1, ...evBars.map((b) => b.value)));
  const remainingBytes = Math.max(0, sum.bytesTotal - sum.bytesDone);
  const [bd, bdUnit] = splitUnit(fmtBytes(sum.bytesDone));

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
        ? <Completion status={s} sum={sum} onExport={p.onExport} onExamine={p.onExamine} onAdd={p.onAdd} exporting={p.exporting} isRun={p.isRun} onIssues={p.onIssues} />
        : <Overall status={s} sum={sum} queue={p.queue} rows={rows} onTogglePause={p.onTogglePause}
            onCancel={aj ? () => cancelCurrent.mutate() : null} cancelling={cancelCurrent.isPending} />}

      {!showComplete && (
        <div className="pp-statgrid">
          <Card padding="md" eyebrow="Throughput" className="pp-stat">
            <StatNumber size="xl" value={aj && aj.status === 'running' ? fmtRate(aj.items_per_sec) : '—'} unit={aj && aj.status === 'running' && aj.items_per_sec != null ? '/s' : undefined} label={aj?.avg_items_per_sec ? `items per second · average ${fmtRate(aj.avg_items_per_sec)} in this phase` : 'items per second'} />
          </Card>
          <Card padding="md" eyebrow="Items processed" className="pp-stat">
            <StatNumber size="xl" value={fmtNum(processed)} label={t.pending ? `${fmtNum(t.pending)} discovered, not yet processed` : `${fmtNum(t.folders)} folders`} />
          </Card>
          <Card padding="md" eyebrow="Data processed" className="pp-stat">
            <StatNumber size="xl" value={bd} unit={bdUnit} label={sum.bytesTotal ? `of ${fmtBytes(sum.bytesTotal)} source data` : 'source data'} />
          </Card>
          <Card padding="md" eyebrow="Problem items" className="pp-stat">
            <StatNumber size="xl" value={fmtNum(problems)} label={problems ? `${fmtNum(t.by_status.encrypted)} encrypted · ${fmtNum(t.by_status.error + t.by_status.corrupt)} damaged or errors` : 'none so far'} />
          </Card>
        </div>
      )}

      <div className="pp-livegrid">
        <div className="pp-stack">
        <Card title={p.isRun ? 'Evidence in this run' : 'Evidence in this case'} padding="lg"
          subtitle={`${sum.finished} of ${sum.total} finished${sum.pending ? ` · ${sum.pending} queued` : ''} — processed one after another`}>
          <div className="pp-runs">
            {rows.map((r, i) => (
              <SourceBlock key={r.key} cid={p.cid} row={r} n={i + 1} queue={p.queue} casePath={s.case.path} onIssues={p.onIssues} onLog={p.onLog} status={s}
                expand={rows.length <= 2}
                waitingFor={r.kind === 'pending' ? (rows[i - 1]?.label ?? (activeIdx >= 0 ? rows[activeIdx].label : null)) : null} />
            ))}
          </div>
        </Card>
        <Card title="Item status" padding="md" subtitle="Click a status to list those items">
            <SegmentedPillBar aria-label="Item status distribution" segments={seg} height={38} minPillWidth={56}
              onSegmentClick={(sg) => sg.id && sg.id !== 'ok' && p.onIssues({ status: sg.id })} />
            <div className="pp-chips">
              {(['limit', 'error'] as const).map((k) => (
                <Chip key={k} tone={t.by_status[k] ? 'orange' : 'neutral'} size="sm" onClick={() => p.onIssues({ status: k })} title={STATUS_HELP[k]}>
                  {STATUS_LABEL[k]} <b className="ui-tnum">{fmtNum(t.by_status[k])}</b>
                </Chip>
              ))}
              <Chip tone="neutral" size="sm">{fmtNum(t.expanded)} containers expanded</Chip>
              <Chip tone="neutral" size="sm">{fmtNum(t.emails)} e-mails</Chip>
              <Chip tone="neutral" size="sm">{fmtNum(t.ocr_pages)} OCR pages</Chip>
              {t.keyword_items > 0 && <Chip tone="lavender" size="sm">{fmtNum(t.keyword_items)} keyword hits</Chip>}
            </div>
          </Card>

        </div>

        <div className="pp-stack">
          <Card title={showComplete ? 'OK vs problem items' : 'Processed vs remaining'} padding="md"
            subtitle={showComplete ? `${fmtNum(t.items)} items` : 'source data in this run'}>
            {showComplete
              ? <HatchBarPair left={{ label: 'OK', valueText: fmtNum(t.by_status.ok), amount: t.by_status.ok }} right={{ label: 'Problems', valueText: fmtNum(problems), amount: problems }} height={52} />
              : <HatchBarPair leftTone="cyan" left={{ label: 'Processed', valueText: fmtBytes(sum.bytesDone), amount: sum.bytesDone }}
                  right={{ label: 'Remaining', valueText: fmtBytes(remainingBytes), amount: remainingBytes }} rightTone="lavender" height={52} />}
          </Card>

          {evBars.length > 0 && (
            <Card variant="dark" padding="md" title="Items per evidence" action={<span className="pp-darkstat ui-tnum">{fmtNum(totalItems)}</span>}>
              <SegmentBars aria-label="Items per evidence source" data={evBars} height={140} max={barMax} yTicks={[0, barMax / 2, barMax]} formatValue={(v) => fmtNum(Math.round(v))}
                onColumnClick={(d) => { const e = s.evidence.find((x) => x.label === d.label); if (e) p.onIssues({ evidence_id: e.id }); }} />
            </Card>
          )}

          <Card title="Items by category" padding="md" subtitle={t.pending ? `${fmtNum(t.pending)} still to categorise` : `${fmtNum(t.files)} files`}>
            {cats.length === 0 ? <div className="ui-small ui-muted">Categories appear as items are processed.</div> : (
              <div className="pp-cats">
                {cats.map((c) => {
                  const I = iconFor(c.category);
                  return (
                    <ProgressLine key={c.category} value={c.count} max={catMax} tone="lavender" thickness={5}
                      label={<span className="pp-cat"><I size={14} aria-hidden="true" />{c.category}</span>}
                      valueText={<>{fmtNum(c.count)} <span className="ui-muted">· {fmtBytes(c.bytes)}</span></>} aria-label={`${c.category}: ${c.count} items`} />
                  );
                })}
              </div>
            )}
          </Card>
        </div>
      </div>

      <div className="pp-livegrid pp-livegrid--bottom">
        <Card title="Problem items" padding="md"
          subtitle={s.issues.length ? `Latest ${Math.min(6, s.issues.length)} of ${fmtNum(problems)} — recorded in the case, not skipped` : 'Encrypted, damaged, unsupported or failed items'}
          action={s.issues.length ? <Button variant="ghost" size="sm" onClick={() => p.onIssues({})}>View all</Button> : undefined}>
          {s.issues.length === 0 ? (
            <div className="pp-okline"><IconTile tone="lime" size={30}><Check size={16} strokeWidth={3} /></IconTile><span>No encrypted, damaged, unsupported or failed items so far.</span></div>
          ) : (
            <div className="pp-rows">
              {s.issues.slice(0, 6).map((i) => (
                <ListRow key={i.id} dense title={i.name} badge={<ItemStatusBadge status={i.status} />}
                  metrics={i.size != null ? [fmtBytes(i.size)] : undefined}
                  secondary={<span className="ui-mono pp-path" title={i.vpath}>{displayPath(i.vpath)}</span>}
                  warning={{ text: `${STATUS_LABEL[i.status] || i.status} · ${i.detail || 'no detail recorded'}`, tone: i.status === 'corrupt' || i.status === 'error' ? 'alert' : 'warn' }} />
              ))}
            </div>
          )}
        </Card>
        <LogMini lines={s.log.lines.slice(-16)} onMore={() => p.onLog(s.log.job_id)} />
      </div>
    </div>
  );
}
