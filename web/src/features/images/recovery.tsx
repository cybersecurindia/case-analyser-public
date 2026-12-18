// Deleted-data recovery parity UI (analyser/features/recovery.py, docs/validation/recovery-parity.md):
// signature-analysis status, deleted-file status (recoverable / overwritten), metadata-carving provenance and
// "Refine volume snapshot" (run processing steps later on an evidence item or a selection). Owner: volume-snapshot agent.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FileSearch, History, ScanSearch, TriangleAlert } from 'lucide-react';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { Badge, Button, Checkbox, Dialog, PillSelect, cx } from '../../ui';
import type { StatusTone } from '../../ui';
import { API_BASE, ApiError, getExaminer } from '../../api/client';
import { ImgNote, Kv } from './parts';
import './images.css';
import './recovery.css';

// ------------------------------------------------------------------ types
export type SigStatus = 'match' | 'alias' | 'mismatch' | 'newly_identified' | 'unknown_signature' | 'unknown' | 'not_applicable';
export type DelStatus = 'recoverable' | 'partially_overwritten' | 'overwritten' | 'fragmentation_suspected' | 'resident' | 'no_content' | 'unknown';

export interface ItemRecovery {
  item_id: number;
  signature: { status: SigStatus; label: string; short: string; name_ext: string | null; true_ext: string | null; true_mime: string | null;
    true_category: string | null; detail: string | null; analysed_at: string | null; computed?: boolean } | null;
  deleted: { status: DelStatus; label: string; overwritten_pct: number | null; ranges: [number, number][]; units: number | null;
    allocated_units: number | null; unit_size: number | null; method: string | null; allocation_source: string | null;
    content: 'available' | 'annotated' | 'excluded' | 'none' | null; checked_at: string | null } | null;
  metacarved: { kind: string; source_offset: number; media_offset: number | null; volume: string; confidence: string; validation: string;
    content: string; record_in_use: boolean | null; original_path: string | null; ids?: Record<string, number>; allocation?: string | null;
    note?: string | null; times_source?: string | null } | null;
  content_note?: string | null;
}
export interface RefineStep { id: string; label: string; image_only: boolean; selection: boolean; settings: Record<string, unknown> }
export interface RefineRun {
  id: number; evidence_id: number; actor: string | null; steps: string[]; step_labels: string[]; options: Record<string, unknown>;
  items: number | null; status: string; created_at: string | null; started_at: string | null; finished_at: string | null;
  result: Record<string, unknown>; job: { id: number; status: string; message: string | null; done: number; total: number; phase: string | null } | null;
}
export interface RecoverySummary {
  signature: { status: SigStatus; label: string; short: string; count: number }[];
  deleted: { status: DelStatus; label: string; count: number }[];
  metacarved: number;
}

// ------------------------------------------------------------------ transport
async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  const ex = getExaminer();
  if (ex) headers['X-Examiner'] = ex;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res: Response;
  try {
    res = await fetch(API_BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, 'Cannot reach the analyser service.');
  }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j?.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}
const c = (id: string) => `/cases/${encodeURIComponent(id)}`;

export const recApi = {
  item: (cid: string, itemId: number) => req<ItemRecovery>('GET', `${c(cid)}/items/${itemId}/recovery`),
  summary: (cid: string) => req<RecoverySummary>('GET', `${c(cid)}/recovery/summary`),
  steps: (cid: string) => req<{ steps: RefineStep[]; evidence: { id: number; label: string; image: boolean }[] }>('GET', `${c(cid)}/refine/steps`),
  runs: (cid: string, evidenceId?: number) => req<{ runs: RefineRun[] }>('GET', `${c(cid)}/refine/runs${evidenceId != null ? `?evidence_id=${evidenceId}` : ''}`),
  start: (cid: string, body: { evidence_id: number; steps: string[]; options?: Record<string, unknown>; item_ids?: number[] }) =>
    req<RefineRun>('POST', `${c(cid)}/refine`, body),
};

// ------------------------------------------------------------------ labels / badges
export const SIG_LABEL: Record<SigStatus, string> = {
  match: 'Match', alias: 'Alias', mismatch: 'Mismatch', newly_identified: 'Newly identified', unknown_signature: 'Unknown signature',
  unknown: 'Unknown', not_applicable: 'N/A',
};
export const SIG_HELP: Record<SigStatus, string> = {
  match: 'The content signature matches the extension.',
  alias: 'The extension is a known alternative for the identified type (e.g. .jpe for JPEG, .docm for an Office document).',
  mismatch: 'Bad signature: the content is a different type than the extension claims.',
  newly_identified: 'No (or an unknown) extension; the type was identified from the content signature.',
  unknown_signature: 'The extension claims a binary type, but no known signature was found in the content.',
  unknown: 'No known signature, and the extension does not claim a known binary type.',
  not_applicable: 'Text formats, empty files and zero-filled content have no signature.',
};
const SIG_TONE: Record<SigStatus, StatusTone> = {
  match: 'success', alias: 'info', mismatch: 'alert', newly_identified: 'lavender', unknown_signature: 'warn', unknown: 'neutral', not_applicable: 'neutral',
};
export const DEL_LABEL: Record<DelStatus, string> = {
  recoverable: 'Recoverable', partially_overwritten: 'Partially overwritten', overwritten: 'Overwritten', fragmentation_suspected: 'Fragmented — content doubtful', resident: 'Recoverable (resident)',
  no_content: 'No data recorded', unknown: 'Not determined',
};
const DEL_TONE: Record<DelStatus, StatusTone> = {
  recoverable: 'success', resident: 'success', partially_overwritten: 'warn', overwritten: 'alert', fragmentation_suspected: 'warn', no_content: 'neutral', unknown: 'neutral',
};

export function SigBadge({ status, size = 'sm' }: { status: SigStatus | string | null | undefined; size?: 'sm' | 'md' }) {
  if (!status) return null;
  const s = status as SigStatus;
  return <Badge tone={SIG_TONE[s] ?? 'neutral'} variant={s === 'mismatch' ? 'solid' : 'soft'} size={size} title={SIG_HELP[s]} caps={false}>{`Signature: ${SIG_LABEL[s] ?? status}`}</Badge>;
}
export function DelBadge({ status, pct, size = 'sm' }: { status: DelStatus | string | null | undefined; pct?: number | null; size?: 'sm' | 'md' }) {
  if (!status) return null;
  const s = status as DelStatus;
  return <Badge tone={DEL_TONE[s] ?? 'neutral'} variant={s === 'overwritten' ? 'solid' : 'soft'} size={size} caps={false}>{`Deleted · ${DEL_LABEL[s] ?? status}${s === 'partially_overwritten' && pct != null ? ` ${pct}%` : ''}`}</Badge>;
}
/** Compact marker for result rows: only noteworthy statuses (mismatch, unknown signature, alias, newly identified). */
export function SigMarker({ status }: { status?: string | null }) {
  if (!status || !['mismatch', 'unknown_signature', 'newly_identified', 'alias'].includes(status)) return null;
  const s = status as SigStatus;
  return <span className={cx('ax-marker', 'rec-sigmark', `rec-sigmark--${s}`)} title={`${SIG_LABEL[s]} — ${SIG_HELP[s]}`} data-testid="sig-marker">{SIG_LABEL[s]}</span>;
}

export const recKey = (cid: string, itemId: number) => ['case', cid, 'recovery', itemId] as const;
export function useItemRecovery(cid: string, itemId: number | null | undefined) {
  return useQuery({ queryKey: recKey(cid, itemId ?? -1), queryFn: () => recApi.item(cid, itemId!), enabled: itemId != null && !!cid,
    staleTime: 60_000, retry: false, meta: { silent: true } });
}

/** Detail pane value: signature status + identified true type. */
export function SignatureValue({ cid, itemId }: { cid: string; itemId: number }) {
  const q = useItemRecovery(cid, itemId);
  const s = q.data?.signature;
  if (!s) return <span className="ui-muted">—</span>;
  return (
    <span className="rec-sig" data-testid="sig-value">
      <SigBadge status={s.status} />
      {s.true_ext && <span className="ui-small"> identified as <b>.{s.true_ext}</b>{s.true_category ? ` (${s.true_category})` : ''}</span>}
      {s.detail && <span className="ui-small ui-muted"> — {s.detail}</span>}
    </span>
  );
}

const fmtRanges = (r: [number, number][]) => r.slice(0, 8).map(([a, n]) => `${fmtNum(a)}–${fmtNum(a + n - 1)}`).join(', ') + (r.length > 8 ? ` … (+${r.length - 8})` : '');

/** File-system tab section: deleted-file status and metadata-carving provenance. */
export function RecoverySection({ cid, itemId }: { cid: string; itemId: number }) {
  const q = useItemRecovery(cid, itemId);
  const d = q.data?.deleted;
  const m = q.data?.metacarved;
  if (!d && !m) return null;
  return (
    <section className="img-sec" aria-label="Recovery" data-testid="recovery-section">
      <h4 className="img-sec__title">Recovery</h4>
      {d && (
        <>
          <div className="img-fstab__badges"><DelBadge status={d.status} pct={d.overwritten_pct} /></div>
          <Kv rows={[
            ['Deleted-file status', DEL_LABEL[d.status] ?? d.status],
            ...(d.units ? [['Clusters', `${fmtNum(d.allocated_units ?? 0)} of ${fmtNum(d.units)} now allocated to other files${d.unit_size ? ` (${fmtBytes(d.unit_size)} each)` : ''}`] as [string, string]] : []),
            ...(d.ranges?.length ? [['Overwritten bytes', <span key="r" className="ui-mono">{fmtRanges(d.ranges)}</span>] as [string, JSX.Element]] : []),
            ['Clusters determined from', d.method || '—'],
            ['Allocation checked in', d.allocation_source || '—'],
            ['Content', d.content === 'excluded' ? 'Not presented (belongs to the current allocation)' : d.content === 'annotated' ? 'Shown with the overwritten ranges marked' : d.content === 'none' ? 'None recorded' : 'Available'],
          ]} />
          {d.status === 'fragmentation_suspected' && (
            <ImgNote tone="warn" icon={<TriangleAlert size={15} />}>
              FAT erases the cluster chain on delete, so this file was read from its first cluster assuming contiguous clusters. That run crosses clusters where other entries start: the file was probably fragmented and part of the recovered content is likely another file’s. {q.data?.content_note ?? ''}
            </ImgNote>
          )}
          {(d.status === 'overwritten' || d.status === 'partially_overwritten') && (
            <ImgNote tone={d.status === 'overwritten' ? 'alert' : 'warn'} icon={<TriangleAlert size={15} />}>
              {d.status === 'overwritten'
                ? 'Every cluster of this deleted entry is now allocated to another file. The bytes at its recorded location belong to the current allocation and are not presented as this file’s content.'
                : `Part of this deleted file (${d.overwritten_pct}% of its clusters) is now allocated to other files; the listed byte ranges of the content belong to the current allocation.`}
            </ImgNote>
          )}
        </>
      )}
      {m && (
        <>
          <div className="ui-micro ui-muted img-sec__sub">Recovered by metadata carving</div>
          <Kv rows={[
            ['Structure', m.kind.replace('.', ' · ').replace(/_/g, ' ')],
            ['Found at', <span key="o" className="ui-mono">volume {m.volume} offset {fmtNum(m.source_offset)}{m.media_offset != null ? ` · media offset ${fmtNum(m.media_offset)}` : ''}</span>],
            ['Original path', m.original_path ? <span key="p" className="ui-mono img-break">{m.original_path}</span> : 'Unknown'],
            ['Confidence', m.confidence],
            ['Validation', m.validation],
            ...(m.times_source ? [['Times from', m.times_source] as [string, string]] : []),
            ...(m.note ? [['Note', m.note] as [string, string]] : []),
          ]} />
        </>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ Refine volume snapshot
const STEP_HELP: Record<string, string> = {
  deleted_status: 'Checks the clusters of every deleted entry against the volume allocation ($Bitmap / FAT / bitmaps).',
  metadata_carving: 'Searches for orphaned MFT FILE records, INDX entries, FAT/exFAT directory entries and ext journal inodes.',
  file_carving: 'Signature-based carving of unallocated space (the file-carving engine and its settings).',
  signature_analysis: 'Compares each file’s content signature with its extension (match / alias / mismatch / unknown).',
  hashing: 'MD5, SHA-1 and SHA-256 of items not hashed yet (e.g. listed-only system files).',
  known_files: 'Matches hashes against every hash set in the library (NSRL / known-good, known-bad, alerts).',
  windows_artifacts: 'Re-runs the Windows artifact parsers on the evidence (queued as a separate job).',
};

export function RefineDialog({ cid, evidenceId, itemIds, isImage = true, open, onClose }: {
  cid: string; evidenceId: number; itemIds?: number[]; isImage?: boolean; open: boolean; onClose: () => void;
}) {
  const qc = useQueryClient();
  const steps = useQuery({ queryKey: ['case', cid, 'refine-steps'], queryFn: () => recApi.steps(cid), enabled: open, staleTime: 5 * 60_000 });
  const [sel, setSel] = useState<string[]>(['deleted_status', 'metadata_carving', 'signature_analysis']);
  const [scope, setScope] = useState<'unallocated' | 'all'>('unallocated');
  const [slack, setSlack] = useState(true);
  const selection = !!itemIds?.length;
  const start = useMutation({
    mutationFn: () => recApi.start(cid, {
      evidence_id: evidenceId, steps: sel, item_ids: selection ? itemIds : undefined,
      options: sel.includes('metadata_carving') ? { metadata_carving: { scope, indx_slack: slack, journal: true } } : {},
    }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['case', cid, 'refine-runs'] });
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'pstatus' || (q.queryKey[0] === 'case' && q.queryKey[2] === 'jobs') });
      onClose();
    },
  });
  const all = steps.data?.steps ?? [];
  const evInfo = steps.data?.evidence.find((e) => e.id === evidenceId);
  const img = evInfo ? evInfo.image : isImage;
  const usable = (s: RefineStep) => (img || !s.image_only && s.id !== 'windows_artifacts') && (!selection || s.selection);
  const toggle = (id: string, on: boolean) => setSel((v) => (on ? [...new Set([...v, id])] : v.filter((x) => x !== id)));
  const chosen = sel.filter((s) => all.some((x) => x.id === s && usable(x)));
  return (
    <Dialog open={open} onClose={onClose} size="md" title={<><ScanSearch size={16} aria-hidden="true" /> Refine volume snapshot</>}
      description={selection ? `Run processing steps now on ${fmtNum(itemIds!.length)} selected item${itemIds!.length === 1 ? '' : 's'}.`
        : 'Run processing steps now on this evidence. Every step can be repeated safely, is audited and is recorded with its settings in the reports.'}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={start.isPending} disabled={!chosen.length} onClick={() => start.mutate()} data-testid="refine-start">
          Run {chosen.length} step{chosen.length === 1 ? '' : 's'}</Button></>}>
      <div className="rec-steps" data-testid="refine-dialog">
        {all.map((s) => (
          <div key={s.id} className={cx('rec-step', !usable(s) && 'is-off')}>
            <Checkbox checked={chosen.includes(s.id)} disabled={!usable(s)} onChange={(on) => toggle(s.id, on)} label={<b>{s.label}</b>} />
            <div className="ui-small ui-muted rec-step__help">{STEP_HELP[s.id] ?? ''}{!usable(s) ? (selection && !s.selection ? ' Runs on the whole evidence only.' : ' Needs a disk image.') : ''}</div>
            {s.id === 'metadata_carving' && chosen.includes(s.id) && (
              <div className="rec-step__opts">
                <PillSelect label="Search area" size="sm" value={scope} onChange={(v) => setScope(v as 'unallocated' | 'all')}
                  options={[{ value: 'unallocated', label: 'Unallocated space' }, { value: 'all', label: 'Whole volume (thorough, slower)' }]} />
                <Checkbox checked={slack} onChange={setSlack} label="Also directory index slack (NTFS)" />
              </div>
            )}
          </div>
        ))}
        {steps.isLoading && <div className="ui-small ui-muted">Loading steps…</div>}
        {start.error && <ImgNote tone="alert">{(start.error as Error).message}</ImgNote>}
      </div>
    </Dialog>
  );
}

export function RefineButton({ cid, evidenceId, itemIds, isImage = true, size = 'sm' }: { cid: string; evidenceId: number; itemIds?: number[]; isImage?: boolean; size?: 'sm' | 'md' }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size={size} variant="secondary" leadingIcon={<FileSearch size={14} />} onClick={(e) => { e.stopPropagation(); setOpen(true); }} data-testid="refine-open">Refine…</Button>
      {open && <RefineDialog cid={cid} evidenceId={evidenceId} itemIds={itemIds} isImage={isImage} open onClose={() => setOpen(false)} />}
    </>
  );
}

/** Analyse bulk bar: refine the checked items (all from one evidence). */
export function RefineSelection({ cid, rows, checked }: { cid: string; rows: ({ id: number; evidence_id: number } | undefined)[]; checked: Set<number> }) {
  const evs = new Set<number>();
  for (const r of rows) if (r && checked.has(r.id)) evs.add(r.evidence_id);
  if (evs.size !== 1) {
    return <Button size="sm" variant="ghost" disabled title="Refine works on items of one evidence at a time" leadingIcon={<FileSearch size={14} />}>Refine…</Button>;
  }
  return <RefineButton cid={cid} evidenceId={[...evs][0]} itemIds={[...checked]} />;
}

const RUN_TONE: Record<string, StatusTone> = { done: 'success', running: 'info', queued: 'neutral', failed: 'alert', cancelled: 'warn' };

/** History of refine runs of an evidence (polls while one runs). */
export function RefineRuns({ cid, evidenceId }: { cid: string; evidenceId: number }) {
  const q = useQuery({
    queryKey: ['case', cid, 'refine-runs', evidenceId], queryFn: () => recApi.runs(cid, evidenceId), retry: false, meta: { silent: true },
    refetchInterval: (qq) => ((qq.state.data as { runs: RefineRun[] } | undefined)?.runs.some((r) => r.status === 'queued' || r.status === 'running') ? 2000 : false),
  });
  const runs = q.data?.runs ?? [];
  if (!runs.length) return null;
  return (
    <div className="rec-runs" data-testid="refine-runs">
      <div className="ui-micro ui-muted img-sec__sub"><History size={12} aria-hidden="true" /> Refine runs</div>
      <ol className="img-hist">
        {runs.slice(0, 8).map((r) => (
          <li key={r.id}>
            <Badge tone={RUN_TONE[r.status] ?? 'neutral'} size="sm" variant="soft">{r.status}{r.job && r.status === 'running' && r.job.total ? ` ${Math.round((100 * r.job.done) / r.job.total)}%` : ''}</Badge>{' '}
            <span className="ui-small">{r.step_labels.map((s) => s.split(' (')[0]).join(' · ')}</span>
            {r.items ? <span className="ui-small ui-muted"> · {fmtNum(r.items)} selected items</span> : null}
            <span className="ui-small ui-muted"> · {fmtDate(r.finished_at ?? r.created_at)}{r.actor ? ` · ${r.actor}` : ''}</span>
            {r.job?.message && r.status !== 'done' && <span className="ui-small ui-muted"> · {r.job.message}</span>}
          </li>
        ))}
      </ol>
    </div>
  );
}

/** Overview card body: counts by signature / deleted-file status. */
export function RecoveryCounts({ data, onOpen }: { data: RecoverySummary; onOpen?: (filters: Record<string, unknown>) => void }) {
  const sig = data.signature.filter((s) => s.count);
  const del = data.deleted.filter((s) => s.count);
  return (
    <div className="rec-counts" data-testid="recovery-counts">
      {sig.length > 0 && <div className="rec-counts__grp"><div className="ui-micro ui-muted">Signature analysis</div>
        {sig.map((s) => <button key={s.status} type="button" className="rec-counts__row" onClick={() => onOpen?.({ sig_status: [s.status] })} title={SIG_HELP[s.status]}>
          <SigBadge status={s.status} /><b className="ui-tnum">{fmtNum(s.count)}</b></button>)}</div>}
      {del.length > 0 && <div className="rec-counts__grp"><div className="ui-micro ui-muted">Deleted files</div>
        {del.map((s) => <button key={s.status} type="button" className="rec-counts__row" data-status={s.status} onClick={() => onOpen?.({ deleted_status: [s.status] })}>
          <DelBadge status={s.status} /><b className="ui-tnum">{fmtNum(s.count)}</b></button>)}</div>}
      {data.metacarved > 0 && <div className="rec-counts__grp"><div className="ui-micro ui-muted">Metadata carving</div>
        <button type="button" className="rec-counts__row" onClick={() => onOpen?.({ metacarved: true })}><Badge tone="lavender" size="sm" variant="soft" caps={false}>Recovered entries</Badge><b className="ui-tnum">{fmtNum(data.metacarved)}</b></button></div>}
    </div>
  );
}
