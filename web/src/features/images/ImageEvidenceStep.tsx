// Processor wizard: disk-image source detail — probe summary, acquisition info, volumes (include / unlock),
// processing profile, integrity verification, shadow copies and native storage.
import { useId } from 'react';
import { KeyRound, Lock, LockOpen, RefreshCw, TriangleAlert, LoaderCircle, Info } from 'lucide-react';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { Badge, Button, Checkbox, StatNumber, Toggle, cx } from '../../ui';
import {
  FORMAT_LABEL, fsLabel, storedHashes, toIso, volumeName,
  type Acquisition, type ImageOptions, type ImageProbe, type ImageProfile, type ImageVolume, type StoreProfile,
} from './api';
import { HashRows, ImgNote, Kv } from './parts';
import { CarveOptionsPanel, carveOptionsOut } from './carving';
import './images.css';

export interface ImageDraft {
  probe: ImageProbe | null;
  options: ImageOptions;
  /** per locked volume: BitLocker recovery key or password typed by the examiner (never persisted) */
  keys: Record<string, string>;
  /** volume ids the examiner excluded */
  excluded: string[];
}

export const defaultImageOptions = (): ImageOptions => ({
  image_profile: 'user_first', verify_image: false, include_vss: false, store_natives_profile: 'user', bitlocker_keys: [], hash_system_files: false,
});
export const newImageDraft = (): ImageDraft => ({ probe: null, options: defaultImageOptions(), keys: {}, excluded: [] });

/** Options for POST /cases/{c}/evidence {kind:'image'} (merged over the general processing options). */
export function imageIngestOptions(d: ImageDraft): Record<string, unknown> {
  const keys = Object.values(d.keys).map((k) => k.trim()).filter(Boolean);
  const out: Record<string, unknown> = { ...d.options, bitlocker_keys: [...new Set(keys)] };
  if (d.probe && d.excluded.length) out.volumes = d.probe.volumes.map((v) => v.id).filter((id) => !d.excluded.includes(id));
  if (d.options.image_profile !== 'user_first') delete out.hash_system_files;
  if (d.options.image_profile !== 'full_carve') delete out.carve_options;
  else if (d.options.carve_options) out.carve_options = carveOptionsOut(d.options.carve_options);
  return out;
}

export const PROFILES: { id: ImageProfile; name: string; short: string; text: string; disabled?: boolean }[] = [
  { id: 'triage', name: 'Quick triage', short: 'Fastest look',
    text: 'Lists every file with its file-system details and indexes the text of user files (no OCR, no thumbnails). Windows artifacts (registry, event logs, prefetch, shortcuts, browser history) are parsed. Operating-system and program files and deleted files are listed only.' },
  { id: 'user_first', name: 'User data first', short: 'Recommended',
    text: 'Fully processes user files — documents, e-mail, pictures, archives — and Windows artifacts, and recovers deleted files. Operating-system and program files are listed (name, size, times, location) but not opened: they make up most of a disk and rarely hold evidence.' },
  { id: 'full', name: 'Full', short: 'Everything',
    text: 'Processes every file, including operating-system and program files. Slowest. Use it when the system itself is in question, for example malware or tampering.' },
  { id: 'full_carve', name: 'Full + carving', short: 'Longest run',
    text: 'Full processing plus recovery of files by their content (carving) from unallocated space and file slack: documents, e-mail, pictures, video, audio, archives, system records and Tally data. Carved files are named by their sector, never given an invented name; partial and fragmented files are flagged.' },
];

const STORE: { id: StoreProfile; name: string; text: string }[] = [
  { id: 'user', name: 'User files + artifacts', text: 'Copies user files, artifacts and anything examined into the case. Listed-only system files stay in the image.' },
  { id: 'all', name: 'All files', text: 'Copies every processed file into the case. Largest case folder; fully self-contained.' },
  { id: 'none', name: 'None', text: 'Nothing is copied; the image remains the source and must stay available.' },
];

/** ≈ minutes to re-hash an image at a typical 250 MB/s read speed. */
export function verifyEstimate(bytes: number): string {
  const s = bytes / (250 * 1024 * 1024);
  if (s < 90) return 'about a minute';
  const m = Math.round(s / 60);
  return m < 90 ? `about ${m} minutes` : `about ${(m / 60).toFixed(1)} hours`;
}

/** Acquisition dates are recorded by the imaging tool, often as free text ("Fri Dec 18 13:26:31 2026", no zone): show those verbatim. */
export const acqWhen = (v: Acquisition['acquisition_date']) =>
  typeof v === 'string' && !/^\d{4}-\d{2}-\d{2}T/.test(v) && !/^\d+(\.\d+)?$/.test(v) ? `${v} (as recorded)` : fmtDate(toIso(v as string | number | null | undefined));

export function AcquisitionRows({ a }: { a: Acquisition }) {
  const rows: [string, React.ReactNode][] = [];
  const add = (k: string, v: unknown) => { if (v !== null && v !== undefined && v !== '') rows.push([k, String(v)]); };
  add('Examiner', a.examiner);
  add('Case number', a.case_number);
  add('Evidence number', a.evidence_number);
  if (a.acquisition_date) rows.push(['Acquired', acqWhen(a.acquisition_date)]);
  if (a.system_date) rows.push(['System date', acqWhen(a.system_date)]);
  add('Tool', [a.acquisition_software, a.acquisition_software_version].filter(Boolean).join(' ') || null);
  add('Acquired on', a.acquisition_os);
  add('Device', [a.model, a.serial_number && `S/N ${a.serial_number}`, a.device_label].filter(Boolean).join(' · ') || null);
  add('Media type', a.media_type);
  add('Sector size', a.sector_size ? `${a.sector_size} bytes` : null);
  add('Description', a.description);
  add('Notes', a.notes);
  if (a.error_ranges && a.error_ranges.length) rows.push(['Read errors', <span key="e" className="img-alerttext">{fmtNum(a.error_ranges.length)} sector range{a.error_ranges.length > 1 ? 's' : ''} recorded as unreadable at acquisition</span>]);
  if (!rows.length) return <div className="ui-small ui-muted">No acquisition details are recorded in this image format (raw images carry none).</div>;
  return <Kv rows={rows} />;
}

function VolumeRow({ v, included, onInclude, keyVal, onKey }: {
  v: ImageVolume; included: boolean; onInclude: (on: boolean) => void; keyVal: string; onKey: (s: string) => void;
}) {
  const id = useId();
  const locked = !!v.encrypted && !v.unlocked;
  return (
    <>
      <tr className={cx(!included && 'is-off', locked && included && 'has-key')}>
        <td><Checkbox checked={included} onChange={onInclude} aria-label={`Include ${volumeName(v)}`} /></td>
        <td>
          <div className="img-vol__name">{volumeName(v)}</div>
          <div className="ui-small ui-muted">{[v.scheme !== 'none' ? v.scheme.toUpperCase() : 'No partition table', v.type && !/^[0-9a-f-]{36}$/i.test(v.type) ? v.type : null, v.label].filter(Boolean).join(' · ')}</div>
        </td>
        <td className="ui-tnum img-nowrap">{fmtBytes(v.size)}</td>
        <td>
          <div>{v.fs_type ? fsLabel(v.fs_type) : <span className="ui-muted">{locked ? 'Hidden by encryption' : 'Not recognised'}</span>}</div>
          <div className="img-vol__enc">
            {!v.encrypted ? <span className="ui-small ui-muted">Not encrypted</span>
              : locked ? <Badge tone="warn" size="sm" icon={<Lock size={11} />}>{v.encrypted === 'luks' ? 'LUKS' : 'BitLocker'} · locked</Badge>
                : <Badge tone="success" size="sm" variant="soft" icon={<LockOpen size={11} />}>{v.encrypted === 'luks' ? 'LUKS' : 'BitLocker'} · unlocked</Badge>}
          </div>
        </td>
      </tr>
      {locked && included && (
        <tr className="img-vol__keyrow">
          <td />
          <td colSpan={3}>
            <div className="img-vol__key">
              <label className="ui-small" htmlFor={id}><KeyRound size={13} aria-hidden="true" /> Recovery key or password</label>
              <input id={id} className="img-input is-mono" type="password" autoComplete="off" value={keyVal} onChange={(e) => onKey(e.target.value)}
                placeholder="123456-123456-… (48 digits) or password" />
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

export function ImageEvidenceStep({ draft, onChange, probing, error, onReprobe }: {
  draft: ImageDraft; onChange: (d: ImageDraft) => void; probing?: boolean; error?: string | null; onReprobe?: () => void;
}) {
  const p = draft.probe;
  const o = draft.options;
  const setOpt = (patch: Partial<ImageOptions>) => onChange({ ...draft, options: { ...o, ...patch } });
  const nameId = useId();

  if (probing) return <div className="img-probing" role="status"><LoaderCircle size={16} className="img-spin" /> Reading the image — format, segments, partitions…</div>;
  if (error || !p) {
    return (
      <div className="img-stack">
        <ImgNote tone="alert" icon={<TriangleAlert size={15} />}>{error || 'The image has not been read yet.'}</ImgNote>
        {onReprobe && <div><Button size="sm" variant="secondary" leadingIcon={<RefreshCw size={14} />} onClick={onReprobe}>Read again</Button></div>}
      </div>
    );
  }
  const stored = storedHashes(p);
  const hasStored = !!(stored.md5 || stored.sha1 || stored.sha256);
  const lockedIncluded = p.volumes.filter((v) => v.encrypted && !v.unlocked && !draft.excluded.includes(v.id));
  const missingKeys = lockedIncluded.filter((v) => !draft.keys[v.id]?.trim());
  const included = p.volumes.filter((v) => !draft.excluded.includes(v.id));
  const vss = p.volumes.filter((v) => v.scheme === 'vss');
  const vols = p.volumes.filter((v) => v.scheme !== 'vss');

  return (
    <div className="img-stack" data-testid="image-step">
      <div className="img-stats">
        <StatNumber size="m" value={p.format.toUpperCase()} label={FORMAT_LABEL[p.format] || 'disk image'} />
        <StatNumber size="m" value={fmtBytes(p.size).split(' ')[0]} unit={fmtBytes(p.size).split(' ')[1]} label="media size" />
        <StatNumber size="m" value={fmtNum(p.segments.length)} label={p.segments.length === 1 ? 'segment' : 'segments'} />
        <StatNumber size="m" value={fmtNum(vols.length)} label={vols.length === 1 ? 'volume' : 'volumes'} />
      </div>
      {p.warnings?.map((w) => <ImgNote key={w} tone="warn" icon={<TriangleAlert size={15} />}>{w}</ImgNote>)}

      <section className="img-sec" aria-label="Acquisition">
        <h4 className="img-sec__title">Acquisition</h4>
        <div className="img-two">
          <AcquisitionRows a={p.acquisition} />
          <div>
            <div className="ui-micro ui-muted img-sec__sub">Stored acquisition hashes</div>
            {hasStored ? <HashRows rows={[['MD5', stored.md5], ['SHA-1', stored.sha1], ['SHA-256', stored.sha256]]} />
              : <div className="ui-small ui-muted">None stored — the image can be hashed, but there is nothing to compare with.</div>}
            {p.segments.length > 1 && (
              <details className="img-segs">
                <summary className="ui-small">{fmtNum(p.segments.length)} segment files</summary>
                <ol>{p.segments.map((s) => <li key={s} className="ui-mono">{s}</li>)}</ol>
              </details>
            )}
          </div>
        </div>
      </section>

      <section className="img-sec" aria-label="Volumes">
        <h4 className="img-sec__title">Volumes <span className="ui-muted ui-tnum">{included.filter((v) => v.scheme !== 'vss').length} of {vols.length} included</span></h4>
        <div className="img-tablewrap">
          <table className="img-table">
            <thead><tr><th aria-label="Include" /><th>Partition</th><th>Size</th><th>File system · encryption</th></tr></thead>
            <tbody>
              {vols.map((v) => (
                <VolumeRow key={v.id} v={v} included={!draft.excluded.includes(v.id)}
                  onInclude={(on) => onChange({ ...draft, excluded: on ? draft.excluded.filter((x) => x !== v.id) : [...draft.excluded, v.id] })}
                  keyVal={draft.keys[v.id] || ''} onKey={(s) => onChange({ ...draft, keys: { ...draft.keys, [v.id]: s } })} />
              ))}
            </tbody>
          </table>
        </div>
        {missingKeys.length > 0 && (
          <ImgNote tone="warn" icon={<Lock size={15} />}>
            {missingKeys.length === 1 ? `${volumeName(missingKeys[0])} is encrypted.` : `${missingKeys.length} volumes are encrypted.`} Without a recovery key or password its files cannot be read — the volume is recorded as locked in the processing report.
          </ImgNote>
        )}
        {vols.length === 0 && <div className="ui-small ui-muted">No partitions or file systems were recognised in this image.</div>}
      </section>

      <section className="img-sec" aria-label="Processing profile">
        <h4 className="img-sec__title" id={nameId}>What to process</h4>
        <div className="img-choices" role="radiogroup" aria-labelledby={nameId}>
          {PROFILES.map((pr) => (
            <button key={pr.id} type="button" role="radio" aria-checked={o.image_profile === pr.id} disabled={pr.disabled}
              className={cx('img-choice', o.image_profile === pr.id && 'is-on')} onClick={() => setOpt({ image_profile: pr.id })}>
              <span className="img-choice__head">
                <span className="img-radio" aria-hidden="true" />
                <b>{pr.name}</b>
                {pr.id === 'user_first' ? <Badge tone="success" size="sm" variant="soft">Default</Badge> : pr.disabled ? <Badge tone="neutral" size="sm" variant="outline">Coming soon</Badge> : <span className="ui-small ui-muted">{pr.short}</span>}
              </span>
              <span className="img-choice__text">{pr.text}</span>
            </button>
          ))}
        </div>
        {o.image_profile === 'full_carve' && (
          <div className="img-sec__sub" data-testid="carve-step">
            <div className="ui-micro ui-muted">Carving</div>
            <CarveOptionsPanel compact value={o.carve_options || {}} onChange={(c) => setOpt({ carve_options: c })} />
          </div>
        )}
        {o.image_profile === 'user_first' && (
          <Toggle size="sm" checked={!!o.hash_system_files} onChange={(v) => setOpt({ hash_system_files: v })} label="Also hash listed-only system files"
            description="Computes MD5/SHA-256 of operating-system and program files without extracting them (for hash-set matching). Adds reading time." />
        )}
      </section>

      <section className="img-sec" aria-label="Integrity and extras">
        <h4 className="img-sec__title">Integrity &amp; extras</h4>
        <div className="img-opt">
          <Checkbox checked={o.verify_image} onChange={(v) => setOpt({ verify_image: v })} label={<b>Verify image integrity</b>} />
          <div className="img-opt__text">
            Re-reads the whole image ({fmtBytes(p.size)}, {verifyEstimate(p.size)}) and compares its hash with the hash stored at acquisition.
            Runs alongside processing, but reads the full disk once more. You can also run it later from the dashboard; until then reports state
            “not re-verified by this tool”.
            {!hasStored && <> <b>This image stores no acquisition hash</b>, so verification can only record a computed hash.</>}
          </div>
        </div>
        <Toggle checked={o.include_vss} onChange={(v) => setOpt({ include_vss: v })} label="Include volume shadow copies"
          description={vss.length ? `${vss.length} shadow cop${vss.length > 1 ? 'ies' : 'y'} found. Earlier versions of files are processed as separate volumes — can find deleted or changed documents, but adds time.`
            : 'Processes Windows “previous versions” snapshots as extra volumes when present. Can find deleted or earlier versions of files; adds time.'} />
      </section>

      <section className="img-sec" aria-label="Copy into case">
        <h4 className="img-sec__title">Copy file contents into the case</h4>
        <div className="img-choices img-choices--3" role="radiogroup" aria-label="Copy file contents into the case">
          {STORE.map((s) => (
            <button key={s.id} type="button" role="radio" aria-checked={o.store_natives_profile === s.id}
              className={cx('img-choice', o.store_natives_profile === s.id && 'is-on')} onClick={() => setOpt({ store_natives_profile: s.id })}>
              <span className="img-choice__head"><span className="img-radio" aria-hidden="true" /><b>{s.name}</b>{s.id === 'user' && <Badge tone="success" size="sm" variant="soft">Default</Badge>}</span>
              <span className="img-choice__text">{s.text}</span>
            </button>
          ))}
        </div>
        {o.store_natives_profile === 'none' && (
          <ImgNote tone="warn" icon={<TriangleAlert size={15} />}>Case not self-contained: previews, exports and reports need this image at its current path. This is recorded in the case.</ImgNote>
        )}
      </section>

      <div className="img-foot ui-small ui-muted"><Info size={13} aria-hidden="true" /> The image is opened read-only and never mounted by the operating system.</div>
    </div>
  );
}
