// Evidence (read-only in Case Examiner): sources, status, manifest hashes and background jobs.
// Evidence is added and processed in Case Processor.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Ban, Boxes, CircleCheck, CircleX, Clock, Copy, Download, HardDrive, LoaderCircle, Lock, Save, ShieldCheck } from 'lucide-react';
import { api } from '../api/client';
import type { Evidence, Job } from '../api/types';
import { fmtBytes, fmtDate, fmtDay, fmtDuration, fmtNum, pct } from '../lib/format';
import { qk, useCaseId, useJobs } from '../lib/hooks';
import { useDesktop } from '../lib/desktop';
import { saveExportFile } from '../lib/files';
import { copyText } from '../lib/clipboard';
import { useContextMenu } from '../components/Menu';
import { Empty, Progress, SkeletonRows, StatusBadge, useToast } from '../components/ui';
import { copyItem } from '../examine/itemMenu';
import { useShell } from '../examine/shell';

const JOB_ICON = (j: Job) => j.status === 'done' ? <CircleCheck size={16} color="var(--good)" /> : j.status === 'failed' ? <CircleX size={16} color="var(--bad)" /> : j.status === 'cancelled' ? <Ban size={16} color="var(--text-3)" /> : j.status === 'queued' ? <Clock size={16} color="var(--text-3)" /> : <LoaderCircle size={16} className="spin" color="var(--accent)" />;
const PHASES = ['scan', 'process', 'finalise', 'done'];

function JobCard({ j, casePath }: { j: Job; casePath?: string | null }) {
  const cid = useCaseId();
  const qc = useQueryClient();
  const { api: desk } = useDesktop();
  const cancel = useMutation({ mutationFn: () => api.cancelJob(cid, j.id), onSuccess: () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') }) });
  const active = j.status === 'running' || j.status === 'queued';
  const file = j.kind === 'export' && j.status === 'done' ? String(j.result?.file || '').split(/[\\/]/).pop() : '';
  return (
    <div className="card" style={{ padding: 12, borderColor: active ? 'color-mix(in srgb, var(--accent) 50%, var(--border))' : undefined }}>
      <div className="row">
        {JOB_ICON(j)}
        <b style={{ textTransform: 'capitalize' }}>{j.kind}</b><span className="faint">#{j.id}</span>
        <StatusBadge status={j.status} />
        <span className="faint small" style={{ marginLeft: 'auto' }}>{fmtDate(j.started_at)} · {fmtDuration(j.started_at, j.finished_at)}</span>
        {active && j.kind !== 'ingest' && <button className="btn sm danger" onClick={() => cancel.mutate()}>Cancel</button>}
        {file && <button className="btn sm" onClick={() => saveExportFile(cid, casePath, file)}>{desk ? <Save size={12} /> : <Download size={12} />} {desk ? 'Save…' : 'Download'}</button>}
      </div>
      {j.kind === 'ingest' && active && (
        <div className="row small" style={{ gap: 6, margin: '10px 0 6px' }}>
          {PHASES.map((p, i) => {
            const cur = PHASES.indexOf(j.phase || '');
            return <span key={p} className={`badge ${i < cur ? 'good' : i === cur ? 'info' : ''}`}>{i + 1}. {p}</span>;
          })}
        </div>
      )}
      {active && <div style={{ marginTop: 8 }}><Progress value={pct(j.done, j.total)} indeterminate={!j.total} /></div>}
      <div className="row small muted" style={{ marginTop: 6 }}>
        <span className="ellipsis grow">{j.message || (active ? 'Working…' : '')}</span>
        {j.total > 0 && <span>{fmtNum(j.done)} / {fmtNum(j.total)}{active ? ` · ${Math.round(pct(j.done, j.total))}%` : ''}</span>}
      </div>
      {!active && j.result && Object.keys(j.result).length > 0 && (
        <div className="row tiny faint" style={{ marginTop: 4, flexWrap: 'wrap', gap: 10 }}>
          {Object.entries(j.result).filter(([k, v]) => typeof v !== 'object' && ['items', 'errors', 'duplicates', 'bytes', 'hits', 'count', 'file', 'checked', 'ok', 'keyword_hits', 'seconds'].includes(k)).map(([k, v]) => <span key={k}>{k}: <b className="muted">{k.includes('bytes') ? fmtBytes(Number(v)) : String(v)}</b></span>)}
        </div>
      )}
    </div>
  );
}

function EvidenceRow({ e }: { e: Evidence }) {
  const ctx = useContextMenu();
  const toast = useToast();
  return (
    <tr onContextMenu={(ev) => ctx(ev, [
      copyItem('Copy source path', () => e.source_root),
      copyItem('Copy manifest SHA-256', () => e.manifest_sha256),
      copyItem('Copy label', () => e.label),
    ])}>
      <td className="faint">{e.id}</td>
      <td>
        <div style={{ fontWeight: 600 }}>{e.label}</div>
        <div className="mono faint tiny ellipsis selectable" style={{ maxWidth: 240 }} title={e.source_root}>{e.source_root}</div>
      </td>
      <td>{e.custodian || '—'}</td>
      <td><StatusBadge status={e.status} /></td>
      <td className="num">{fmtNum(e.item_count)}</td>
      <td className="num" style={{ whiteSpace: 'nowrap' }}>{fmtBytes(e.total_bytes)}</td>
      <td className="small" style={{ whiteSpace: 'nowrap' }} title={fmtDate(e.added_at)}>{fmtDay(e.added_at)}</td>
      <td>
        {e.manifest_sha256 ? (
          <span className="mono tiny hash selectable" title="Manifest SHA-256 (hash of the per-file manifest written at ingest) — click to copy"
            onClick={async () => { if (await copyText(e.manifest_sha256!)) toast('info', 'Manifest SHA-256 copied'); }}>
            {e.manifest_sha256.slice(0, 16)}…{e.manifest_sha256.slice(-8)} <Copy size={10} style={{ verticalAlign: -1, opacity: .5 }} />
          </span>
        ) : <span className="faint">—</span>}
      </td>
    </tr>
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
  return (
    <div className="page">
      <div className="page-h">
        <h1>Evidence</h1>
        <span className="badge"><Lock size={11} /> read-only</span>
        <span className="sub">Sources in this case. Evidence is added and processed in Case Processor.</span>
        <div style={{ flex: 1 }} />
        <button className="btn" onClick={() => verify.mutate()} disabled={!ev.length}><ShieldCheck size={14} /> Verify case integrity</button>
        <button className="btn primary" onClick={() => shell.openProcessor(cs?.path)}><Boxes size={14} /> Add evidence in Case Processor</button>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 2.2fr) minmax(300px, 1fr)', gap: 14, alignItems: 'start' }}>
        <div className="card">
          <div className="card-h"><HardDrive size={15} /> Evidence sources <span className="sub">{ev.length} source{ev.length === 1 ? '' : 's'} · {fmtNum(ev.reduce((s, e) => s + e.item_count, 0))} items · {fmtBytes(ev.reduce((s, e) => s + e.total_bytes, 0))}</span></div>
          <div className="card-b" style={{ padding: 0, marginTop: 8, overflowX: 'auto' }}>
            {isLoading ? <SkeletonRows n={3} /> : !ev.length ? (
              <Empty title="No evidence yet" action={<button className="btn primary" onClick={() => shell.openProcessor(cs?.path)}><Boxes size={14} /> Add evidence in Case Processor</button>}>
                Case Examiner opens cases read-only. Use Case Processor to add evidence folders and run processing; press F5 here to refresh.
              </Empty>
            ) : (
              <table className="tbl">
                <thead><tr><th>#</th><th>Label / source</th><th>Custodian</th><th>Status</th><th className="num">Items</th><th className="num">Size</th><th>Added</th><th>Manifest SHA-256</th></tr></thead>
                <tbody>{ev.map((e) => <EvidenceRow key={e.id} e={e} />)}</tbody>
              </table>
            )}
          </div>
        </div>
        <div className="col" style={{ gap: 10 }}>
          <div className="section-title">Background jobs</div>
          {jobs.isLoading ? <SkeletonRows n={4} /> : !jobs.data?.length ? <div className="card"><Empty title="No jobs yet">Keyword, verify and export jobs appear here with live progress.</Empty></div> : jobs.data.map((j) => <JobCard key={j.id} j={j} casePath={cs?.path} />)}
        </div>
      </div>
    </div>
  );
}
