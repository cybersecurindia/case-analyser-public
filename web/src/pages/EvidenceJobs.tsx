import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CircleCheck, CircleX, FolderInput, HardDrive, LoaderCircle, ShieldCheck, Ban, Clock, ScanText, TriangleAlert } from 'lucide-react';
import { api } from '../api/client';
import type { Job } from '../api/types';
import { fmtBytes, fmtDate, fmtDay, fmtDuration, fmtNum, pct } from '../lib/format';
import { qk, useCaseId, useJobs } from '../lib/hooks';
import { Empty, Progress, SkeletonRows, StatusBadge, useToast } from '../components/ui';

function AddEvidence() {
  const cid = useCaseId();
  const qc = useQueryClient();
  const toast = useToast();
  const [path, setPath] = useState('');
  const [label, setLabel] = useState('');
  const [custodian, setCustodian] = useState('');
  const [expand, setExpand] = useState(true);
  const [store, setStore] = useState(true);
  const [passwords, setPasswords] = useState('');
  const [maxDepth, setMaxDepth] = useState(12);
  const [advanced, setAdvanced] = useState(false);
  const [ocr, setOcr] = useState(true);
  const [ocrImages, setOcrImages] = useState(false);
  const [ocrLangs, setOcrLangs] = useState('eng+hin');
  const sys = useQuery({ queryKey: ['system'], queryFn: api.system, staleTime: 60_000, retry: false });
  const ocrInfo = sys.data?.ocr;
  const noEngine = !!ocrInfo && !ocrInfo.available;
  const m = useMutation({
    mutationFn: () => api.addEvidence(cid, {
      path: path.trim(), label: label.trim() || undefined, custodian: custodian.trim() || undefined,
      options: {
        expand_archives: expand, store_natives: store, max_depth: maxDepth, passwords: passwords.split('\n').map((s) => s.trim()).filter(Boolean),
        ocr, ocr_images: ocrImages, ocr_langs: ocrLangs.trim() || 'eng+hin',
      },
    }),
    onSuccess: (r) => {
      toast('success', 'Ingest started', `Evidence #${r.evidence_id} · job #${r.job_id}`);
      setPath(''); setLabel(''); setCustodian('');
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') });
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'detail') });
    },
  });
  return (
    <div className="card">
      <div className="card-h"><FolderInput size={15} /> Add evidence <span className="sub">pre-extracted logical folder</span></div>
      <form className="card-b col" style={{ gap: 12 }} onSubmit={(e) => { e.preventDefault(); if (path.trim()) m.mutate(); }}>
        <label className="field">Source folder path *
          <input className="input mono" value={path} onChange={(e) => setPath(e.target.value)} placeholder="D:\Exports\Suspect-Laptop   or   /mnt/evidence/phone_logical" required />
        </label>
        <div className="row" style={{ gap: 12 }}>
          <label className="field grow">Label<input className="input" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. Laptop export HALE-LT01" /></label>
          <label className="field grow">Custodian<input className="input" value={custodian} onChange={(e) => setCustodian(e.target.value)} placeholder="Person the data belongs to" /></label>
        </div>
        <div className="col" style={{ gap: 8, padding: 12, background: 'var(--panel-2)', border: '1px solid var(--border)', borderRadius: 8 }}>
          <label className="check"><input type="checkbox" checked={expand} onChange={(e) => setExpand(e.target.checked)} />
            <span><b>Expand archives & containers</b> <span className="muted small">— zip, 7z, rar, tar/gz, mbox, pst, emails with attachments, embedded Office objects (recursive)</span></span></label>
          <div className="seg" style={{ alignSelf: 'flex-start', marginTop: 4 }}>
            <button type="button" className={store ? 'on' : ''} onClick={() => setStore(true)}><ShieldCheck size={13} /> Self-contained (copy natives)</button>
            <button type="button" className={!store ? 'on' : ''} onClick={() => setStore(false)}>Index only</button>
          </div>
          <div className="faint small">{store ? 'Every native is copied into the case store (hash-verified). The case keeps working when the source drive is disconnected.' : 'Only text and metadata are indexed; previews and exports need the source folder to be available.'}</div>
          <label className="check"><input type="checkbox" checked={ocr} onChange={(e) => setOcr(e.target.checked)} />
            <span><b><ScanText size={13} style={{ verticalAlign: -2 }} /> OCR scanned PDFs</b> <span className="muted small">— recognise text in image-only PDF pages and fax/TIFF scans so keyword search can see it</span></span></label>
          <label className="check"><input type="checkbox" checked={ocrImages} onChange={(e) => setOcrImages(e.target.checked)} />
            <span><b>OCR pictures</b> <span className="muted small">— screenshots and photographed documents (slower; photos without text are skipped)</span></span></label>
          {(ocr || ocrImages) && (
            <div className="row" style={{ gap: 8, alignItems: 'center' }}>
              <label className="field" style={{ width: 220 }}>OCR languages
                <input className="input mono" value={ocrLangs} onChange={(e) => setOcrLangs(e.target.value)} placeholder="eng+hin" title="Tesseract language packs joined with +, e.g. eng+hin+urd" />
              </label>
              {ocrInfo?.available && <span className="faint small" style={{ marginTop: 16 }}>
                Engine: <b className="muted">{ocrInfo.engines[0].name} {ocrInfo.engines[0].version}</b> · installed: {ocrInfo.languages.join(', ')}
              </span>}
            </div>
          )}
          {(ocr || ocrImages) && (noEngine || ocrInfo?.hint) && (
            <div className="small" style={{ color: noEngine ? 'var(--warn)' : 'var(--text-3)' }}>
              <TriangleAlert size={13} style={{ verticalAlign: -2 }} /> {ocrInfo?.hint || 'No OCR engine installed — scanned documents will not be searchable.'}
            </div>
          )}
          <button type="button" className="btn ghost sm" style={{ alignSelf: 'flex-start' }} onClick={() => setAdvanced(!advanced)}>{advanced ? 'Hide' : 'Show'} advanced options</button>
          {advanced && (
            <div className="row" style={{ alignItems: 'flex-start', gap: 12 }}>
              <label className="field grow">Passwords to try (one per line)
                <textarea className="textarea" rows={3} value={passwords} onChange={(e) => setPasswords(e.target.value)} placeholder={'infected\nCase2291!'} />
              </label>
              <label className="field" style={{ width: 140 }}>Max nesting depth
                <input className="input" type="number" min={1} max={64} value={maxDepth} onChange={(e) => setMaxDepth(Number(e.target.value) || 12)} />
              </label>
            </div>
          )}
        </div>
        <div className="row"><div style={{ flex: 1 }} /><button className="btn primary" type="submit" disabled={!path.trim() || m.isPending}>{m.isPending ? 'Starting…' : 'Start ingest'}</button></div>
      </form>
    </div>
  );
}

const JOB_ICON = (j: Job) => j.status === 'done' ? <CircleCheck size={16} color="var(--good)" /> : j.status === 'failed' ? <CircleX size={16} color="var(--bad)" /> : j.status === 'cancelled' ? <Ban size={16} color="var(--text-3)" /> : j.status === 'queued' ? <Clock size={16} color="var(--text-3)" /> : <LoaderCircle size={16} className="spin" color="var(--accent)" />;
const PHASES = ['scan', 'process', 'finalise', 'done'];

function JobCard({ j }: { j: Job }) {
  const cid = useCaseId();
  const qc = useQueryClient();
  const cancel = useMutation({ mutationFn: () => api.cancelJob(cid, j.id), onSuccess: () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') }) });
  const active = j.status === 'running' || j.status === 'queued';
  return (
    <div className="card" style={{ padding: 12, borderColor: active ? 'color-mix(in srgb, var(--accent) 50%, var(--border))' : undefined }}>
      <div className="row">
        {JOB_ICON(j)}
        <b style={{ textTransform: 'capitalize' }}>{j.kind}</b><span className="faint">#{j.id}</span>
        <StatusBadge status={j.status} />
        <span className="faint small" style={{ marginLeft: 'auto' }}>{fmtDate(j.started_at)} · {fmtDuration(j.started_at, j.finished_at)}</span>
        {active && <button className="btn sm danger" onClick={() => cancel.mutate()}>Cancel</button>}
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

export default function EvidenceJobs() {
  const cid = useCaseId();
  const qc = useQueryClient();
  const toast = useToast();
  const { data: cs, isLoading } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid), refetchInterval: 5000 });
  const jobs = useJobs();
  const verify = useMutation({ mutationFn: () => api.verify(cid), onSuccess: () => { toast('info', 'Integrity verification started', 'Every stored native is being re-hashed.'); qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') }); } });
  return (
    <div className="page">
      <div className="page-h"><h1>Evidence & jobs</h1><span className="sub">Add source folders, follow processing, verify integrity.</span>
        <div style={{ flex: 1 }} /><button className="btn" onClick={() => verify.mutate()} disabled={!cs?.evidence.length}><ShieldCheck size={14} /> Verify case integrity</button></div>
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1.15fr) minmax(0, 1fr)', gap: 14, alignItems: 'start' }}>
        <div className="col" style={{ gap: 14 }}>
          <AddEvidence />
          <div className="card">
            <div className="card-h"><HardDrive size={15} /> Evidence <span className="sub">{cs?.evidence.length ?? 0} sources</span></div>
            <div className="card-b" style={{ padding: 0, marginTop: 8, overflowX: 'auto' }}>
              {isLoading ? <SkeletonRows n={3} /> : !cs?.evidence.length ? <Empty title="No evidence yet">Add a folder above to start building the case.</Empty> : (
                <table className="tbl">
                  <thead><tr><th>#</th><th>Label / source</th><th>Custodian</th><th>Status</th><th className="num">Items</th><th className="num">Size</th><th>Added</th></tr></thead>
                  <tbody>{cs.evidence.map((e) => (
                    <tr key={e.id}>
                      <td className="faint">{e.id}</td>
                      <td><div style={{ fontWeight: 600 }}>{e.label}</div><div className="mono faint tiny ellipsis" style={{ maxWidth: 240 }} title={e.source_root}>{e.source_root}</div>
                        {e.manifest_sha256 && <div className="mono faint tiny" title={`Manifest SHA-256 ${e.manifest_sha256}`}>manifest {e.manifest_sha256.slice(0, 16)}…</div>}</td>
                      <td>{e.custodian || '—'}</td><td><StatusBadge status={e.status} /></td>
                      <td className="num">{fmtNum(e.item_count)}</td><td className="num" style={{ whiteSpace: 'nowrap' }}>{fmtBytes(e.total_bytes)}</td><td className="small" style={{ whiteSpace: 'nowrap' }} title={fmtDate(e.added_at)}>{fmtDay(e.added_at)}</td>
                    </tr>
                  ))}</tbody>
                </table>
              )}
            </div>
          </div>
        </div>
        <div className="col" style={{ gap: 10 }}>
          <div className="section-title">Jobs</div>
          {jobs.isLoading ? <SkeletonRows n={4} /> : !jobs.data?.length ? <div className="card"><Empty title="No jobs yet">Ingest, keyword, verify and export jobs appear here with live progress.</Empty></div> : jobs.data.map((j) => <JobCard key={j.id} j={j} />)}
        </div>
      </div>
    </div>
  );
}
