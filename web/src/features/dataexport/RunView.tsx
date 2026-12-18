// Progress of a running data export (files / bytes / rate / ETA / current file, cancel, resume after a failure) and
// the result screen (open folder via the desktop bridge, manifest + summary PDF, skipped and failed files).
import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CircleCheck, Copy, FileText, FolderOpen, OctagonX, Play, Plus, TriangleAlert, X } from 'lucide-react';
import { Badge, Button, Dialog, ProgressLine } from '../../ui';
import { qk } from '../../lib/hooks';
import { bridge, joinPath, useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtNum } from '../../lib/format';
import { copyText } from '../../lib/clipboard';
import { toast } from '../../components/ui';
import { dxApi, type DxJob } from './api';
import { STATUS_LABEL } from './steps/ReviewStep';

const ACTIVE = (st: string) => st === 'queued' || st === 'running' || st === 'cancelling' || st === 'pending';

export function fmtEta(s: number | null): string {
  if (s == null || !Number.isFinite(s) || s < 0) return '—';
  if (s < 60) return `${Math.max(1, Math.round(s))} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}

/** Write rate (bytes/s) and ETA from successive progress samples when the server does not report them. */
function useRate(j: DxJob | undefined): { rate: number | null; eta: number | null } {
  const samples = useRef<{ t: number; b: number; id: string }[]>([]);
  const [v, setV] = useState<{ rate: number | null; eta: number | null }>({ rate: null, eta: null });
  useEffect(() => {
    if (!j) return;
    const id = String(j.id);
    const now = Date.now();
    let xs = samples.current.filter((x) => x.id === id && now - x.t < 8000);
    if (!xs.length || xs[xs.length - 1].b !== j.bytes_done) xs = [...xs, { t: now, b: j.bytes_done, id }];
    samples.current = xs;
    let rate = j.rate_bps;
    if (rate == null && xs.length >= 2) {
      const a = xs[0]; const b = xs[xs.length - 1];
      if (b.t > a.t) rate = ((b.b - a.b) * 1000) / (b.t - a.t);
    }
    if (rate == null && j.started_at && j.bytes_done) {
      const el = (now - Date.parse(j.started_at)) / 1000;
      if (el > 0) rate = j.bytes_done / el;
    }
    const eta = j.eta_s ?? (rate && rate > 0 && j.bytes_total ? Math.max(0, (j.bytes_total - j.bytes_done) / rate) : null);
    setV({ rate: rate ?? null, eta });
  }, [j]);
  return v;
}

export function useDxJob(cid: string, id: number | string | null) {
  return useQuery({
    queryKey: qk.sub(cid, 'dx-job', id),
    queryFn: () => dxApi.job(cid, id!),
    enabled: id != null,
    refetchInterval: (q) => (q.state.data && !ACTIVE(q.state.data.status) ? false : 700),
    staleTime: 0,
    retry: 1,
  });
}

/** Absolute path of a file reported by the job: absolute as given, else relative to the export folder. */
const inDest = (j: DxJob, p: string | null) => (!p ? null : /^([A-Za-z]:[\\/]|\/|\\\\)/.test(p) || !j.dest ? p : joinPath(j.dest, p));

function PathLine({ label, path, testid }: { label: string; path: string | null; testid?: string }) {
  const { api: desk } = useDesktop();
  if (!path) return null;
  return (
    <div className="dx-pathline" data-testid={testid}>
      <span className="dx-pathline__l">{label}</span>
      <span className="ui-mono dx-pathline__p" title={path}>{path}</span>
      <span className="dx-pathline__a">
        {desk?.open_external && /\.(pdf|csv|xlsx|json|txt|html)$/i.test(path) && (
          <Button size="sm" variant="ghost" leadingIcon={<FileText size={13} />} onClick={() => { desk.open_external!(path).then((ok) => { if (!ok) toast('error', 'Could not open the file'); }); }}>Open</Button>
        )}
        <Button size="sm" variant="ghost" leadingIcon={<Copy size={13} />} aria-label={`Copy ${label.toLowerCase()} path`} onClick={async () => { if (await copyText(path)) toast('info', 'Path copied'); }}>Copy</Button>
      </span>
    </div>
  );
}

export function RunView({ cid, jobId, onResumed, onNew, onClose }: { cid: string; jobId: number | string; onResumed: (id: number | string) => void; onNew: () => void; onClose: () => void }) {
  const qc = useQueryClient();
  const { api: desk } = useDesktop();
  const q = useDxJob(cid, jobId);
  const j = q.data;
  const { rate, eta } = useRate(j);
  const [ask, setAsk] = useState(false);
  const [pwdAsk, setPwdAsk] = useState(false);
  const [pwd, setPwd] = useState('');
  const cancel = useMutation({
    mutationFn: () => dxApi.cancel(cid, jobId),
    onSuccess: () => { setAsk(false); qc.invalidateQueries({ queryKey: qk.sub(cid, 'dx-job', jobId) }); toast('info', 'Cancelling the export', 'Files already written stay in place; you can resume later.'); },
    onError: (e) => toast('error', 'Could not cancel', (e as Error).message),
  });
  const resume = useMutation({
    mutationFn: () => dxApi.resume(cid, jobId, pwd || undefined),
    onSuccess: (r) => { const id = r?.job_id ?? jobId; setPwdAsk(false); setPwd(''); onResumed(id); qc.invalidateQueries({ queryKey: qk.sub(cid, 'dx-job', id) }); },
    onError: (e) => toast('error', 'Could not resume', (e as Error).message),
  });
  useEffect(() => { if (j && !ACTIVE(j.status)) qc.invalidateQueries({ queryKey: qk.sub(cid, 'dx-history') }); }, [j?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  if (q.isError && !j) return (
    <div className="dx-run"><p className="dx-err" role="alert"><TriangleAlert size={14} aria-hidden /> The export job could not be read: {(q.error as Error).message}</p>
      <div className="dx-row"><Button variant="secondary" onClick={onClose}>Back to the wizard</Button></div></div>
  );
  if (!j) return <div className="dx-run" aria-busy><p className="dx-faint">Starting…</p></div>;

  const active = ACTIVE(j.status);
  const byFiles = j.files_total > 0;
  const value = j.bytes_total > 0 ? j.bytes_done : j.files_done;
  const max = j.bytes_total > 0 ? j.bytes_total : Math.max(1, j.files_total);
  const pctv = Math.min(100, Math.round((value / max) * 1000) / 10);

  if (active) {
    return (
      <div className="dx-run" data-testid="dx-progress">
        <h2 tabIndex={-1} className="dx-step__title">Exporting… <span className="dx-faint ui-tnum">{pctv}%</span></h2>
        <ProgressLine value={value} max={max} valueText={null} thickness={8} aria-label="Export progress" tone="lavender" />
        <div className="dx-stats" aria-live="polite">
          <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtNum(j.files_done)}{byFiles ? <span className="dx-faint"> / {fmtNum(j.files_total)}</span> : null}</span><span className="dx-stat__l">files</span></div>
          <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtBytes(j.bytes_done)}{j.bytes_total ? <span className="dx-faint"> / {fmtBytes(j.bytes_total)}</span> : null}</span><span className="dx-stat__l">written</span></div>
          <div className="dx-stat"><span className="dx-stat__v ui-tnum">{rate != null ? `${fmtBytes(rate)}/s` : '—'}</span><span className="dx-stat__l">rate</span></div>
          <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtEta(eta)}</span><span className="dx-stat__l">remaining</span></div>
        </div>
        <p className="dx-current"><span className="dx-faint">{j.phase ? `${j.phase} · ` : ''}{j.status === 'cancelling' ? 'cancelling…' : 'current'}</span> <span className="ui-mono" title={j.current ?? ''}>{j.current || j.message || '…'}</span></p>
        <div className="dx-row">
          <Button variant="danger" leadingIcon={<OctagonX size={15} />} onClick={() => setAsk(true)} disabled={j.status === 'cancelling'} data-testid="dx-cancel">Cancel export</Button>
          <span className="dx-faint">You can leave this page — the export keeps running and shows up under History.</span>
        </div>
        <Dialog open={ask} onClose={() => setAsk(false)} size="sm" title="Cancel the export?"
          description="Files already written stay in the destination, with a state file. Resume continues where it stopped; nothing is written twice."
          footer={<><Button variant="ghost" onClick={() => setAsk(false)}>Keep exporting</Button><Button variant="danger" loading={cancel.isPending} onClick={() => cancel.mutate()}>Cancel export</Button></>}>
          <span />
        </Dialog>
      </div>
    );
  }

  const ok = j.status === 'done';
  const manifest = inDest(j, j.manifest);
  const pdf = inDest(j, j.summary_pdf);
  const cats = j.counts.filter((c) => c.files);
  return (
    <div className="dx-run" data-testid="dx-result">
      {ok ? (
        <h2 className="dx-step__title dx-ok"><CircleCheck size={20} aria-hidden /> Export finished</h2>
      ) : (
        <h2 className="dx-step__title dx-bad"><TriangleAlert size={20} aria-hidden /> Export {j.status === 'cancelled' ? 'cancelled' : 'failed'}</h2>
      )}
      {j.title && <p className="dx-faint">{j.title}</p>}
      {!ok && (j.error || j.message) && <p className="dx-err" role="alert">{j.error || j.message}</p>}
      {ok && j.mismatched ? <p className="dx-err" role="alert"><TriangleAlert size={14} aria-hidden /> {fmtNum(j.mismatched)} written file(s) do not match the case hash — see the manifest (“verified” column) and export_log.txt.</p> : null}
      {j.failed_count > 0 && <p className="dx-err" role="alert"><TriangleAlert size={14} aria-hidden /> {fmtNum(j.failed_count)} file(s) could not be written — listed in the manifest and export_log.txt.</p>}
      <Dialog open={pwdAsk} onClose={() => setPwdAsk(false)} size="sm" title="ZIP password"
        description="This export is AES-encrypted. Enter the same password to continue writing it; it is not stored."
        footer={<><Button variant="ghost" onClick={() => setPwdAsk(false)}>Cancel</Button><Button variant="primary" disabled={!pwd} loading={resume.isPending} onClick={() => resume.mutate()}>Resume</Button></>}>
        <input className="xs-input" type="password" autoComplete="off" aria-label="ZIP password" value={pwd} onChange={(e) => setPwd(e.target.value)} />
      </Dialog>
      <div className="dx-stats">
        <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtNum(j.exported || j.files_done)}</span><span className="dx-stat__l">files exported</span></div>
        <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtBytes(j.bytes_done)}</span><span className="dx-stat__l">written</span></div>
        <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtNum(j.manifest_only)}</span><span className="dx-stat__l">manifest only</span></div>
        <div className="dx-stat"><span className="dx-stat__v ui-tnum">{fmtNum(j.skipped_total || j.skipped.reduce((n, s) => n + s.count, 0))}</span><span className="dx-stat__l">skipped</span></div>
        {j.verified != null && <div className={`dx-stat${j.mismatched ? ' is-bad' : ''}`}><span className="dx-stat__v ui-tnum">{fmtNum(j.verified)}</span><span className="dx-stat__l">{j.mismatched ? `hash verified · ${fmtNum(j.mismatched)} mismatched` : 'hash verified'}</span></div>}
      </div>
      <div className="dx-paths">
        <PathLine label="Export folder" path={j.dest} testid="dx-dest-path" />
        <PathLine label="Manifest" path={manifest} testid="dx-manifest-path" />
        <PathLine label="Summary PDF" path={pdf} testid="dx-pdf-path" />
        {j.manifest_sha256 && <PathLine label="Manifest SHA-256" path={j.manifest_sha256} />}
      </div>
      {cats.length > 0 && (
        <details className="dx-details"><summary>Per category ({fmtNum(cats.length)})</summary>
          <ul className="dx-chips">{cats.map((c, i) => <li key={i}><Badge size="sm" tone="neutral" variant="soft" caps={false}>{c.group ? `${c.group} › ` : ''}{c.category} · {fmtNum(c.files)}{c.status !== 'export' ? ` ${STATUS_LABEL[c.status] ?? c.status}` : ''}</Badge></li>)}</ul>
        </details>
      )}
      {j.skipped.length > 0 && (
        <details className="dx-details" open={!ok}><summary>Skipped ({fmtNum(j.skipped.reduce((n, s) => n + s.count, 0))})</summary>
          <ul className="dx-reasons">{j.skipped.map((x) => <li key={x.reason}><span className="ui-tnum">{fmtNum(x.count)}</span> {x.reason}{x.examples?.map((e) => <span key={e} className="dx-faint ui-mono dx-ex">{e}</span>)}</li>)}</ul>
        </details>
      )}
      {j.failed_files.length > 0 && (
        <details className="dx-details" open><summary>Not written ({fmtNum(j.failed_files.length)})</summary>
          <ul className="dx-reasons">{j.failed_files.slice(0, 200).map((f, i) => <li key={i}><span className="ui-mono">{f.path}</span> <span className="dx-faint">{f.reason}</span></li>)}</ul>
        </details>
      )}
      <div className="dx-row">
        {!ok && j.resumable && <Button variant="primary" leadingIcon={<Play size={15} />} loading={resume.isPending} onClick={() => (j.encrypted ? setPwdAsk(true) : resume.mutate())} data-testid="dx-resume">Resume export</Button>}
        {desk && j.dest && <Button variant={ok ? 'primary' : 'secondary'} leadingIcon={<FolderOpen size={15} />} onClick={() => { bridge()?.reveal(j.dest!).catch(() => toast('error', 'Could not open the folder')); }}>Open folder</Button>}
        <Button variant="secondary" leadingIcon={<Plus size={15} />} onClick={onNew}>New export</Button>
        <Button variant="ghost" leadingIcon={<X size={15} />} onClick={onClose}>Close</Button>
      </div>
    </div>
  );
}
