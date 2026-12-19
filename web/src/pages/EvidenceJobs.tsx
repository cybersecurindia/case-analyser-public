// Evidence (read-only in Case Examiner): sources, status, manifest hashes and background jobs.
// Evidence is added and processed in Case Processor.
import { useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Boxes, ClipboardList, Download, FileOutput, HardDrive, KeyRound, Lock, Save, ShieldCheck } from 'lucide-react';
import { api } from '../api/client';
import type { Evidence, Job } from '../api/types';
import { fmtBytes, fmtDate, fmtDay, fmtDuration, fmtNum, pct, tzLabel } from '../lib/format';
import { qk, useCaseId, useJobs } from '../lib/hooks';
import { useDesktop } from '../lib/desktop';
import { saveExportFile } from '../lib/files';
import { copyText } from '../lib/clipboard';
import { useContextMenu } from '../components/Menu';
import { useToast } from '../components/ui';
import { copyItem } from '../examine/itemMenu';
import { useShell } from '../examine/shell';
import {
  Avatar, Badge, Button, Card, EmptyState, ListRow, Skeleton, SkeletonGroup, StatNumber, StripedProgress, TaskTree,
  type StatusTone, type TaskStatus,
} from '../ui';
import { HashText, Page, PageHead } from './screenKit';
import './EvidenceJobs.css';
import { ImageEvidenceCard } from '../features/images';
import { useNavigate } from 'react-router-dom';
import { FolderDown } from 'lucide-react';
import { dataExportHref } from '../features/dataexport';
import { ExhibitDialog } from '../features/exhibit';

const STATUS_TONE: Record<string, StatusTone> = {
  ok: 'success', done: 'success', ready: 'success', processed: 'success',
  running: 'info', processing: 'info', queued: 'neutral', pending: 'neutral',
  failed: 'alert', error: 'alert', cancelled: 'neutral', partial: 'warn',
};
const tone = (s: string | null | undefined): StatusTone => STATUS_TONE[s || ''] ?? 'neutral';
const PHASES = ['scan', 'process', 'finalise'] as const;
const PHASE_LABEL: Record<string, string> = { scan: 'Scan', process: 'Process', finalise: 'Finalise' };

/** Seconds → "2h 15m" / "4m 03s" / "1.3s". */
function secs(s: unknown): string | undefined {
  const n = Number(s);
  if (!isFinite(n) || n < 0) return undefined;
  if (n < 0.01) return '<0.01s';
  if (n < 10) return `${n.toFixed(n < 1 ? 2 : 1)}s`;
  if (n < 60) return `${Math.round(n)}s`;
  const m = Math.floor(n / 60), h = Math.floor(m / 60);
  return h ? `${h}h ${String(m % 60).padStart(2, '0')}m` : `${m}m ${String(Math.round(n % 60)).padStart(2, '0')}s`;
}
const active = (j: Job) => j.status === 'running' || j.status === 'queued';
const RESULT_KEYS = ['items', 'errors', 'duplicates', 'bytes', 'hits', 'count', 'checked', 'ok', 'failed', 'keyword_hits', 'seconds'];

/** Ingest jobs as a phase tree (Scan → Process → Finalise) with the durations recorded by the job. */
function IngestTree({ jobs, evidence }: { jobs: Job[]; evidence: Evidence[] }) {
  const groups = jobs.map((j) => {
    const evId = Number((j.params as { evidence_id?: number } | null)?.evidence_id ?? (j.result as { evidence_id?: number } | null)?.evidence_id);
    const ev = evidence.find((e) => e.id === evId);
    const phases = (j.result?.phases ?? {}) as Record<string, number>;
    const cur = PHASES.indexOf((j.phase || '') as (typeof PHASES)[number]);
    const failed = j.status === 'failed' || j.status === 'cancelled';
    return {
      id: String(j.id),
      title: <span className="evd-jobtitle">{ev?.label ?? `Evidence ${Number.isFinite(evId) ? evId : '?'}`} <span className="evd-jobid">ingest #{j.id}</span></span>,
      icon: <HardDrive size={15} />,
      iconTone: (j.status === 'done' ? 'lime' : failed ? 'red' : 'lavender') as 'lime' | 'red' | 'lavender',
      progress: active(j) ? (j.total ? pct(j.done, j.total) / 100 : 0) : undefined,
      duration: fmtDuration(j.started_at, j.finished_at),
      children: PHASES.map((p, i) => {
        let status: TaskStatus = 'pending';
        if (j.status === 'done' || phases[p] != null) status = 'done';
        else if (active(j) && i === cur) status = 'active';
        else if (failed && (i === cur || (cur < 0 && i === 0))) status = 'error';
        else if (active(j) && i < cur) status = 'done';
        const meta = p === 'process' && j.result?.items != null ? `${fmtNum(Number(j.result.items))} items${j.result.items_per_sec ? ` · ${Number(j.result.items_per_sec).toFixed(1)} items/s` : ''}`
          : p === 'finalise' && j.result?.duplicates != null ? `${fmtNum(Number(j.result.duplicates))} duplicates · ${fmtNum(Number(j.result.keyword_hits ?? 0))} keyword hits`
            : status === 'active' ? (j.message || 'Working…') : status === 'error' ? (j.message || j.status) : undefined;
        return { id: p, title: PHASE_LABEL[p], status, duration: secs(phases[p]), meta };
      }),
    };
  });
  return <TaskTree mode="status" groups={groups} className="evd-tree" />;
}

const JOB_ICON: Record<string, ReactNode> = { keywords: <KeyRound size={15} />, verify: <ShieldCheck size={15} />, export: <FileOutput size={15} /> };

function JobRow({ j, casePath }: { j: Job; casePath?: string | null }) {
  const cid = useCaseId();
  const qc = useQueryClient();
  const { api: desk } = useDesktop();
  const cancel = useMutation({ mutationFn: () => api.cancelJob(cid, j.id), onSuccess: () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') }) });
  const run = active(j);
  const file = j.kind === 'export' && j.status === 'done' ? String(j.result?.file || '').split(/[\\/]/).pop() : '';
  const result = !run && j.result ? Object.entries(j.result).filter(([k, v]) => typeof v !== 'object' && RESULT_KEYS.includes(k)) : [];
  return (
    <div className="evd-job">
      <ListRow dense
        leading={<span className={`evd-jobicon evd-jobicon--${tone(j.status)}`} aria-hidden="true">{JOB_ICON[j.kind] ?? <Boxes size={15} />}</span>}
        title={<span className="evd-jobkind">{j.kind}</span>}
        badge={<Badge size="sm" tone={tone(j.status)} variant={run ? 'soft' : 'solid'} dot={run}>{j.status}</Badge>}
        adornment={<span className="evd-jobid">#{j.id}</span>}
        metrics={[<span key="d" title={fmtDate(j.started_at)}>{fmtDuration(j.started_at, j.finished_at)}</span>,
          ...(j.total > 0 ? [<span key="n">{fmtNum(j.done)} / {fmtNum(j.total)}</span>] : [])]}
        secondary={j.message || (run ? 'Working…' : fmtDate(j.started_at))} />
      {run && <StripedProgress tone="lavender" height={10} animated label={`${j.kind} progress`} value={j.total ? pct(j.done, j.total) : undefined} valueText={j.total ? `${Math.round(pct(j.done, j.total))}%` : undefined} showValue={!!j.total} />}
      {(result.length > 0 || file || (run && j.kind !== 'ingest')) && (
        <div className="evd-job__foot">
          {result.map(([k, v]) => <span key={k} className="evd-kv">{k.replace(/_/g, ' ')} <b className="ui-tnum">{k.includes('bytes') ? fmtBytes(Number(v)) : k === 'seconds' ? secs(v) : typeof v === 'number' ? fmtNum(v) : String(v)}</b></span>)}
          <span className="xs-grow" />
          {run && j.kind !== 'ingest' && <Button size="sm" variant="danger" onClick={() => cancel.mutate()}>Cancel</Button>}
          {file && <Button size="sm" variant="secondary" leadingIcon={desk ? <Save /> : <Download />} onClick={() => saveExportFile(cid, casePath, file)}>{desk ? 'Save…' : 'Download'}</Button>}
        </div>
      )}
    </div>
  );
}

function EvidenceRow({ e, onDetails }: { e: Evidence; onDetails: (id: number) => void }) {
  const ctx = useContextMenu();
  const cid = useCaseId();
  const nav = useNavigate();
  const toast = useToast();
  const copyHash = async (v: string) => { if (await copyText(v)) toast('info', 'Manifest SHA-256 copied'); };
  return (
    <ListRow className="ev-row"
      onContextMenu={(ev) => ctx(ev, [
        copyItem('Copy source path', () => e.source_root),
        copyItem('Copy manifest SHA-256', () => e.manifest_sha256),
        copyItem('Copy label', () => e.label),
        { label: 'Export data…', icon: <FolderDown size={14} />, onClick: () => nav(dataExportHref(cid, { evidence_ids: [e.id] }, e.label)) },
        { label: 'Technical details…', icon: <ClipboardList size={14} />, onClick: () => onDetails(e.id) },
      ])}
      leading={e.custodian ? <Avatar name={e.custodian} size="md" /> : <span className="evd-drive" aria-hidden="true"><HardDrive size={18} /></span>}
      title={e.label}
      badge={<Badge size="sm" tone={tone(e.status)}>{e.status}</Badge>}
      adornment={<span className="evd-jobid">#{e.id}</span>}
      metrics={[<span key="i">{fmtNum(e.item_count)} items</span>, <span key="b">{fmtBytes(e.total_bytes)}</span>, <span key="a" title={fmtDate(e.added_at)}>{fmtDay(e.added_at)}</span>]}
      secondary={<span className="ui-mono evd-path" title={e.source_root}>{e.source_root}</span>}
      tertiary={<span className="evd-hashline">
        <span className="evd-custodian">{e.custodian || 'No custodian'}</span>
        <span className="evd-hashlabel ui-micro" title="SHA-256 of the per-file manifest written at ingest">Manifest SHA-256</span>
        {e.manifest_sha256 ? <HashText value={e.manifest_sha256} label="Copy manifest SHA-256" onCopy={copyHash} /> : <span className="xs-muted">—</span>}
      </span>} />
  );
}

export default function EvidenceJobs() {
  const cid = useCaseId();
  const qc = useQueryClient();
  const toast = useToast();
  const shell = useShell();
  const { data: cs, isLoading } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid), refetchInterval: 5000 });
  const jobs = useJobs();
  const verify = useMutation({ mutationFn: () => api.verify(cid), onSuccess: () => { toast('info', 'Integrity verification started', 'Every stored native is being re-hashed.'); qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') }); } });
  const ev = cs?.evidence || [];
  const ingest = (jobs.data || []).filter((j) => j.kind === 'ingest');
  const other = (jobs.data || []).filter((j) => j.kind !== 'ingest');
  const openProcessor = () => shell.openProcessor(cs?.path);
  const custodians = new Set(ev.map((e) => e.custodian).filter(Boolean)).size;
  const [exh, setExh] = useState<number | null>(null);

  return (
    <Page className="evd-page">
      <PageHead title="Evidence" badge={<Badge tone="neutral" variant="outline" icon={<Lock size={11} />}>Read-only</Badge>}
        subtitle="Sources in this case. Evidence is added and processed in Case Processor."
        actions={<>
          <Button variant="secondary" leadingIcon={<ClipboardList />} disabled={!ev.length} onClick={() => setExh(ev[0]?.id ?? null)}
            title="Technical details of each exhibit: device identity, image, volume layout, processing summary (PDF / Word / HTML)">Technical details…</Button>
          <Button variant="secondary" leadingIcon={<ShieldCheck />} disabled={!ev.length || verify.isPending} onClick={() => verify.mutate()}>Verify case integrity</Button>
          <Button variant="primary" leadingIcon={<Boxes />} onClick={openProcessor}>Add evidence in Case Processor</Button>
        </>} />

      <div className="evd-layout">
        <div className="xs-stack">
          <Card title="Evidence sources" action={!isLoading && ev.length ? (
            <div className="evd-totals">
              <StatNumber size="s" value={fmtNum(ev.length)} label="sources" labelPosition="right" />
              <StatNumber size="s" value={fmtNum(custodians)} label="custodians" labelPosition="right" />
              <StatNumber size="s" value={fmtNum(ev.reduce((s, e) => s + e.item_count, 0))} label="items ingested" labelPosition="right" />
              <StatNumber size="s" value={fmtBytes(ev.reduce((s, e) => s + e.total_bytes, 0))} labelPosition="right" />
            </div>) : undefined}>
            {isLoading ? <SkeletonGroup><Skeleton lines={6} /></SkeletonGroup> : !ev.length ? (
              <EmptyState icon={<HardDrive />} title="No evidence yet"
                description="Case Examiner opens cases read-only. Use Case Processor to add evidence folders and run processing; press F5 here to refresh."
                actions={<Button variant="primary" leadingIcon={<Boxes />} onClick={openProcessor}>Add evidence in Case Processor</Button>} />
            ) : (
              <div className="evd-rows">{ev.map((e) => <EvidenceRow key={e.id} e={e} onDetails={setExh} />)}</div>
            )}
          </Card>
          {ev.map((e) => <ImageEvidenceCard key={`img-${e.id}`} cid={cid} evidence={e} canVerify={!cs?.read_only} />)}
        </div>

        <div className="xs-stack">
          <Card title="Processing" subtitle="Ingest phases per evidence source, with recorded durations">
            {jobs.isLoading ? <SkeletonGroup><Skeleton lines={5} /></SkeletonGroup> : !ingest.length
              ? <EmptyState size="sm" title="No processing runs" description="Ingest runs from Case Processor appear here." />
              : <IngestTree jobs={ingest} evidence={ev} />}
          </Card>
          <Card title="Background jobs" subtitle={`Keyword, verify and export jobs with live progress · times in ${tzLabel()}`}>
            {jobs.isLoading ? <SkeletonGroup><Skeleton lines={4} /></SkeletonGroup> : !other.length
              ? <EmptyState size="sm" title="No jobs yet" description="Keyword, verify and export jobs appear here with live progress." />
              : <div className="evd-jobs">{other.map((j) => <JobRow key={j.id} j={j} casePath={cs?.path} />)}</div>}
          </Card>
        </div>
      </div>
      <ExhibitDialog cid={cid} open={exh != null} onClose={() => setExh(null)} initial={exh} evidence={ev.map((e) => ({ id: e.id, label: e.label }))} />
    </Page>
  );
}
