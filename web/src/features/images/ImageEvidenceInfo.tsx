// Disk-image evidence: verification status + volumes (Processor dashboard rows) and the full image panel
// (Examiner Evidence page): acquisition info, stored vs verified hashes, verify history, segments.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { HardDrive, Layers, ShieldCheck, TriangleAlert } from 'lucide-react';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { Badge, Button, Card, cx } from '../../ui';
import { FORMAT_LABEL, fsLabel, imgApi, storedHashes, toIso, volumeName, type EvidenceImage, type ImageVolume } from './api';
import { AcquisitionRows, PROFILES, verifyEstimate } from './ImageEvidenceStep';
import { HashRows, ImgNote, Kv, VERIFY_LABEL, VerifyBadge } from './parts';
import { RefineButton, RefineRuns } from './recovery';
import { CarveReport } from './carving';
import './images.css';

export const imageKey = (cid: string, evidenceId: number) => ['case', cid, 'evimage', evidenceId] as const;

/** GET /evidence/{id}/image — null for folder evidence. Polls while a verification runs. */
export function useEvidenceImage(cid: string, evidenceId: number | null | undefined, enabled = true) {
  return useQuery({
    queryKey: imageKey(cid, evidenceId ?? -1),
    queryFn: () => imgApi.image(cid, evidenceId!),
    enabled: enabled && evidenceId != null && !!cid,
    staleTime: 5 * 60_000,
    retry: false,
    meta: { silent: true },
    refetchInterval: (q) => {
      const d = q.state.data as EvidenceImage | null | undefined;
      const j = d?.verify_job;
      return d && (d.verify_status === 'running' || (j && (j.status === 'running' || j.status === 'queued'))) ? 2000 : false;
    },
  });
}

/** Evidence rows from older servers have no `kind`; image ingest marks `kind: 'image'` or `options.image_profile`. */
export function looksLikeImage(e: { kind?: string | null; options?: Record<string, unknown> | null; source_root?: string | null }): boolean | null {
  if (e.kind) return e.kind === 'image';
  if (e.options && 'image_profile' in e.options) return true;
  if (e.source_root && /\.(e01|ex01|s01|dd|raw|img|001|vmdk|vhdx?|qcow2?)$/i.test(e.source_root)) return true;
  return null; // unknown → ask the server
}

function useVerify(cid: string, evidenceId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => imgApi.verify(cid, evidenceId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: imageKey(cid, evidenceId) });
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'pstatus' || (q.queryKey[0] === 'case' && q.queryKey[2] === 'jobs') });
    },
  });
}

const volState = (v: ImageVolume, scanned: boolean) =>
  v.included === false ? <Badge tone="neutral" size="sm" variant="outline">Excluded</Badge>
    : v.encrypted && !v.unlocked ? <Badge tone="warn" size="sm" title={v.error || 'Encrypted — no working recovery key or password was supplied'}>Locked</Badge>
      : v.error ? <Badge tone="warn" size="sm" title={v.error}>Not read</Badge>
        : v.processed || (v.processed == null && scanned) ? <Badge tone="success" size="sm" variant="soft">Read</Badge>
          : <Badge tone="neutral" size="sm" variant="soft">Pending</Badge>;

function VolumesList({ img }: { img: EvidenceImage }) {
  const counts = img.volumes.some((v) => v.items != null || v.listed_only != null || v.deleted != null);
  return (
    <div className="img-tablewrap">
      <table className="img-table img-table--dense">
        <thead><tr><th>Volume</th><th>Size</th><th>File system</th><th>State</th>{counts && <><th className="is-num">Items</th><th className="is-num">Listed only</th><th className="is-num">Deleted</th></>}</tr></thead>
        <tbody>
          {img.volumes.filter((v) => v.id).map((v) => (
            <tr key={v.id} className={cx(v.included === false && 'is-off')}>
              <td><span className="img-vol__name">{volumeName(v)}</span>{v.error && <div className="ui-small img-warntext">{v.error}</div>}</td>
              <td className="ui-tnum">{fmtBytes(v.size)}</td>
              <td>{v.fs_type ? fsLabel(v.fs_type) : <span className="ui-muted">—</span>}{v.encrypted ? <span className="ui-small ui-muted"> · {v.encrypted === 'luks' ? 'LUKS' : 'BitLocker'}</span> : null}</td>
              <td>{volState(v, !!img.scan_complete)}</td>
              {counts && <>
                <td className="is-num ui-tnum">{v.items != null ? fmtNum(v.items) : '—'}</td>
                <td className="is-num ui-tnum">{v.listed_only != null ? fmtNum(v.listed_only) : '—'}</td>
                <td className="is-num ui-tnum">{v.deleted != null ? fmtNum(v.deleted) : '—'}</td>
              </>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Small status badge for an evidence row (renders nothing for folder evidence). */
export function ImageEvidenceBadge({ cid, evidenceId, hint }: { cid: string; evidenceId: number; hint?: boolean | null }) {
  const q = useEvidenceImage(cid, evidenceId, hint !== false);
  if (!q.data) return null;
  const j = q.data.verify_job;
  const run = !!j && (j.status === 'running' || j.status === 'queued');
  return <span className="img-rowbadges"><Badge tone="lavender" size="sm" variant="soft" icon={<HardDrive size={11} />}>Disk image</Badge><VerifyBadge status={run ? 'running' : q.data.verify_status} progress={run && j!.total ? j!.done / j!.total : null} /></span>;
}

export function ImageEvidenceInfo({ cid, evidenceId, variant = 'compact', canVerify = true, hint }: {
  cid: string; evidenceId: number; variant?: 'compact' | 'full'; canVerify?: boolean; hint?: boolean | null;
}) {
  const q = useEvidenceImage(cid, evidenceId, hint !== false);
  const verify = useVerify(cid, evidenceId);
  const img = q.data;
  if (!img) return null;
  const vr = img.verify_result || {};
  const a = img.acquisition || {};
  const sh = { ...storedHashes(img), ...Object.fromEntries(Object.entries(vr.stored || {}).filter(([, v]) => v)) };
  const stored = { MD5: sh.md5, 'SHA-1': sh.sha1, 'SHA-256': sh.sha256 };
  const computed = { MD5: vr.computed?.md5, 'SHA-1': vr.computed?.sha1, 'SHA-256': vr.computed?.sha256 };
  const job = img.verify_job;
  const running = img.verify_status === 'running' || (!!job && (job.status === 'running' || job.status === 'queued'));
  const status = running ? 'running' : img.verify_status;
  const progress = vr.progress ?? (running && job && job.total ? job.done / job.total : null);
  const scan = img.notes?.scan;
  const vols = img.volumes.filter((v) => v.id);
  const included = vols.filter((v) => v.included !== false).length;
  const processed = vols.some((v) => v.processed != null) ? vols.filter((v) => v.processed).length
    : img.scan_complete ? vols.filter((v) => v.included !== false && !(v.encrypted && !v.unlocked)).length : 0;
  const sumVol = (k: 'listed_only' | 'deleted') => (vols.some((v) => v[k] != null) ? vols.reduce((s, v) => s + (v[k] || 0), 0) : null);
  const listed = img.listed_only ?? scan?.listed_only_total ?? scan?.listed_only ?? sumVol('listed_only');
  const deleted = img.deleted ?? scan?.deleted_total ?? scan?.deleted ?? sumVol('deleted');
  const profile = PROFILES.find((p) => p.id === img.profile);
  const verifyBtn = canVerify && (
    <Button size="sm" variant={status === 'not_run' ? 'primary' : 'secondary'} leadingIcon={<ShieldCheck size={14} />} loading={verify.isPending}
      disabled={running} onClick={(e) => { e.stopPropagation(); verify.mutate(); }}
      title={`Re-read the whole image (${verifyEstimate(img.media_size)}) and compare with the stored acquisition hash`}>
      {status === 'not_run' ? 'Verify now' : running ? 'Verifying…' : 'Verify again'}
    </Button>
  );
  const verifyLine = (
    <div className="img-verify">
      <VerifyBadge status={status} progress={progress} size="md" />
      <span className="ui-small ui-muted">
        {status === 'not_run' ? 'Not re-verified by this tool.'
          : running ? `Re-hashing the full image · ${verifyEstimate(img.media_size)} in total`
            : status === 'no_stored_hash' ? 'The image records no acquisition hash — computed hash recorded for reference.'
              : status === 'error' ? (vr.error || job?.message || 'Verification could not be completed.')
                : vr.finished_at ? `${fmtDate(toIso(vr.finished_at))}${vr.by ? ` · ${vr.by}` : ''}${vr.seconds != null ? ` · took ${vr.seconds < 1 ? '<1' : Math.round(vr.seconds)} s` : ''}` : ''}
      </span>
      {verifyBtn}
    </div>
  );
  const mismatch = status === 'mismatch' && (
    <ImgNote tone="alert" icon={<TriangleAlert size={15} />}>
      The hash computed by this tool differs from the hash stored at acquisition. The image may have been altered or damaged after acquisition — establish why before relying on it.
    </ImgNote>
  );
  if (variant === 'compact') {
    return (
      <div className="img-compact" data-testid="image-info">
        {verifyLine}
        {mismatch}
        {verify.error && <ImgNote tone="alert">{(verify.error as Error).message}</ImgNote>}
        <div className="img-compact__facts ui-small">
          <span><HardDrive size={13} aria-hidden="true" /> {FORMAT_LABEL[img.format] || img.format} · {fmtBytes(img.media_size)} · {fmtNum(img.segments.length)} segment{img.segments.length === 1 ? '' : 's'}</span>
          <span><Layers size={13} aria-hidden="true" /> {fmtNum(processed)} of {fmtNum(included)} volume{included === 1 ? '' : 's'} processed</span>
          {profile && <span>Profile: <b>{profile.name}</b></span>}
          {listed != null && <span><b className="ui-tnum">{fmtNum(listed)}</b> listed only</span>}
          {deleted != null && <span><b className="ui-tnum">{fmtNum(deleted)}</b> deleted entries</span>}
        </div>
        <VolumesList img={img} />
      </div>
    );
  }
  const hist = vr.history || [];
  const computedAny = Object.values(computed).some(Boolean);
  return (
    <div className="img-full" data-testid="image-panel">
      {verifyLine}
      {mismatch}
      {verify.error && <ImgNote tone="alert">{(verify.error as Error).message}</ImgNote>}
      <div className="img-two">
        <div>
          <div className="ui-micro ui-muted img-sec__sub">Image</div>
          <Kv rows={[
            ['Format', FORMAT_LABEL[img.format] || img.format],
            ['Media size', `${fmtBytes(img.media_size)} (${fmtNum(img.media_size)} bytes)`],
            ['Path', <span key="p" className="ui-mono img-break">{img.image_path}</span>],
            ['Profile', profile?.name || img.profile || '—'],
            ['Listed only', listed != null ? fmtNum(listed) : '—'],
            ['Deleted entries', deleted != null ? fmtNum(deleted) : '—'],
          ]} />
          <div className="ui-micro ui-muted img-sec__sub">Acquisition</div>
          <AcquisitionRows a={a} />
        </div>
        <div>
          <div className="ui-micro ui-muted img-sec__sub">Stored at acquisition</div>
          <HashRows rows={Object.entries(stored)} />
          <div className="ui-micro ui-muted img-sec__sub">Computed by this tool</div>
          {computedAny ? <HashRows rows={Object.entries(computed)} compare={stored} /> : <span className="ui-small ui-muted">Not re-verified by this tool.</span>}
          {img.verification_statement && <div className="ui-small ui-muted img-statement">Report statement: “{img.verification_statement}”</div>}
          {hist.length > 0 && (
            <>
              <div className="ui-micro ui-muted img-sec__sub">Verification history</div>
              <ol className="img-hist">
                {hist.map((h, i) => <li key={i}><span className={cx('img-hist__st', h.status === 'mismatch' && 'is-ne')}>{VERIFY_LABEL[h.status] || h.status}</span> <span className="ui-tnum">{fmtDate(toIso(h.at))}</span>{h.by && <span className="ui-muted"> · {h.by}</span>}{h.message && <span className="ui-muted"> · {h.message}</span>}</li>)}
              </ol>
            </>
          )}
        </div>
      </div>
      <div className="ui-micro ui-muted img-sec__sub">Volumes</div>
      <VolumesList img={img} />
      <details className="img-segs" open={img.segments.length <= 4}>
        <summary className="ui-small">{fmtNum(img.segments.length)} segment file{img.segments.length === 1 ? '' : 's'}</summary>
        <ol>{img.segments.map((s) => <li key={s} className="ui-mono">{s}</li>)}</ol>
      </details>
    </div>
  );
}

/** Examiner Evidence page: one card per disk-image evidence (renders nothing for folder evidence). */
export function ImageEvidenceCard({ cid, evidence, canVerify = true }: {
  cid: string; evidence: { id: number; label: string; kind?: string | null; source_root?: string | null; options?: Record<string, unknown> | null }; canVerify?: boolean;
}) {
  const hint = looksLikeImage(evidence);
  const q = useEvidenceImage(cid, evidence.id, hint !== false);
  if (!q.data) return null;
  return (
    <Card title={<>Disk image · #{evidence.id} {evidence.label}</>} subtitle="Acquisition details, stored and re-computed hashes, volumes and segment files"
      action={<span className="img-rowbadges">{canVerify && <RefineButton cid={cid} evidenceId={evidence.id} />}<Badge tone="lavender" size="sm" variant="soft" icon={<HardDrive size={11} />}>{q.data.format.toUpperCase()}</Badge></span>}>
      <ImageEvidenceInfo cid={cid} evidenceId={evidence.id} variant="full" canVerify={canVerify} hint={hint} />
      <RefineRuns cid={cid} evidenceId={evidence.id} />
      <CarveReport cid={cid} evidenceId={evidence.id} canRun={canVerify} />
    </Card>
  );
}
