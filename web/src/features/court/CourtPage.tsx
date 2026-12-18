// Route /cases/:caseId/court — Court readiness (analyser/features/court.py): case integrity panel, Section 63 BSA
// certificate draft template (DOCX/PDF), validation-suite runner, validation documents.
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookOpen, CheckCircle2, Download, FileBadge, FileCheck2, FolderOpen, Play, RefreshCw, Save, ShieldAlert, ShieldCheck,
  TriangleAlert, ExternalLink,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, IconButton, Skeleton } from '../../ui';
import { api } from '../../api/client';
import { qk, useCaseId } from '../../lib/hooks';
import { bridge, joinPath, useDesktop } from '../../lib/desktop';
import { fmtBytes } from '../../lib/format';
import { useNotify, errMsg } from '../core/notify';
import { CopyButton, PageHeader } from '../extra/shared';
import { courtApi, type CheckStatus, type CourtFile, type IntegrityReport, type ValidationRun } from './api';
import { IntegrityBanner } from './IntegrityBanner';
import '../extra/extra.css';
import './court.css';

const TONE: Record<CheckStatus, 'success' | 'warn' | 'alert'> = { ok: 'success', warn: 'warn', fail: 'alert' };
const LABEL: Record<CheckStatus, string> = { ok: 'OK', warn: 'Attention', fail: 'FAILED' };
const CHECK_TITLE: Record<string, string> = {
  schema: 'Schema version', audit_chain: 'Audit log hash chain', cas: 'Stored natives (content store)',
  manifest: 'manifest.json vs pack files', evidence: 'Evidence source manifest hashes', published_anchor: 'Published chain head',
};
const SUITES = [
  { id: 'demo', label: 'Demo data set', hint: 'Ground truth: independent reference + reviewed baseline (≈ 30 s)' },
  { id: 'corpus', label: 'Format corpus', hint: '211 sample files, expected support level per file (≈ 1 min)' },
  { id: 'determinism', label: 'Repeatability', hint: 'Process the same data twice and compare (≈ 30 s)' },
  { id: 'integrity', label: 'Integrity', hint: 'Audit chain, native re-hash, tamper test' },
];

const fmtTime = (t?: number | null) => (t ? new Date(t * 1000).toISOString().replace('T', ' ').slice(0, 19) + ' UTC' : '—');

function useSaveFile() {
  const notify = useNotify();
  return async (cid: string, name: string) => {
    const url = courtApi.fileUrl(cid, name);
    const b = bridge();
    if (!b) {
      const a = document.createElement('a'); a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
      return;
    }
    try {
      const dst = await b.save_file(name);
      if (!dst) return;
      if (!(await b.copy_file(url, dst))) throw new Error('The file could not be copied.');
      notify({ title: 'Saved', description: dst, tone: 'success', action: { label: 'Show in folder', onClick: () => { b.reveal(dst).catch(() => {}); } } });
    } catch (e) { notify({ title: 'Save failed', description: errMsg(e), tone: 'alert' }); }
  };
}

function FileRow({ cid, f, casePath }: { cid: string; f: { file: string; sha256: string; bytes?: number }; casePath?: string | null }) {
  const save = useSaveFile();
  const { status } = useDesktop();
  const desktop = status === 'desktop';
  const ext = f.file.split('.').pop()?.toUpperCase() ?? '';
  const open = async () => {
    const url = courtApi.fileUrl(cid, f.file);
    const b = bridge();
    if (b?.open_external) { try { if (await b.open_external(url, f.file)) return; } catch { /* fall back */ } }
    window.open(url, '_blank', 'noopener');
  };
  return (
    <div className="ct-file">
      <span className={`ct-file__fmt is-${ext.toLowerCase()}`}>{ext}</span>
      <div className="ct-file__txt">
        <span className="ui-small ct-break">{f.file}</span>
        <span className="ui-small ui-muted ct-mono">{f.bytes != null ? `${fmtBytes(f.bytes)} · ` : ''}SHA-256 {f.sha256.slice(0, 16)}…</span>
      </div>
      <span className="ct-file__acts">
        <CopyButton value={f.sha256} label="Copy SHA-256" />
        {ext !== 'CSV' && ext !== 'JSON' && <IconButton size="sm" variant="soft" label="Open" icon={<ExternalLink size={15} />} onClick={open} />}
        <IconButton size="sm" variant="soft" label={desktop ? 'Save as…' : 'Download'} icon={desktop ? <Save size={15} /> : <Download size={15} />} onClick={() => save(cid, f.file)} />
        {desktop && casePath && <IconButton size="sm" variant="soft" label="Show in folder" icon={<FolderOpen size={15} />} onClick={() => { bridge()?.reveal(joinPath(casePath, 'exports', f.file)).catch(() => {}); }} />}
      </span>
    </div>
  );
}

// ------------------------------------------------------------------------------------------- integrity
function IntegrityCard({ cid }: { cid: string }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const [full, setFull] = useState(false);
  const [anchorId, setAnchorId] = useState('');
  const [anchorHash, setAnchorHash] = useState('');
  const [anchorArgs, setAnchorArgs] = useState<{ anchor_id?: number; anchor_hash?: string }>({});
  const q = useQuery({
    queryKey: qk.sub(cid, 'court', 'integrity', full, anchorArgs),
    queryFn: () => courtApi.integrity(cid, { full, ...anchorArgs }),
    staleTime: 30_000,
  });
  const rep: IntegrityReport | undefined = q.data;
  const rerun = () => { qc.invalidateQueries({ queryKey: qk.sub(cid, 'court', 'integrity') }); qc.invalidateQueries({ queryKey: qk.sub(cid, 'court', 'status') }); };
  const verifyAll = async () => {
    try {
      await api.verify(cid);
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') });
      notify({ title: 'Full native verification started', description: 'Every stored native is re-hashed; progress in the status bar. Re-run the check when it finishes.', tone: 'info' });
    } catch (e) { notify({ title: 'Could not start verification', description: errMsg(e), tone: 'alert' }); }
  };
  return (
    <Card title="Integrity" subtitle="Schema, audit-log hash chain, stored natives, manifest and evidence hashes"
      action={rep ? <Badge tone={TONE[rep.status]} variant="soft">{LABEL[rep.status]}</Badge> : undefined}>
      <div className="ct-actions">
        <Button size="sm" leadingIcon={<RefreshCw />} loading={q.isFetching} onClick={rerun}>Re-check</Button>
        <Checkbox checked={full} onChange={(v) => setFull(Boolean(v))} label="Full check (re-hash every audit row and pack segment)" />
        <Button size="sm" variant="ghost" leadingIcon={<ShieldCheck />} onClick={verifyAll}>Verify all stored natives…</Button>
      </div>
      {q.isLoading && <Skeleton height={120} />}
      {q.error && <div className="ct-error"><TriangleAlert size={15} /> {errMsg(q.error)}</div>}
      {rep && (
        <>
          <div className="ct-checks" role="list">
            {rep.checks.map((c) => (
              <div key={c.name} className={`ct-check is-${c.status}`} role="listitem">
                <span className="ct-check__icon">{c.status === 'ok' ? <CheckCircle2 size={16} /> : c.status === 'warn' ? <TriangleAlert size={16} /> : <ShieldAlert size={16} />}</span>
                <div className="ct-check__txt">
                  <span className="ct-check__title">{CHECK_TITLE[c.name] ?? c.name}</span>
                  <span className="ui-small ui-muted">{c.summary}</span>
                </div>
                <Badge tone={TONE[c.status]} variant="soft" size="sm">{LABEL[c.status]}</Badge>
              </div>
            ))}
          </div>
          <div className="ct-kv">
            <div>Chain head</div>
            <div className="ct-mono ct-break">{rep.anchor.head_id != null ? `row ${rep.anchor.head_id} · ${rep.anchor.head_hash}` : '—'}
              {rep.anchor.head_hash && <CopyButton value={`${rep.anchor.head_id}:${rep.anchor.head_hash}`} label="Copy chain head" />}</div>
            <div>Chain started</div><div>{fmtTime(rep.anchor.started_at)}{rep.anchor.backfilled_through ? ` · rows 1–${rep.anchor.backfilled_through} predate chaining (chained retroactively)` : ''}</div>
            <div>Checked</div><div>{fmtTime(rep.checked_at)} · {rep.mode} · {rep.secs}s · {rep.tool_version}</div>
          </div>
          <details className="ct-anchor">
            <summary className="ui-small">Check a chain head printed in an earlier report / certificate</summary>
            <div className="ct-actions">
              <input className="input ct-in-sm" placeholder="row" value={anchorId} onChange={(e) => setAnchorId(e.target.value.replace(/\D/g, ''))} aria-label="Chain head row" />
              <input className="input ct-in-hash mono" placeholder="SHA-256 of that row" value={anchorHash} onChange={(e) => setAnchorHash(e.target.value.trim())} aria-label="Chain head hash" />
              <Button size="sm" disabled={!anchorId || anchorHash.length !== 64} onClick={() => setAnchorArgs({ anchor_id: Number(anchorId), anchor_hash: anchorHash })}>Check</Button>
            </div>
            {rep.anchor_check && <div className={`ui-small ${rep.anchor_check.ok ? 'ct-ok' : 'ct-bad'}`}>{rep.anchor_check.reason}</div>}
          </details>
        </>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- certificate
function CertificateCard({ cid, casePath }: { cid: string; casePath?: string | null }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const [docx, setDocx] = useState(true);
  const [pdf, setPdf] = useState(true);
  const [busy, setBusy] = useState(false);
  const files = useQuery({ queryKey: qk.sub(cid, 'court', 'files'), queryFn: () => courtApi.files(cid) });
  const outs = useQuery({ queryKey: qk.sub(cid, 'court', 'outputs'), queryFn: () => courtApi.outputs(cid), staleTime: 60_000 });
  const gen = async () => {
    setBusy(true);
    try {
      const r = await courtApi.certificate(cid, { formats: [docx && 'docx', pdf && 'pdf'].filter(Boolean) as string[] });
      notify({ title: 'Certificate draft generated', description: `${r.doc_id} — complete, review with legal counsel and sign. The software does not certify anything.`, tone: 'success' });
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'court') });
    } catch (e) { notify({ title: 'Generation failed', description: errMsg(e), tone: 'alert' }); }
    finally { setBusy(false); }
  };
  const certs = (files.data?.items ?? []).filter((f) => f.kind === 'certificate');
  const groups = new Map<string, CourtFile[]>();
  for (const f of certs) { const k = f.doc_id || f.file; groups.set(k, [...(groups.get(k) ?? []), f]); }
  const changed = (outs.data?.items ?? []).filter((o) => o.matches_record === false);
  return (
    <Card title="Section 63 certificate (BSA 2023)" subtitle="Pre-filled draft template — Part A (party) and Part B (expert) to be completed and signed">
      <div className="ct-note">
        <ShieldAlert size={16} />
        <span className="ui-small">This generates an <b>editable draft</b>. The tool does not certify anything. Statutory wording must be taken from
          the official Schedule and the document reviewed by the agency's legal counsel. Every highlighted blank must be completed by the signer.</span>
      </div>
      <div className="ct-kv">
        <div>Pre-filled</div>
        <div className="ui-small">Case details, evidence sources and their manifest SHA-256, tool name + version, hash algorithms, audit chain head,
          {' '}{outs.data ? `${outs.data.items.length} produced output(s)` : 'produced outputs'} with SHA-256, full per-file hash list (CSV).</div>
        {changed.length > 0 && <><div>Warning</div><div className="ct-bad ui-small">{changed.length} output(s) no longer match the hash recorded when produced: {changed.map((o) => o.name).join(', ')}</div></>}
      </div>
      <div className="ct-actions">
        <Checkbox checked={docx} onChange={(v) => setDocx(Boolean(v))} label="DOCX (editable)" />
        <Checkbox checked={pdf} onChange={(v) => setPdf(Boolean(v))} label="PDF" />
        <Button variant="primary" size="sm" leadingIcon={<FileBadge />} loading={busy} disabled={!docx && !pdf} onClick={gen}>Generate certificate draft</Button>
      </div>
      {groups.size > 0 ? (
        <div className="ct-files">
          {[...groups.entries()].map(([k, fs]) => (
            <div key={k} className="ct-group">
              <div className="ui-micro ui-muted">{k}</div>
              {fs.map((f) => <FileRow key={f.file} cid={cid} f={f} casePath={casePath} />)}
            </div>
          ))}
        </div>
      ) : files.isSuccess ? <div className="ui-small ui-muted">No certificate drafts generated yet.</div> : null}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- validation
function RunRow({ cid, r, casePath }: { cid: string; r: ValidationRun; casePath?: string | null }) {
  const v = r.result?.verdict;
  return (
    <div className="ct-run">
      <div className="ct-run__head">
        <Badge tone={r.status === 'failed' ? 'alert' : v === 'PASS' ? 'success' : v === 'FAIL' ? 'alert' : 'neutral'} variant="soft">
          {r.status === 'done' ? v : r.status}
        </Badge>
        <span className="ui-small">Run #{r.id} · {fmtTime(r.started_at)}{r.params?.suites ? ` · ${r.params.suites.join(', ')}` : ' · all suites'}</span>
        {r.result && <span className="ui-small ui-muted">{Object.entries(r.result.counts).map(([k, n]) => `${k} ${n}`).join(' · ')} · {r.result.duration_secs}s</span>}
      </div>
      {(r.status === 'running' || r.status === 'queued') && <div className="ui-small ui-muted">{r.phase}: {r.message}</div>}
      {r.status === 'failed' && <div className="ui-small ct-bad">{r.message}</div>}
      {r.result?.failed?.length ? (
        <ul className="ct-failed">
          {r.result.failed.map((t) => <li key={t.id} className="ui-small"><b>{t.id}</b> {t.title} — expected {t.expected}, actual {t.actual}</li>)}
        </ul>
      ) : null}
      {r.result?.files.map((f) => <FileRow key={f.file} cid={cid} f={f} casePath={casePath} />)}
    </div>
  );
}

function ValidationCard({ cid, casePath }: { cid: string; casePath?: string | null }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const [suites, setSuites] = useState<string[]>(['demo', 'determinism', 'integrity']);
  const runs = useQuery({
    queryKey: qk.sub(cid, 'court', 'validation'),
    queryFn: () => courtApi.validationRuns(cid),
    refetchInterval: (q) => (q.state.data?.items.some((r) => r.status === 'running' || r.status === 'queued') ? 2000 : false),
  });
  const start = async () => {
    try {
      await courtApi.startValidation(cid, { suites });
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'court', 'validation') });
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') });
      notify({ title: 'Validation started', description: 'Runs in the background; the report (PDF + JSON) is written to the case exports folder.', tone: 'info' });
    } catch (e) { notify({ title: 'Could not start validation', description: errMsg(e), tone: 'alert' }); }
  };
  const busy = runs.data?.items.some((r) => r.status === 'running' || r.status === 'queued');
  return (
    <Card title="Validation" subtitle="Reproducible test suite against ground-truth data sets → signed-off-able Validation Report (PDF + JSON)">
      {runs.data && !runs.data.available && <div className="ct-note"><TriangleAlert size={16} /><span className="ui-small">The validation suite is not included in this installation (validation/engine.py).</span></div>}
      <div className="ct-suites">
        {SUITES.map((s) => (
          <Checkbox key={s.id} checked={suites.includes(s.id)} label={<span>{s.label} <span className="ui-muted ui-small">— {s.hint}</span></span>}
            onChange={(v) => setSuites((cur) => (v ? [...cur, s.id] : cur.filter((x) => x !== s.id)))} />
        ))}
      </div>
      <div className="ct-actions">
        <Button variant="primary" size="sm" leadingIcon={<Play />} disabled={!suites.length || busy || runs.data?.available === false} loading={busy} onClick={start}>Run validation</Button>
        <span className="ui-small ui-muted">OCR is off for reproducibility (results must not depend on the installed OCR engine).</span>
      </div>
      {runs.data?.items.length ? runs.data.items.map((r) => <RunRow key={r.id} cid={cid} r={r} casePath={casePath} />)
        : runs.isSuccess ? <div className="ui-small ui-muted">No validation runs in this case yet.</div> : null}
    </Card>
  );
}

// ------------------------------------------------------------------------------------------- docs
/** Minimal, safe markdown view (headings, paragraphs, lists; tables and code as preformatted text). */
function MdView({ text }: { text: string }) {
  const blocks = text.replace(/\r/g, '').split(/\n{2,}/);
  const inline = (s: string) => s.replace(/\*\*([^*]+)\*\*/g, '$1').replace(/`([^`]+)`/g, '$1').replace(/\[([^\]]+)\]\([^)]+\)/g, '$1');
  return (
    <div className="ct-md">
      {blocks.map((b, i) => {
        const t = b.trim();
        if (!t) return null;
        if (/^#{1,6} /.test(t) && !t.includes('\n')) { const lvl = t.match(/^#+/)![0].length; return lvl <= 1 ? <h2 key={i}>{inline(t.replace(/^#+ /, ''))}</h2> : <h3 key={i}>{inline(t.replace(/^#+ /, ''))}</h3>; }
        if (t.startsWith('|') || t.startsWith('```')) return <pre key={i} className="ct-doc">{t.replace(/^```\w*\n?|```$/g, '')}</pre>;
        if (/^(\*|-|\d+\.) /.test(t)) {
          const items = t.split(/\n(?=(?:\*|-|\d+\.) )/).map((x) => inline(x.replace(/^(\*|-|\d+\.) /, '').replace(/\n\s*/g, ' ')));
          return /^\d+\./.test(t) ? <ol key={i}>{items.map((x, j) => <li key={j}>{x}</li>)}</ol> : <ul key={i}>{items.map((x, j) => <li key={j}>{x}</li>)}</ul>;
        }
        const lines = t.split('\n');
        if (/^#{1,6} /.test(lines[0])) return <div key={i}><h3>{inline(lines[0].replace(/^#+ /, ''))}</h3><p>{inline(lines.slice(1).join(' '))}</p></div>;
        return <p key={i}>{inline(lines.join(' '))}</p>;
      })}
    </div>
  );
}

function DocsCard() {
  const docs = useQuery({ queryKey: ['court-docs'], queryFn: courtApi.docs, staleTime: Infinity });
  const ver = useQuery({ queryKey: ['version'], queryFn: courtApi.version, staleTime: Infinity });
  const [open, setOpen] = useState<string | null>(null);
  const doc = useQuery({ queryKey: ['court-doc', open], queryFn: () => courtApi.doc(open!), enabled: !!open });
  return (
    <Card title="Documents" subtitle="Validation plan, known limitations, SOP, user manual, components, release policy">
      <div className="ct-kv">
        <div>Tool version</div>
        <div className="ct-mono">{ver.data ? `${ver.data.full_version} · build ${ver.data.build_date || 'unknown'} (${ver.data.source})` : '…'}</div>
      </div>
      {docs.data?.items.length ? (
        <div className="ct-docs">
          {docs.data.items.map((d) => (
            <Button key={d.name} size="sm" variant="ghost" leadingIcon={<BookOpen />} onClick={() => setOpen(d.name)}>{d.title}</Button>
          ))}
        </div>
      ) : docs.isSuccess ? <div className="ui-small ui-muted">Documents are not included in this installation (docs/validation).</div> : null}
      {open && (
        <Dialog open onClose={() => setOpen(null)} title={docs.data?.items.find((d) => d.name === open)?.title ?? open} size="lg">
          {doc.isLoading ? <Skeleton height={200} /> : doc.data ? <MdView text={doc.data} /> : <div className="ct-bad">{errMsg(doc.error)}</div>}
        </Dialog>
      )}
    </Card>
  );
}

export function CourtPage() {
  const cid = useCaseId();
  const cs = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid), staleTime: 60_000 });
  const casePath = cs.data?.path;
  return (
    <div className="page ct-page">
      <PageHeader eyebrow="Tools" title="Court readiness"
        subtitle="Integrity of this case, Section 63 certificate draft, tool validation. Facts only — signers and legal counsel decide what is certified." />
      <IntegrityBanner cid={cid} />
      {!cid ? <EmptyState icon={<FileCheck2 />} title="No case" /> : (
        <div className="ct-grid">
          <IntegrityCard cid={cid} />
          <CertificateCard cid={cid} casePath={casePath} />
          <ValidationCard cid={cid} casePath={casePath} />
          <DocsCard />
        </div>
      )}
    </div>
  );
}

export default CourtPage;
