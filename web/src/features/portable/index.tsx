// Route /cases/:caseId/portable — self-contained status (with Verify) and the portable-case export wizard.
// A portable case is a new, read-only case folder with only the selected material; it opens in the free
// Case Examiner (reader edition). Backend: analyser/features/portable.py.
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, FolderOpen, FolderSearch, Lock, PackageCheck, ShieldCheck } from 'lucide-react';
import { Badge, Button, Card, Checkbox, EmptyState, PillTabs, Skeleton, StripedProgress } from '../../ui';
import { api, ApiError } from '../../api/client';
import type { Job } from '../../api/types';
import { bridge, useDesktop } from '../../lib/desktop';
import { qk, useCaseId, useDebounced, useTrackJob } from '../../lib/hooks';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { MonoValue, PageHeader, useNotify } from '../extra/shared';
import { papi, type PortablePreview, type PortableRequest, type PortableResult, type PortableScope, type SelfCheck, type VerifyResult } from './api';
import './portable.css';

const SCOPES: { id: PortableScope; label: string; help: string }[] = [
  { id: 'findings', label: 'Findings', help: 'Everything bookmarked as a finding — all folders, or only the folders you tick.' },
  { id: 'tags', label: 'Tagged items', help: 'Items carrying a tag — all tags, or only the tags you tick.' },
  { id: 'search', label: 'Search', help: 'Items matching a query (same query language as Analyse).' },
  { id: 'all', label: 'Whole case', help: 'A complete read-only copy of this case.' },
];

const errText = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e));
const isActive = (j?: Job | null) => !!j && (j.status === 'running' || j.status === 'queued');

function Stat({ label, value, unit }: { label: string; value: ReactNode; unit?: string }) {
  return <div className="pc-stat"><dt>{label}</dt><dd>{value}{unit ? <small>{unit}</small> : null}</dd></div>;
}

function JobProgress({ job, label }: { job: Job; label: string }) {
  const total = job.total || 0;
  return (
    <div aria-live="polite">
      <StripedProgress value={total ? job.done : undefined} max={total || undefined} tone="lavender" height={20} animated
        label={label} valueText={total ? `${fmtNum(job.done)} / ${fmtNum(total)}` : undefined} />
      <p className="pc-help" style={{ marginTop: 6 }}>{job.phase ? job.phase.charAt(0).toUpperCase() + job.phase.slice(1) : 'Starting'}…</p>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ status card
function StatusCard({ cid, sc, readOnlyUi }: { cid: string; sc: SelfCheck; readOnlyUi: boolean }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useTrackJob(jobId).data;
  const running = isActive(job) || (jobId != null && !job);

  useEffect(() => {
    if (job && !isActive(job)) {
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'selfcheck') });
      const r = job.result as unknown as VerifyResult | null;
      if (job.status === 'done') notify(r?.passed ? 'success' : 'alert', r?.passed ? 'Verification passed' : 'Verification FAILED', job.message ?? undefined);
      else if (job.status === 'failed') notify('alert', 'Verification could not finish', job.message ?? undefined);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status]);

  const start = async () => {
    try { setJobId((await papi.verify(cid)).job_id); } catch (e) { notify('alert', 'Could not start verification', errText(e)); }
  };

  const tone = sc.ok ? 'ok' : (sc.blobs.missing || sc.missing_packs.length) ? 'bad' : 'warn';
  const lv = sc.last_verify;
  const lvr = lv?.result ?? null;
  const lvPassed = lv?.status === 'done' && (lvr?.passed ?? ((lvr?.failed?.length ?? 0) === 0));
  return (
    <Card title="Self-contained status" subtitle="Does this case folder hold everything needed to examine it — without the source media?"
      action={<Button size="sm" variant="secondary" leadingIcon={<ShieldCheck size={15} aria-hidden="true" />} onClick={start} loading={running} disabled={running}>Verify</Button>}>
      <div className="pc-verdict">
        <div className="pc-verdict__icon" data-tone={tone} aria-hidden="true">
          {tone === 'ok' ? <PackageCheck size={20} /> : <AlertTriangle size={20} />}
        </div>
        <div>
          <div className="pc-verdict__text">
            {sc.self_contained
              ? <Badge tone="success" variant="soft" shape="pill">Self-contained</Badge>
              : <Badge tone="alert" variant="soft" shape="pill">NOT self-contained</Badge>}{' '}
            {sc.read_only && <Badge tone="info" variant="soft" shape="pill" icon={<Lock size={12} aria-hidden="true" />}>Read-only portable case</Badge>}
          </div>
          <div className="pc-verdict__sub">{sc.verdict}.</div>
        </div>
      </div>
      <dl className="pc-stats">
        <Stat label="Files stored" value={fmtNum(sc.items.stored)} unit={`of ${fmtNum(sc.items.files - (sc.items.structural_files ?? 0))}`} />
        <Stat label="Not stored" value={fmtNum(sc.items.not_stored)} />
        <Stat label="Missing content" value={fmtNum(sc.blobs.missing + sc.missing_packs.length)} />
        <Stat label="Stored objects" value={fmtNum(sc.blobs.count)} />
        <Stat label="Original size" value={fmtBytes(sc.blobs.bytes_original)} />
        <Stat label="On disk" value={fmtBytes(sc.blobs.bytes_on_disk)} />
      </dl>
      {sc.items.not_stored > 0 && (
        <p className="pc-help" style={{ marginTop: 12 }}>
          Not stored: {sc.items.not_stored_by_status.map((r) => `${fmtNum(r.count)} ${r.status === 'ok' ? 'index-only' : r.status}`).join(', ')}.
          {sc.self_contained ? ' These files could not be read when the evidence was processed; their names, paths and status are recorded.' : ''}
        </p>
      )}
      {sc.items.structural > 0 && (
        <p className="pc-help" style={{ marginTop: 12 }}>
          {fmtNum(sc.items.structural)} parent {sc.items.structural === 1 ? 'entry' : 'entries'} (folders, containers) kept for the evidence tree only — their content was not part of the selection.
        </p>
      )}
      <div style={{ marginTop: 16 }}>
        {running && job ? <JobProgress job={job} label="Verifying stored objects" /> : lv ? (
          <p className="pc-help">
            <Badge tone={lvPassed ? 'success' : 'alert'} variant="soft" size="sm">{lvPassed ? 'Verified' : 'Verification failed'}</Badge>{' '}
            Last verified {fmtDate(lv.finished_at, { zone: true })}: {lv.message ?? `${fmtNum(lvr?.ok ?? 0)} of ${fmtNum(lvr?.checked ?? 0)} objects match their SHA-256`}.
          </p>
        ) : <p className="pc-help">Not verified yet. Verify re-hashes every stored object (SHA-256){sc.portable_manifest ? ' and compares this folder with its portable manifest' : ''}.</p>}
      </div>
      {!readOnlyUi && !sc.self_contained && (
        <p className="pc-help" style={{ marginTop: 12 }}>
          Evidence marked “index only” was processed with the advanced option that does not copy original files. Keep the source folders available, or re-process with “Store original files” to make the case independent.
        </p>
      )}
    </Card>
  );
}

function EvidenceCard({ sc }: { sc: SelfCheck }) {
  return (
    <Card title="Evidence sources" subtitle={sc.self_contained ? 'Recorded for provenance. The source folders are not needed to examine this case.' : 'Sources marked “index only” must stay available.'}>
      <ul className="pc-rows">
        {sc.evidence.map((e) => (
          <li key={e.id}>
            <div className="pc-rows__main">
              <div className="pc-rows__name">{e.label}</div>
              <div className="pc-rows__sub ui-mono" title={e.source_root}>{e.source_root}</div>
            </div>
            {e.store_natives
              ? <Badge tone="success" variant="soft" size="sm">Stored in case</Badge>
              : <Badge tone="alert" variant="soft" size="sm">Index only</Badge>}
            {!e.store_natives && <Badge tone={e.source_available ? 'neutral' : 'alert'} variant="outline" size="sm">{e.source_available ? 'Source reachable' : 'Source missing'}</Badge>}
          </li>
        ))}
        {!sc.evidence.length && <li><span className="pc-help">No evidence has been added to this case.</span></li>}
      </ul>
    </Card>
  );
}

function PortableInfoCard({ sc }: { sc: SelfCheck }) {
  const p = sc.portable;
  if (!p) return null;
  return (
    <Card title="Portable copy" subtitle="This case was exported for examination only. Tagging, bookmarking and reporting are switched off.">
      <dl className="pc-kv">
        <dt>Source case</dt><dd>{p.source_name}</dd>
        <dt>Created</dt><dd>{p.created_at ? fmtDate(new Date(Number(p.created_at) * 1000).toISOString(), { zone: true }) : '—'}{p.created_by ? ` by ${p.created_by}` : ''}</dd>
        {p.note ? <><dt>Note</dt><dd style={{ whiteSpace: 'pre-wrap' }}>{p.note}</dd></> : null}
      </dl>
    </Card>
  );
}

// --------------------------------------------------------------------------------------- export wizard
function PickList({ rows, picked, onToggle, empty }: { rows: { id: number; label: string; count: number; depth?: number }[]; picked: number[]; onToggle: (id: number) => void; empty: string }) {
  if (!rows.length) return <p className="pc-help">{empty}</p>;
  return (
    <div className="pc-picks" role="group">
      {rows.map((r) => (
        <div className="pc-picks__row" key={r.id} style={{ paddingLeft: (r.depth ?? 0) * 18 }}>
          <Checkbox checked={picked.includes(r.id)} onChange={() => onToggle(r.id)} label={r.label} />
          <span className="pc-picks__count">{fmtNum(r.count)}</span>
        </div>
      ))}
    </div>
  );
}

function ResultCard({ res, onAgain }: { res: PortableResult; onAgain: () => void }) {
  const b = bridge();
  const c = res.counts;
  return (
    <Card title="Portable case created" subtitle={res.name} action={<Badge tone="success" variant="soft" shape="pill">Ready to hand over</Badge>}>
      <dl className="pc-stats" style={{ marginTop: 0 }}>
        <Stat label="Items" value={fmtNum(c.items)} />
        <Stat label="Findings" value={fmtNum(c.findings)} />
        <Stat label="Size on disk" value={fmtBytes(res.bytes_on_disk)} />
      </dl>
      <dl className="pc-kv" style={{ marginTop: 16 }}>
        <dt>Folder</dt><dd><MonoValue value={res.path} label="Copy folder path" /></dd>
        <dt>Manifest SHA-256</dt><dd><MonoValue value={res.manifest_sha256} label="Copy manifest SHA-256" /></dd>
        <dt>Stored objects</dt><dd>{fmtNum(c.blobs)} ({fmtBytes(c.bytes_original)} original), each re-hashed while copying</dd>
        {c.structural_items > 0 && <><dt>Tree-only entries</dt><dd>{fmtNum(c.structural_items)} parent folders/containers without content</dd></>}
        {c.reports > 0 && <><dt>Reports</dt><dd>{fmtNum(c.reports)}</dd></>}
      </dl>
      {res.warnings?.length > 0 && <ul className="pc-notes pc-notes--warn" style={{ marginTop: 12 }}>{res.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
      {res.notes?.length > 0 && <ul className="pc-notes" style={{ marginTop: 12 }}>{res.notes.map((w) => <li key={w}>{w}</li>)}</ul>}
      <p className="pc-help" style={{ marginTop: 12 }}>
        Record the manifest SHA-256 on the handover form: it identifies exactly this copy. The folder contains a README with opening instructions for the free Case Examiner.
      </p>
      <div className="pc-actions" style={{ marginTop: 16 }}>
        {b?.reveal && <Button variant="primary" leadingIcon={<FolderOpen size={15} aria-hidden="true" />} onClick={() => { void b.reveal(res.manifest); }}>Show in folder</Button>}
        {b?.open_examiner && <Button variant="secondary" onClick={() => { void b.open_examiner(res.path); }}>Open in Case Examiner</Button>}
        <Button variant="ghost" onClick={onAgain}>Create another</Button>
      </div>
    </Card>
  );
}

function ExportWizard({ cid, caseName }: { cid: string; caseName: string }) {
  const notify = useNotify();
  const qc = useQueryClient();
  const desktop = useDesktop().status === 'desktop';
  const [scope, setScope] = useState<PortableScope>('findings');
  const [folderIds, setFolderIds] = useState<number[]>([]);
  const [tagIds, setTagIds] = useState<number[]>([]);
  const [query, setQuery] = useState('');
  const [family, setFamily] = useState(true);
  const [linked, setLinked] = useState(true);
  const [reports, setReports] = useState(false);
  const [dest, setDest] = useState('');
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const job = useTrackJob(jobId).data;

  useEffect(() => { if (!name && caseName) setName(`${caseName} - portable`); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [caseName]);

  const folders = useQuery({ queryKey: qk.sub(cid, 'portable', 'folders'), queryFn: () => papi.folders(cid) });
  const tags = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const folderRows = useMemo(() => {
    const list = folders.data ?? [];
    const byId = new Map(list.map((f) => [f.id, f]));
    const depth = (f: { parent_id: number | null }): number => { let d = 0; let p = f.parent_id; while (p != null && byId.has(p) && d < 12) { d += 1; p = byId.get(p)!.parent_id; } return d; };
    return list.map((f) => ({ id: f.id, label: f.name, count: f.count, depth: depth(f) }));
  }, [folders.data]);
  const tagRows = useMemo(() => (tags.data ?? []).map((t) => ({ id: t.id, label: t.name, count: t.count ?? 0 })), [tags.data]);

  const request = useMemo<PortableRequest>(() => ({
    scope, include_family: family, include_linked: linked, include_reports: reports,
    ...(scope === 'findings' && folderIds.length ? { folder_ids: folderIds } : {}),
    ...(scope === 'tags' && tagIds.length ? { tag_ids: tagIds } : {}),
    ...(scope === 'search' ? { search: { q: query.trim() } } : {}),
  }), [scope, family, linked, reports, folderIds, tagIds, query]);
  const debounced = useDebounced(request, 350);
  const preview = useQuery<PortablePreview, Error>({
    queryKey: qk.sub(cid, 'portable', 'preview', debounced),
    queryFn: ({ signal }) => papi.preview(cid, debounced, signal),
    enabled: debounced.scope !== 'search' || !!debounced.search?.q,
    retry: false, staleTime: 5000,
  });

  useEffect(() => {
    if (job && !isActive(job)) {
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') });
      if (job.status === 'done') notify('success', 'Portable case created', (job.result as unknown as PortableResult | null)?.path);
      else if (job.status === 'failed') notify('alert', 'Portable case was not created', job.message ?? undefined);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status]);

  const browse = async () => {
    const b = bridge();
    if (!b?.pick_folder) return;
    const p = await b.pick_folder('Where should the portable case be created?', dest || undefined);
    if (p) setDest(p);
  };
  const toggle = (list: number[], set: (v: number[]) => void) => (id: number) => set(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
  const empty = preview.data ? preview.data.items === 0 && !preview.data.findings : false;
  const ready = !!name.trim() && !!dest.trim() && !empty && !preview.isError && (scope !== 'search' || !!query.trim());

  const submit = async () => {
    setError(null); setBusy(true);
    try {
      const r = await papi.create(cid, { ...request, name: name.trim(), dest_dir: dest.trim(), note: note.trim() || undefined });
      setDismissed(false); setJobId(r.job_id);
    } catch (e) { setError(errText(e)); } finally { setBusy(false); }
  };
  const cancel = async () => { if (jobId != null) { try { await api.cancelJob(cid, jobId); } catch (e) { notify('alert', 'Could not cancel', errText(e)); } } };

  if (job && job.status === 'done' && job.result && !dismissed) {
    return <ResultCard res={job.result as unknown as PortableResult} onAgain={() => { setDismissed(true); setJobId(null); }} />;
  }
  const working = isActive(job) || (jobId != null && !job);
  const sc = SCOPES.find((s) => s.id === scope)!;
  return (
    <Card title="Create a portable case" subtitle="A new read-only case folder with only the material you choose. It needs neither this case nor the source media, and opens in the free Case Examiner.">
      <div className="pc-section">
        <div className="pc-section__title"><span className="pc-section__num">1</span> What goes in</div>
        <PillTabs aria-label="What goes into the portable case" items={SCOPES.map((s) => ({ id: s.id, label: s.label }))} value={scope} onChange={(id) => setScope(id as PortableScope)} size="sm" />
        <p className="pc-help">{sc.help}</p>
        {scope === 'findings' && <PickList rows={folderRows} picked={folderIds} onToggle={toggle(folderIds, setFolderIds)} empty="No finding folders yet — all findings will be included." />}
        {scope === 'tags' && <PickList rows={tagRows} picked={tagIds} onToggle={toggle(tagIds, setTagIds)} empty="No tags in this case yet." />}
        {scope === 'search' && (
          <label className="xa-field">
            <span className="xa-field__label">Query</span>
            <input className="xa-input ui-mono" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={'"bank transfer" from:alice ext:pdf'} spellCheck={false} />
          </label>
        )}
        {scope !== 'all' && (
          <div className="pc-options">
            <Checkbox checked={family} onChange={setFamily} label="Include family members (an e-mail with its attachments, a document with its embedded files)" />
            <Checkbox checked={linked} onChange={setLinked} label="Include items linked to the findings (threads, conversations, duplicates, connected items)" />
          </div>
        )}
        <div className="pc-options">
          <Checkbox checked={reports} onChange={setReports} label="Include reports already generated in this case" />
        </div>
        <div className="pc-preview" aria-live="polite">
          {scope === 'search' && !query.trim() ? 'Enter a query to see what would be included.'
            : preview.isError ? <span className="xa-error-text">{errText(preview.error)}</span>
              : !preview.data ? <Skeleton variant="text" width={260} />
                : empty ? <span className="xa-error-text">Nothing matches this selection.</span>
                  : (<>
                    <span><b>{fmtNum(preview.data.items)}</b> {preview.data.items === 1 ? 'item' : 'items'}</span>
                    <span><b>{fmtBytes(preview.data.bytes)}</b> original size</span>
                    {preview.data.findings != null && <span><b>{fmtNum(preview.data.findings)}</b> {preview.data.findings === 1 ? 'finding' : 'findings'}</span>}
                    {preview.data.structural_items > 0 && <span>+ {fmtNum(preview.data.structural_items)} parent entries for the tree</span>}
                  </>)}
        </div>
      </div>

      <div className="pc-section" style={{ marginTop: 16 }}>
        <div className="pc-section__title"><span className="pc-section__num">2</span> Where it goes</div>
        <label className="xa-field">
          <span className="xa-field__label">Name</span>
          <input className="xa-input" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="Operation name - prosecutor copy" />
        </label>
        <div className="xa-field">
          <span className="xa-field__label" id="pc-dest-label">Destination folder</span>
          <div className="xa-field__row">
            <input className="xa-input ui-mono" aria-labelledby="pc-dest-label" value={dest} onChange={(e) => setDest(e.target.value)} placeholder={desktop ? 'Choose a folder…' : 'Full path of an existing folder, e.g. E:\\Handover'} spellCheck={false} />
            {desktop && <Button variant="secondary" leadingIcon={<FolderSearch size={15} aria-hidden="true" />} onClick={browse}>Browse…</Button>}
          </div>
          <span className="xa-field__help">A folder “{(name.trim() || 'name').replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 60).replace(/-{2,}/g, '-') || 'case'}.case” is created inside it. Use an empty USB drive or a handover folder.</span>
        </div>
        <label className="xa-field">
          <span className="xa-field__label">Note for the recipient <span className="ui-muted" style={{ fontWeight: 400 }}>(optional — printed in the README and the manifest)</span></span>
          <textarea className="xa-input xa-textarea" rows={2} value={note} onChange={(e) => setNote(e.target.value)} maxLength={4000} />
        </label>
      </div>

      <div className="pc-section" style={{ marginTop: 16 }}>
        {error && <div className="xa-error" role="alert">{error}</div>}
        {job?.status === 'failed' && <div className="xa-error" role="alert">Portable case was not created: {job.message}</div>}
        {job?.status === 'cancelled' && <p className="pc-help">Cancelled — nothing was left in the destination folder.</p>}
        {working && job ? (
          <>
            <JobProgress job={job} label="Creating portable case" />
            <div className="pc-actions"><Button variant="ghost" size="sm" onClick={cancel}>Cancel</Button></div>
          </>
        ) : (
          <div className="pc-actions">
            <Button variant="primary" leadingIcon={<PackageCheck size={16} aria-hidden="true" />} onClick={submit} disabled={!ready || busy || working} loading={busy || working}>Create portable case</Button>
            <span className="pc-help">Every stored object is re-hashed (SHA-256) while it is copied; the export is recorded in the audit log.</span>
          </div>
        )}
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ page
export function PortableCasePage(): ReactNode {
  const cid = useCaseId();
  const sc = useQuery({ queryKey: qk.sub(cid, 'selfcheck'), queryFn: () => papi.selfcheck(cid), enabled: !!cid });
  const detail = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid), enabled: !!cid });
  const ed = useQuery({ queryKey: ['edition'], queryFn: () => papi.edition(), staleTime: 60000 });
  const canExport = ed.data?.edition_info?.can_export_portable ?? true;

  return (
    <div className="xa-page">
      <PageHeader title="Portable case"
        subtitle="Hand over a read-only copy of selected material, and confirm that this case is independent of its source media."
        actions={sc.data?.read_only ? <Badge tone="info" variant="soft" shape="pill" icon={<Lock size={12} aria-hidden="true" />}>Read-only portable case</Badge> : undefined} />
      {sc.isError ? (
        <EmptyState variant="card" icon={<AlertTriangle size={22} aria-hidden="true" />} title="Status unavailable" description={errText(sc.error)}
          actions={<Button variant="secondary" onClick={() => sc.refetch()}>Retry</Button>} />
      ) : !sc.data ? (
        <div className="pc-grid"><Skeleton variant="card" height={320} /><Skeleton variant="card" height={420} /></div>
      ) : (
        <div className="pc-grid">
          <div className="pc-col">
            <StatusCard cid={cid} sc={sc.data} readOnlyUi={sc.data.read_only} />
            <PortableInfoCard sc={sc.data} />
            <EvidenceCard sc={sc.data} />
          </div>
          <div className="pc-col">
            {canExport
              ? <ExportWizard cid={cid} caseName={detail.data?.name ?? ''} />
              : <EmptyState variant="card" icon={<Lock size={22} aria-hidden="true" />} title="Export is not available in this edition" description="Creating portable cases requires the full Case Analyser installation." />}
          </div>
        </div>
      )}
    </div>
  );
}
