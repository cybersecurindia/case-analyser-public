// Case Processor › Acquire image… — source → destination & format → case details → review → progress & verification.
// Engine: analyser/acquire (E01 writer, raw split, logical ZIP); docs/validation/acquisition.md.
import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowLeft, ArrowRight, CircleCheck, FileArchive, FolderOpen, HardDrive, Play, ShieldAlert, Square, TriangleAlert, Usb, XCircle,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, Chip, ListRow, PillSelect, ProgressLine, RowList } from '../../ui';
import { useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtNum } from '../../lib/format';
import { Field, KV, NumField, Note, TextArea, TextInput, fmtSecs } from '../../process/bits';
import WizardSteps from '../../process/wizard/WizardSteps';
import { useCaseRows } from '../../process/hooks';
import { acqApi, type AcqJob, type AcquireRequest, type CheckResult, type Drive, type ImageFormat, type Metadata, type SourceKind } from './api';
import './acquire.css';

type StepId = 'source' | 'dest' | 'details' | 'review';
const STEPS: { id: StepId; title: string; hint: string; lead: string }[] = [
  { id: 'source', title: 'Source', hint: 'Disk, volume, files or image', lead: 'Choose what to image. Disks and volumes are opened read-only; connect evidence media through a hardware write-blocker.' },
  { id: 'dest', title: 'Destination & format', hint: 'E01, raw (dd) or logical ZIP', lead: 'Where the image is written and how. The destination must be on a different disk than the source.' },
  { id: 'details', title: 'Case details', hint: 'Stored in the image header', lead: 'Recorded inside the E01 header, in the acquisition log and (optionally) in the case audit trail.' },
  { id: 'review', title: 'Review & start', hint: 'Checks, then acquire', lead: 'The source is read once; MD5, SHA-1 and SHA-256 are computed while reading, then the image is re-read and verified.' },
];

type PickApi = { pick_file?: (title?: string, initial?: string, filter?: string) => Promise<string | null> };

const KIND_LABEL: Record<SourceKind, string> = {
  device: 'Physical disk', volume: 'Logical volume', logical: 'Files and folders (logical)', file: 'File treated as a device', image: 'Existing image (convert / re-verify)',
};

function driveTitle(d: Drive): string {
  if (d.kind === 'volume') return `${d.name}${d.label ? ` (${d.label})` : ''}`;
  return d.model ? `${d.model}` : d.name;
}

export default function AcquireWizard({ onClose, caseId }: { onClose: () => void; caseId?: string | null }) {
  const desk = useDesktop();
  const [idx, setIdx] = useState(0);
  const [kind, setKind] = useState<SourceKind>('device');
  const [path, setPath] = useState('');
  const [paths, setPaths] = useState<string[]>([]);
  const [pathDraft, setPathDraft] = useState('');
  const [drive, setDrive] = useState<Drive | null>(null);
  const [fmt, setFmt] = useState<ImageFormat>('e01');
  const [dest, setDest] = useState('');
  const [name, setName] = useState('');
  const [segMb, setSegMb] = useState(2048);
  const [level, setLevel] = useState(6);
  const [retries, setRetries] = useState(2);
  const [verify, setVerify] = useState(true);
  const [sector, setSector] = useState(512);
  const [zipComp, setZipComp] = useState<'stored' | 'deflate'>('stored');
  const [meta, setMeta] = useState<Metadata>(() => {
    let examiner = '';
    try { examiner = localStorage.getItem('ca.examiner') || ''; } catch { /* ignore */ }
    return { case_number: '', evidence_number: '', examiner, description: '', notes: '' };
  });
  const [addCase, setAddCase] = useState<string>(caseId || '');
  const [addEvidence, setAddEvidence] = useState(!!caseId);
  const [check, setCheck] = useState<CheckResult | null>(null);
  const [checking, setChecking] = useState(false);
  const [ack, setAck] = useState(false);
  const [startErr, setStartErr] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);

  const src = useQuery({ queryKey: ['acq-sources'], queryFn: acqApi.sources, staleTime: 15_000, meta: { silent: true } });
  const { rows: cases } = useCaseRows(30);

  useEffect(() => { if (kind === 'logical') setFmt('zip'); else if (fmt === 'zip') setFmt('e01'); }, [kind, fmt]);

  const request: AcquireRequest = useMemo(() => ({
    source: kind === 'logical' ? { kind, paths } : { kind, path, info: drive ? { model: drive.model, serial: drive.serial, bus: drive.bus, removable: drive.removable, partitions: drive.partitions } : undefined },
    format: fmt, dest_dir: dest.trim(), name: name.trim(), segment_size_mb: segMb, compression_level: level, retries, verify,
    sector_size: kind === 'file' ? sector : null, zip_compression: zipComp, metadata: meta,
    case: { id: addCase || null, add_as_evidence: !!addCase && addEvidence, label: meta.evidence_number || name.trim() || null },
    acknowledge_warnings: ack,
  }), [kind, paths, path, drive, fmt, dest, name, segMb, level, retries, verify, sector, zipComp, meta, addCase, addEvidence, ack]);

  const step = STEPS[idx].id;
  const stepErr = (s: StepId): string | null => {
    if (s === 'source') {
      if (kind === 'logical' ? !paths.length : !path.trim()) return 'Choose a source.';
    }
    if (s === 'dest') {
      if (!dest.trim()) return 'Choose a destination folder.';
      if (!name.trim()) return 'Give the image a file name.';
    }
    return null;
  };
  const err = stepErr(step);

  // run the server-side checks when the review step opens
  useEffect(() => {
    if (step !== 'review') return;
    let off = false;
    setChecking(true);
    setCheck(null);
    setAck(false);
    acqApi.check({ ...request, acknowledge_warnings: false })
      .then((r) => { if (!off) setCheck(r); })
      .catch((e) => { if (!off) setCheck({ source_size: null, problems: [(e as Error).message], warnings: [] }); })
      .finally(() => { if (!off) setChecking(false); });
    return () => { off = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step]);

  const pickFolder = async (set: (p: string) => void, title: string) => {
    const p = await desk.api?.pick_folder(title);
    if (p) set(p);
  };
  const pickFile = async (set: (p: string) => void, title: string) => {
    const api = desk.api as unknown as PickApi | null;
    const p = await api?.pick_file?.(title);
    if (p) set(p);
  };

  const start = async () => {
    setStartErr(null);
    try {
      if (meta.examiner.trim()) { try { localStorage.setItem('ca.examiner', meta.examiner.trim()); } catch { /* ignore */ } }
      const r = await acqApi.start({ ...request, acknowledge_warnings: true });
      setJobId(r.job_id);
    } catch (e) { setStartErr((e as Error).message); }
  };

  if (jobId) return <RunView jobId={jobId} onClose={onClose} onNew={() => { setJobId(null); setIdx(0); setName(''); }} />;

  const pickDrive = (d: Drive) => { setDrive(d); setPath(d.path); if (!name) setName((meta.evidence_number || d.name).replace(/[\\/:*?"<>|]/g, '_')); };
  const blocking = (check?.problems.length || 0) > 0;
  const needAck = (check?.warnings.length || 0) > 0;

  return (
    <div className="pp-page pp-wiz acq">
      <header className="pp-pagehead">
        <div className="pp-pagehead__titles">
          <div className="ui-micro ui-muted">Acquire image</div>
          <h1 className="ui-display-m pp-pagehead__title">{STEPS[idx].title}</h1>
          <p className="pp-pagehead__lead">{STEPS[idx].lead}</p>
        </div>
        <Button variant="ghost" leadingIcon={<ArrowLeft size={15} />} onClick={onClose}>Cancel</Button>
      </header>
      <WizardSteps current={idx} steps={STEPS.map((s) => ({ id: s.id, label: s.title, hint: s.hint }))}
        reachable={(i) => i < idx || (i === idx + 1 && !err)} onPick={setIdx} />

      <div className="pp-wiz__body">
        {step === 'source' && (
          <div className="pp-stack">
            {src.data && (
              <Note tone={src.data.elevated ? 'ok' : 'warn'} icon={src.data.elevated ? <CircleCheck size={16} /> : <ShieldAlert size={16} />}>{src.data.note}</Note>
            )}
            <Card title="What to image" padding="md">
              <div className="acq-kinds" role="radiogroup" aria-label="Source type">
                {(['device', 'volume', 'logical', 'image', 'file'] as SourceKind[]).map((k) => (
                  <button key={k} type="button" role="radio" aria-checked={kind === k} className={`acq-kind ${kind === k ? 'is-on' : ''}`}
                    onClick={() => { setKind(k); setPath(''); setDrive(null); }}>
                    {k === 'device' ? <HardDrive size={17} /> : k === 'volume' ? <Usb size={17} /> : k === 'logical' ? <FolderOpen size={17} /> : <FileArchive size={17} />}
                    <span>{KIND_LABEL[k]}</span>
                  </button>
                ))}
              </div>
            </Card>
            {(kind === 'device' || kind === 'volume') && (
              <Card title={kind === 'device' ? 'Physical disks' : 'Volumes'} subtitle="Detected on this computer" padding="md"
                action={<Button size="sm" variant="ghost" onClick={() => void src.refetch()} loading={src.isFetching}>Refresh</Button>}>
                {src.isError && <Note tone="alert">{(src.error as Error).message}</Note>}
                <RowList aria-label={kind === 'device' ? 'Physical disks' : 'Volumes'} className="pp-rows">
                  {(kind === 'device' ? src.data?.drives : src.data?.volumes)?.map((d, i) => (
                    <ListRow key={d.path} tabIndex={i === 0 ? 0 : -1} title={driveTitle(d)}
                      selected={path === d.path}
                      leading={<span className="acq-radio" aria-hidden="true">{path === d.path ? '●' : '○'}</span>}
                      secondary={<span className="ui-mono">{d.path}</span>}
                      tertiary={[d.serial && `S/N ${d.serial}`, d.bus, d.filesystem, d.partitions?.length ? `${d.partitions.length} partition${d.partitions.length > 1 ? 's' : ''}` : null, d.mounts?.length ? `mounted: ${d.mounts.map((m) => m.mountpoint).join(', ')}` : null].filter(Boolean).join(' · ')}
                      metrics={[fmtBytes(d.size ?? 0), `${d.sector_size || 512} B/sector`]}
                      badge={<span className="pp-chips">
                        {d.system && <Badge tone="alert" size="sm">System disk</Badge>}
                        {d.removable && <Chip tone="cyan" size="sm">Removable</Chip>}
                        {d.read_only_media && <Chip tone="neutral" size="sm">Read-only media</Chip>}
                        {d.readable === false && <Badge tone="warn" size="sm">No access</Badge>}
                      </span>}
                      onClick={() => pickDrive(d)} />
                  ))}
                </RowList>
                {src.data && !(kind === 'device' ? src.data.drives : src.data.volumes).length && <p className="ui-small ui-muted">None detected — type the device path below.</p>}
                <Field label="Device path" hint={src.data?.platform === 'windows' ? 'e.g. \\\\.\\PhysicalDrive1 or \\\\.\\E:' : 'e.g. /dev/sdb, /dev/sdb1, /dev/disk2'} htmlFor="acq-dev">
                  <TextInput id="acq-dev" mono value={path} onChange={(e) => { setPath(e.target.value); setDrive(null); }} />
                </Field>
              </Card>
            )}
            {kind === 'logical' && (
              <Card title="Files and folders" subtitle="Each item keeps its folder structure under its own name in the container" padding="md">
                <div className="acq-paths">
                  {paths.map((p) => (
                    <div key={p} className="acq-path"><span className="ui-mono ui-ellipsis">{p}</span>
                      <Button size="sm" variant="ghost" onClick={() => setPaths(paths.filter((x) => x !== p))}>Remove</Button></div>
                  ))}
                </div>
                <div className="acq-inline">
                  <TextInput mono aria-label="File or folder path" value={pathDraft} placeholder="Full path of a file or folder" onChange={(e) => setPathDraft(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter' && pathDraft.trim()) { setPaths([...paths, pathDraft.trim()]); setPathDraft(''); } }} />
                  <Button variant="secondary" disabled={!pathDraft.trim()} onClick={() => { setPaths([...paths, pathDraft.trim()]); setPathDraft(''); }}>Add</Button>
                  {desk.api && <Button variant="secondary" leadingIcon={<FolderOpen size={15} />} onClick={() => void pickFolder((p) => setPaths((x) => [...x, p]), 'Folder to image')}>Browse…</Button>}
                </div>
              </Card>
            )}
            {(kind === 'image' || kind === 'file') && (
              <Card title={kind === 'image' ? 'Existing image' : 'File'} subtitle={kind === 'image' ? 'E01/Ex01, raw/dd (split), VMDK, VHD/VHDX, QCOW — converted to the format you choose' : 'Read byte for byte as if it were a disk'} padding="md">
                <div className="acq-inline">
                  <TextInput mono aria-label="Path" value={path} placeholder={kind === 'image' ? 'D:\\Images\\suspect.E01' : 'Full path of the file'} onChange={(e) => setPath(e.target.value)} />
                  {desk.api && <Button variant="secondary" leadingIcon={<FolderOpen size={15} />} onClick={() => void pickFile(setPath, 'Choose a file')}>Browse…</Button>}
                </div>
              </Card>
            )}
          </div>
        )}

        {step === 'dest' && (
          <div className="pp-stack">
            <Card title="Destination" padding="md">
              <div className="acq-inline">
                <Field label="Folder" required htmlFor="acq-dest" className="pp-grow">
                  <TextInput id="acq-dest" mono value={dest} onChange={(e) => setDest(e.target.value)} placeholder="E:\\Images" />
                </Field>
                {desk.api && <Button variant="secondary" leadingIcon={<FolderOpen size={15} />} onClick={() => void pickFolder(setDest, 'Image destination')}>Browse…</Button>}
              </div>
              <Field label="Image file name" required hint={fmt === 'e01' ? `${name || 'name'}.E01, .E02 … + ${name || 'name'}.E01.txt (log)` : fmt === 'raw' ? `${name || 'name'}.001, .002 … + log` : `${name || 'name'}.zip + manifest + log`} htmlFor="acq-name">
                <TextInput id="acq-name" mono value={name} onChange={(e) => setName(e.target.value)} />
              </Field>
            </Card>
            <Card title="Format and options" padding="md">
              {kind === 'logical' ? (
                <div className="acq-grid">
                  <Field label="Container"><span>Logical ZIP (ZIP64) with per-file MD5 / SHA-1 / SHA-256 manifest</span></Field>
                  <Field label="Compression">
                    <PillSelect label="ZIP compression" value={zipComp} onChange={(v) => setZipComp(v as 'stored' | 'deflate')}
                      options={[{ value: 'stored', label: 'None (byte-exact copies)' }, { value: 'deflate', label: 'Deflate' }]} />
                  </Field>
                </div>
              ) : (
                <div className="acq-grid">
                  <Field label="Image type">
                    <PillSelect label="Image type" value={fmt} onChange={(v) => setFmt(v as ImageFormat)}
                      options={[{ value: 'e01', label: 'E01 (EnCase / Expert Witness)' }, { value: 'raw', label: 'Raw (dd)' }]} />
                  </Field>
                  <NumField label="Segment size" value={segMb} onChange={setSegMb} min={0} step={512} suffix="MB" width={170} />
                  {fmt === 'e01' && <NumField label="Compression (0–9)" value={level} onChange={(n) => setLevel(Math.max(0, Math.min(9, Math.round(n))))} min={0} max={9} width={150} />}
                  <NumField label="Read retries" value={retries} onChange={(n) => setRetries(Math.max(0, Math.min(20, Math.round(n))))} min={0} max={20} width={130} />
                  {kind === 'file' && <NumField label="Sector size" value={sector} onChange={setSector} min={512} step={512} suffix="B" width={140} />}
                </div>
              )}
              <p className="ui-small ui-muted">{kind === 'logical' ? 'Timestamps (modified / accessed / created) are kept in the ZIP (NTFS extra field, 100 ns) and in the manifest.' : `Segment size 0 = one file. Unreadable sectors are retried ${retries}×, then zero-filled and listed in the log (like FTK Imager).`}</p>
              <Checkbox checked={verify} onChange={setVerify} label="Verify after writing (re-read the image and compare hashes)" />
            </Card>
          </div>
        )}

        {step === 'details' && (
          <div className="pp-stack">
            <Card title="Evidence details" padding="md">
              <div className="acq-grid">
                <Field label="Case number" htmlFor="acq-cn"><TextInput id="acq-cn" value={meta.case_number} onChange={(e) => setMeta({ ...meta, case_number: e.target.value })} /></Field>
                <Field label="Evidence number" htmlFor="acq-en"><TextInput id="acq-en" value={meta.evidence_number} onChange={(e) => setMeta({ ...meta, evidence_number: e.target.value })} /></Field>
                <Field label="Examiner" htmlFor="acq-ex"><TextInput id="acq-ex" value={meta.examiner} onChange={(e) => setMeta({ ...meta, examiner: e.target.value })} /></Field>
              </div>
              <Field label="Unique description" htmlFor="acq-desc"><TextInput id="acq-desc" value={meta.description} onChange={(e) => setMeta({ ...meta, description: e.target.value })} /></Field>
              <Field label="Notes" htmlFor="acq-notes"><TextArea id="acq-notes" rows={3} value={meta.notes} onChange={(e) => setMeta({ ...meta, notes: e.target.value })} /></Field>
            </Card>
            <Card title="Case" subtitle="Optional — record the acquisition in a case's audit trail" padding="md">
              <Field label="Case" htmlFor="acq-case">
                <select id="acq-case" className="pp-input" value={addCase} onChange={(e) => setAddCase(e.target.value)}>
                  <option value="">No case (log and workspace register only)</option>
                  {cases.filter((c) => c.id && !c.error).map((c) => <option key={c.path} value={c.id}>{c.name}</option>)}
                </select>
              </Field>
              <Checkbox checked={addEvidence && !!addCase} disabled={!addCase} onChange={setAddEvidence}
                label="Add the image to this case as evidence when it has been verified" />
            </Card>
          </div>
        )}

        {step === 'review' && (
          <div className="pp-stack">
            <Card title="Summary" padding="md">
              <KV rows={[
                ['Source', <span key="s"><b>{KIND_LABEL[kind]}</b> · <span className="ui-mono">{kind === 'logical' ? paths.join('; ') : path}</span>{drive?.model ? ` · ${drive.model}` : ''}{drive?.serial ? ` · S/N ${drive.serial}` : ''}</span>],
                ['Size', check?.source_size != null ? fmtBytes(check.source_size) : checking ? 'checking…' : '—'],
                ['Output', <span key="o" className="ui-mono">{dest}{dest && !/[\\/]$/.test(dest) ? (dest.includes('\\') ? '\\' : '/') : ''}{name}{fmt === 'e01' ? '.E01' : fmt === 'raw' ? '.001' : '.zip'}</span>],
                ['Format', fmt === 'e01' ? `E01, compression ${level}, segments ${segMb ? `${fmtNum(segMb)} MB` : 'none'}` : fmt === 'raw' ? `Raw (dd), segments ${segMb ? `${fmtNum(segMb)} MB` : 'none'}` : `Logical ZIP, ${zipComp === 'stored' ? 'no compression' : 'deflate'}`],
                ['Hashes', 'MD5, SHA-1, SHA-256 while reading' + (verify ? '; verified by re-reading the image' : '; NOT verified')],
                ['Case number', meta.case_number || '—'], ['Evidence number', meta.evidence_number || '—'], ['Examiner', meta.examiner || '—'],
                ['Case', addCase ? `${cases.find((c) => c.id === addCase)?.name || addCase}${addEvidence ? ' — image added as evidence after verification' : ''}` : 'none'],
              ]} />
            </Card>
            {(kind === 'device' || kind === 'volume') && (
              <Note tone="info" icon={<ShieldAlert size={16} />}>Write-blocker reminder: this tool opens the source read-only, but an operating system may still write to a mounted file system. Use a hardware write-blocker for evidence media.</Note>
            )}
            {check?.problems.map((p) => <Note key={p} tone="alert" icon={<XCircle size={16} />}>{p}</Note>)}
            {check?.warnings.filter((w) => !w.startsWith('Write-blocker')).map((w) => <Note key={w} tone="warn" icon={<TriangleAlert size={16} />}>{w}</Note>)}
            {needAck && !blocking && <Checkbox checked={ack} onChange={setAck} label="I have read these warnings and want to continue" />}
            {startErr && <Note tone="alert">{startErr}</Note>}
          </div>
        )}
      </div>

      <footer className="pp-wiz__foot">
        <Button variant="secondary" leadingIcon={<ArrowLeft size={15} />} onClick={() => setIdx(Math.max(0, idx - 1))} disabled={idx === 0}>Back</Button>
        <span className="ui-small ui-muted ui-tnum">Step {idx + 1} of {STEPS.length}</span>
        <div className="pp-grow" />
        {err && <span className="pp-foot__err" role="status"><TriangleAlert size={15} aria-hidden="true" /> {err}</span>}
        {step !== 'review' ? (
          <Button variant="primary" disabled={!!err} trailingIcon={<ArrowRight size={15} />} onClick={() => setIdx(idx + 1)}>Next: {STEPS[idx + 1].title}</Button>
        ) : (
          <Button variant="accent" size="lg" leadingIcon={<Play size={16} />} disabled={checking || blocking || (needAck && !ack)} onClick={() => void start()}>Start acquisition</Button>
        )}
      </footer>
    </div>
  );
}

const STATUS_BADGE: Record<string, { tone: 'success' | 'alert' | 'warn' | 'info' | 'neutral'; text: string }> = {
  queued: { tone: 'info', text: 'Starting' }, running: { tone: 'info', text: 'Running' },
  verified: { tone: 'success', text: 'Verified' }, acquired: { tone: 'warn', text: 'Acquired — not verified' },
  verification_failed: { tone: 'alert', text: 'Verification FAILED' }, failed: { tone: 'alert', text: 'Failed' },
  cancelled: { tone: 'neutral', text: 'Cancelled' },
};

export function RunView({ jobId, onClose, onNew }: { jobId: string; onClose: () => void; onNew: () => void }) {
  const desk = useDesktop();
  const q = useQuery({
    queryKey: ['acq-job', jobId], queryFn: () => acqApi.job(jobId),
    refetchInterval: (qq) => (qq.state.data && !['queued', 'running', 'finalising'].includes((qq.state.data as AcqJob).status) ? false : 700),
  });
  const j = q.data;
  const r = j?.record;
  const p = j?.progress;
  const live = !j || ['queued', 'running', 'finalising'].includes(j.status);
  const b = STATUS_BADGE[j?.status || 'queued'] || { tone: 'neutral', text: j?.status };
  const pct = p && p.total ? Math.min(100, (p.done / p.total) * 100) : 0;
  const reveal = (path?: string) => { if (path) void desk.api?.reveal(path); };
  return (
    <div className="pp-page acq">
      <header className="pp-pagehead">
        <div className="pp-pagehead__titles">
          <div className="ui-micro ui-muted">Acquire image · {j?.request.name}</div>
          <h1 className="ui-display-m pp-pagehead__title">{live ? (p?.phase === 'verifying' ? 'Verifying image…' : 'Acquiring…') : 'Acquisition finished'}</h1>
          <p className="pp-pagehead__lead ui-mono">{j?.request.source.kind === 'logical' ? j?.request.source.paths?.join('; ') : j?.request.source.path} → {j?.request.dest_dir}</p>
        </div>
        <Badge tone={b.tone} size="md">{b.text}</Badge>
      </header>
      <div className="pp-stack">
        {live && (
          <Card padding="md" title={p?.phase === 'verifying' ? 'Verification (re-reading the image)' : 'Reading the source'}>
            <ProgressLine value={pct} max={100} valueText={`${pct.toFixed(1)} %`} tone="lime" thickness={8} aria-label="Progress" />
            <KV rows={[
              ['Done', p ? `${fmtBytes(p.done)} of ${fmtBytes(p.total)}` : 'starting…'],
              ['Speed', p ? `${fmtBytes(p.rate)}/s` : '—'], ['Time left', p?.eta != null ? fmtSecs(p.eta) : '—'],
              ...(p?.bad_sectors ? [['Unreadable sectors', fmtNum(p.bad_sectors)] as [string, string]] : []),
              ...(p?.current ? [['Current file', <span key="c" className="ui-mono">{p.current}</span>] as [string, JSX.Element]] : []),
            ]} />
            <Button variant="secondary" leadingIcon={<Square size={14} />} onClick={() => void acqApi.cancel(jobId)}>Cancel</Button>
          </Card>
        )}
        {r && (
          <>
            {r.error && <Note tone="alert">{r.error}</Note>}
            {r.verification?.result === 'mismatch' && <Note tone="alert">The image read back does NOT match the acquisition hashes. Do not rely on this image; re-acquire it.</Note>}
            <Card title="Hashes" padding="md">
              <table className="acq-hashes">
                <thead><tr><th>Algorithm</th><th>Acquisition</th><th>Verification</th><th /></tr></thead>
                <tbody>
                  {(['md5', 'sha1', 'sha256'] as const).map((k) => {
                    const c = r.verification?.compare?.[k];
                    return (
                      <tr key={k}>
                        <td>{k.toUpperCase()}</td>
                        <td className="ui-mono">{r.acquisition_hashes?.[k] || '—'}</td>
                        <td className="ui-mono">{c?.verified || '—'}</td>
                        <td>{c ? (c.match ? <Badge tone="success" size="sm">Match</Badge> : <Badge tone="alert" size="sm">Mismatch</Badge>) : null}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {r.verification?.reader && <p className="ui-small ui-muted">Verified by re-reading the image with {r.verification.reader}.{r.verification.stored_in_image ? ` Hashes stored inside the E01: ${r.verification.stored_match ? 'match' : 'MISMATCH'}.` : ''}</p>}
            </Card>
            <Card title="Result" padding="md">
              <KV rows={[
                ['Image', <span key="i" className="ui-mono">{r.image_path || '—'}</span>],
                ['Files', (r.segments || []).map((s) => `${s.path.split(/[\\/]/).pop()} (${fmtBytes(s.size)})`).join(', ') || '—'],
                ['Duration', r.started_at && r.finished_at ? fmtSecs(r.finished_at - r.started_at) : '—'],
                ...(r.format !== 'zip' ? [['Unreadable sectors (zero-filled)', `${fmtNum(r.bad_sector_count || 0)}${r.bad_sector_ranges?.length ? ` in ${r.bad_sector_ranges.length} range(s)` : ''}`] as [string, string]] : []),
                ...(r.logical ? [['Logical contents', `${fmtNum(r.logical.files)} files, ${fmtNum(r.logical.folders)} folders, ${fmtNum(r.logical.unreadable)} unreadable`] as [string, string]] : []),
                ['Acquisition log', <span key="l" className="ui-mono">{r.log_txt || '—'}</span>],
                ...(j?.evidence ? [['Case', `added as evidence #${j.evidence.evidence_id} — processing queued`] as [string, string]] : []),
                ...(j?.evidence_error ? [['Case', `not added: ${j.evidence_error}`] as [string, string]] : []),
              ]} />
              {r.warnings?.map((w) => <Note key={w} tone="warn">{w}</Note>)}
              <div className="acq-inline">
                {desk.api && r.log_txt && <Button variant="secondary" onClick={() => reveal(r.log_txt)}>Show log in folder</Button>}
                <Button variant="secondary" onClick={onNew}>Acquire another</Button>
                <Button variant="primary" onClick={onClose}>Done</Button>
              </div>
            </Card>
          </>
        )}
      </div>
    </div>
  );
}
