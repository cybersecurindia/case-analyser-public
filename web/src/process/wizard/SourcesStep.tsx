// Evidence sources: ref3 list of sources (pre-scan metrics in each row) + a floating detail card for the selected one.
import { useEffect, useId, useState } from 'react';
import {
  Archive, Disc3, FileText, FolderOpen, FolderPlus, HardDrive, Inbox, LoaderCircle, Mail, Plus, RefreshCw, ScanText, Smartphone, Trash2, TriangleAlert,
} from 'lucide-react';
import { baseName, useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtDay, fmtNum } from '../../lib/format';
import { Badge, Button, Card, Chip, EmptyState, IconButton, ListRow, PillTabs, RowList, StatNumber } from '../../ui';
import { Field, Note, TextArea, TextInput, splitUnit } from '../bits';
import { papi, type ProcEvidence, type ScanResult } from '../api';
import { newKey } from '../queue';
import { IMAGE_FILTER, ImageEvidenceStep, imgApi, isImagePath, newImageDraft, volumeName } from '../../features/images';
import type { SourceDraft } from './Wizard';
import DuplicateDialog, { dupSummary } from './DuplicateDialog';
import { SourceScope } from '../../features/targeted';
import { MOBILE_FILTER, MobileChips, MobileDetail, mobileMetrics, mobileProblem, mobileWarning } from './MobileSource';

const norm = (p: string) => p.replace(/[\\/]+$/, '').replace(/\\/g, '/').toLowerCase();
const inside = (a: string, b: string) => norm(a).startsWith(norm(b) + '/');
const plural = (n: number, w: string) => `${fmtNum(n)} ${w}${n === 1 ? '' : 's'}`;

function extChips(s: ScanResult, n: number) {
  return s.top_ext.slice(0, n).map((e) => (
    <Chip key={e.ext || '(none)'} tone="neutral" size="sm" title={`${fmtNum(e.count)} files · ${fmtBytes(e.bytes)}`}>
      {e.ext ? `.${e.ext}` : '(no ext)'} <b className="ui-tnum">{fmtNum(e.count)}</b>
    </Chip>
  ));
}

function ScanDetail({ s }: { s: ScanResult }) {
  const c = s.containers;
  const o = s.ocr_candidates;
  const [size, unit] = splitUnit(fmtBytes(s.bytes));
  return (
    <div className="pp-scan">
      <div className="pp-scan__stats">
        <StatNumber size="m" value={`${fmtNum(s.files)}${s.partial ? '+' : ''}`} label="files" />
        <StatNumber size="m" value={fmtNum(s.folders)} label="folders" />
        <StatNumber size="m" value={size} unit={unit} label="total size" />
        <StatNumber size="m" value={fmtNum(c.total)} label="containers" />
        <StatNumber size="m" value={fmtNum(s.distinct_ext)} label="file types" />
      </div>
      <div className="pp-scan__rows">
        <div className="pp-scan__row">
          <span className="pp-scan__k">Containers</span>
          <span className="pp-chips">
            <Chip tone="lavender" size="sm" icon={<Archive size={12} />}>{plural(c.archives, 'archive')}</Chip>
            <Chip tone="lavender" size="sm" icon={<Inbox size={12} />}>{plural(c.mail_stores, 'mail store')}</Chip>
            <Chip tone="lavender" size="sm" icon={<Mail size={12} />}>{plural(c.emails, 'e-mail file')}</Chip>
            {s.container_bytes > 0 && <span className="ui-small ui-muted">{fmtBytes(s.container_bytes)} to expand</span>}
          </span>
        </div>
        <div className="pp-scan__row">
          <span className="pp-scan__k">OCR candidates</span>
          <span className="pp-chips">
            <Chip tone="cyan" size="sm" icon={<FileText size={12} />}>{fmtNum(o.pdf)} PDF</Chip>
            <Chip tone="cyan" size="sm" icon={<ScanText size={12} />}>{fmtNum(o.tiff)} TIFF</Chip>
            <Chip tone="cyan" size="sm">{plural(o.pictures, 'picture')}</Chip>
          </span>
        </div>
        <div className="pp-scan__row">
          <span className="pp-scan__k">Top types</span>
          <span className="pp-chips">{extChips(s, 12)}</span>
        </div>
        {s.container_samples.length > 0 && (
          <div className="pp-scan__row">
            <span className="pp-scan__k">Largest containers</span>
            <span className="pp-scan__list">
              {s.container_samples.slice(0, 3).map((x) => (
                <span key={x.path} className="pp-scan__file">
                  {x.kind === 'mail_store' ? <Inbox size={13} aria-hidden="true" /> : <Archive size={13} aria-hidden="true" />}
                  <span className="ui-mono ui-ellipsis" title={x.path}>{x.path}</span>
                  <span className="ui-small ui-muted ui-tnum">{fmtBytes(x.size)}</span>
                </span>
              ))}
            </span>
          </div>
        )}
        {(s.oldest_mtime || s.newest_mtime) && (
          <div className="pp-scan__row"><span className="pp-scan__k">Modified</span><span className="ui-small">{fmtDay(s.oldest_mtime)} → {fmtDay(s.newest_mtime)}</span></div>
        )}
      </div>
      {(s.partial || s.errors > 0 || s.symlinks > 0) && (
        <Note tone="warn" icon={<TriangleAlert size={15} />}>
          {[
            s.partial && `Pre-scan stopped after ${s.seconds.toFixed(1)} s — figures are a partial count; processing reads everything.`,
            s.errors > 0 && `${fmtNum(s.errors)} folder(s) or file(s) could not be read.`,
            s.symlinks > 0 && `${fmtNum(s.symlinks)} symbolic link(s) will be recorded but not followed.`,
          ].filter(Boolean).join(' ')}
        </Note>
      )}
    </div>
  );
}

export default function SourcesStep({ cid, sources, setSources, existing, problems }: {
  cid?: string;
  sources: SourceDraft[];
  setSources: (f: (s: SourceDraft[]) => SourceDraft[]) => void;
  existing: ProcEvidence[];
  problems: string[];
}) {
  const desk = useDesktop();
  const [typed, setTyped] = useState('');
  const [sel, setSel] = useState<string | null>(sources[0]?.key ?? null);
  const pathId = useId();

  useEffect(() => {
    if (!sources.length) setSel(null);
    else if (!sel || !sources.some((s) => s.key === sel)) setSel(sources[sources.length - 1].key);
  }, [sources, sel]);

  const patch = (key: string, p: Partial<SourceDraft>) => setSources((l) => l.map((s) => (s.key === key ? { ...s, ...p } : s)));

  const checkDup = (key: string, path: string, kind: 'folder' | 'image' | 'mobile') => {
    if (!cid) return;
    patch(key, { dupChecking: true });
    papi.checkDuplicate(cid, path, kind)
      .then((r) => setSources((l) => l.map((s) => (s.key === key ? { ...s, dup: r, dupChecking: false, dupAsk: r.duplicate && !s.mode } : s))))
      .catch(() => patch(key, { dupChecking: false, dup: null }));
  };

  const runScan = (key: string, path: string) => {
    patch(key, { scanning: true, scanError: null });
    papi.scan(path, 5)
      .then((r) => { patch(key, { scan: r, scanning: false, path: r.path }); checkDup(key, r.path, 'folder'); })
      .catch((e) => patch(key, { scanning: false, scanError: (e as Error).message, scan: null }));
  };

  const runProbe = (key: string, path: string) => {
    patch(key, { scanning: true, scanError: null });
    imgApi.probe(path)
      .then((r) => { setSources((l) => l.map((s) => (s.key === key ? { ...s, scanning: false, path: r.path || s.path, image: { ...(s.image || newImageDraft()), probe: r } } : s))); checkDup(key, r.path || path, 'image'); })
      .catch((e) => patch(key, { scanning: false, scanError: (e as Error).message }));
  };

  // mobile extraction (file) or iTunes / Huawei backup folder: detected by content (analyser/ingest/file_evidence.py);
  // a plain folder falls back to the folder pre-scan
  const runMobile = (key: string, path: string, password?: string, fallbackScan = false) => {
    patch(key, { scanning: true, scanError: null });
    papi.mobileProbe(path, password?.trim() ? [password.trim()] : [])
      .then((r) => {
        if (r.kind === 'folder' && !r.mobile) {
          if (fallbackScan) { patch(key, { kind: undefined, mobile: null }); runScan(key, r.path || path); }
          else patch(key, { scanning: false, mobile: r, scanError: 'This is a folder, not a mobile extraction — add it with “Add evidence folder…”.' });
          return;
        }
        setSources((l) => l.map((s) => (s.key === key ? { ...s, kind: 'mobile', scanning: false, path: r.path || s.path, mobile: r, label: s.label || baseName(r.path || s.path) } : s)));
        if (r.supported) checkDup(key, r.path || path, 'mobile');
      })
      .catch((e) => (fallbackScan ? (patch(key, { kind: undefined }), runScan(key, path)) : patch(key, { scanning: false, scanError: (e as Error).message })));
  };

  const addMobile = (path: string) => {
    const p = path.trim().replace(/^"|"$/g, '');
    if (!p) return;
    const key = newKey();
    setSources((l) => [...l, { key, kind: 'mobile', path: p, label: baseName(p), custodian: '', notes: '', scan: null, scanning: true, scanError: null, mobile: null }]);
    setSel(key);
    runMobile(key, p);
  };

  const pickFile = () => (desk.api as unknown as { pick_file?: (t?: string, i?: string, f?: string) => Promise<string | null> } | null)?.pick_file;

  const browseMobile = async () => {
    const pick = pickFile();
    if (!pick) return;
    const p = await pick('Select a mobile extraction (UFDR, CLBX, UFD/UFDX, ADB backup, Oxygen, file-system ZIP/TAR)', undefined, MOBILE_FILTER);
    if (p) addMobile(p);
  };

  const browseBackupFolder = async () => {
    if (!desk.api) return;
    const p = await desk.api.pick_folder('Select an iTunes / Finder or Huawei / Honor backup folder');
    if (p) addMobile(p);
  };

  const addImage = (path: string) => {
    const p = path.trim().replace(/^"|"$/g, '');
    if (!p) return;
    const key = newKey();
    setSources((l) => [...l, { key, kind: 'image', image: newImageDraft(), path: p, label: baseName(p).replace(/\.[^.]+$/, ''), custodian: '', notes: '', scan: null, scanning: true, scanError: null }]);
    setSel(key);
    runProbe(key, p);
  };

  const browseImage = async () => {
    const pick = (desk.api as unknown as { pick_file?: (t?: string, i?: string, f?: string) => Promise<string | null> } | null)?.pick_file;
    if (!pick) return;
    const p = await pick('Select a disk image (first segment)', undefined, IMAGE_FILTER);
    if (p) addImage(p);
  };

  const add = (path: string) => {
    const p = path.trim().replace(/^"|"$/g, '');
    if (!p) return;
    if (isImagePath(p)) { addImage(p); return; }
    const key = newKey();
    setSources((l) => [...l, { key, path: p, label: baseName(p), custodian: '', notes: '', scan: null, scanning: true, scanError: null }]);
    setSel(key);
    runMobile(key, p, undefined, true);   // a file / backup folder becomes a mobile source; other folders are pre-scanned
  };

  const browse = async () => {
    if (!desk.api) return;
    const last = sources.length ? sources[sources.length - 1].path.replace(/[\\/][^\\/]+[\\/]?$/, '') : undefined;
    const p = await desk.api.pick_folder('Select an evidence folder', last);
    if (p) add(p);
  };

  const warnings = (s: SourceDraft): string[] => {
    const w: string[] = [];
    if (sources.some((o) => o.key !== s.key && norm(o.path) === norm(s.path))) w.push(s.kind === 'image' ? 'This image was added twice.' : s.kind === 'mobile' ? 'This extraction was added twice.' : 'This folder was added twice.');
    const parent = sources.find((o) => o.key !== s.key && inside(s.path, o.path));
    if (parent) w.push(`This folder is inside “${parent.label || parent.path}” — its files would be processed twice.`);
    const ev = existing.find((e) => norm(e.source_root) === norm(s.path));
    if (ev && !s.dup?.duplicate) w.push(`Already in this case as evidence #${ev.id} “${ev.label}” (${ev.status}).`);
    if (s.dup?.duplicate) w.push(s.mode === 'new_only' ? `${dupSummary(s.dup.matches[0]).replace(/\.$/, '')} — only new items will be added.` : dupSummary(s.dup.matches[0]));
    return w;
  };

  const totals = sources.reduce((a, s) => ({
    files: a.files + (s.scan?.files || 0), bytes: a.bytes + (s.scan?.bytes || s.image?.probe?.size || s.mobile?.size || 0), containers: a.containers + (s.scan?.containers.total || 0),
    mail: a.mail + (s.scan?.containers.mail_stores || 0),
  }), { files: 0, bytes: 0, containers: 0, mail: 0 });
  const cur = sources.find((s) => s.key === sel) || null;
  const curIdx = cur ? sources.indexOf(cur) : -1;

  const addBar = (
    <form className="pp-addsrc" onSubmit={(e) => { e.preventDefault(); add(typed); setTyped(''); }}>
      {desk.api && <Button variant="primary" leadingIcon={<FolderPlus size={16} />} onClick={browse}>Add evidence folder…</Button>}
      {desk.api && <Button variant="secondary" leadingIcon={<Disc3 size={16} />} onClick={browseImage}>Add disk image…</Button>}
      {desk.api && <Button variant="secondary" leadingIcon={<Smartphone size={16} />} onClick={browseMobile}
        title="UFDR, CLBX, UFD/UFDX, Android ADB backup, Oxygen backup, file-system ZIP/TAR — detected by content">Add mobile extraction…</Button>}
      {desk.api && <Button variant="ghost" leadingIcon={<FolderOpen size={16} />} onClick={browseBackupFolder}
        title="iTunes / Finder backup folder (with Manifest.plist) or Huawei / Honor backup folder (with info.xml)">Backup folder…</Button>}
      <label className="ui-sr-only" htmlFor={pathId}>Evidence folder, disk image or mobile extraction path</label>
      <TextInput id={pathId} mono className="pp-grow" value={typed} onChange={(e) => setTyped(e.target.value)}
        placeholder={desk.api ? 'or type / paste a folder, image or mobile extraction path' : 'Folder, disk image (E01, dd, VMDK…) or mobile extraction (UFDR, CLBX, .ab…) on the processing machine, e.g. D:\\Exports\\Laptop'} />
      <Button type="submit" variant={desk.api ? 'secondary' : 'primary'} leadingIcon={<Plus size={15} />} disabled={!typed.trim()}>Add</Button>
      {!desk.api && <Button variant="secondary" leadingIcon={<Disc3 size={15} />} disabled={!typed.trim()} onClick={() => { addImage(typed); setTyped(''); }}
        title="Add the typed path as a forensic disk image (E01/Ex01/S01, dd/raw/001, VMDK, VHD/VHDX, QCOW2)">Add as disk image</Button>}
    </form>
  );

  const asking = sources.find((s) => s.dupAsk && s.dup?.duplicate) || null;
  const dialog = asking && asking.dup ? (
    <DuplicateDialog source={asking} check={asking.dup}
      onCancel={() => setSources((l) => l.filter((x) => x.key !== asking.key))}
      onAll={() => patch(asking.key, { dupAsk: false, mode: 'all' })}
      onNewOnly={() => patch(asking.key, { dupAsk: false, mode: 'new_only' })} />
  ) : null;

  if (!sources.length) {
    return (
      <Card padding="lg">
        {addBar}
        <EmptyState variant="card" icon={<HardDrive size={22} />} title="No evidence sources yet"
          description="Typical sources: a laptop or USB export, a mailbox export, a forensic disk image (E01, dd, VMDK, VHDX) or a mobile extraction (Cellebrite UFDR, CLBX, UFD/UFDX, iTunes/Finder backup, Android ADB backup, Oxygen backup, file-system ZIP/TAR). Add one source per device or custodian."
          actions={desk.api ? <>
            <Button variant="secondary" leadingIcon={<FolderOpen size={15} />} onClick={browse}>Browse for a folder…</Button>
            <Button variant="secondary" leadingIcon={<Disc3 size={15} />} onClick={browseImage}>Browse for a disk image…</Button>
            <Button variant="secondary" leadingIcon={<Smartphone size={15} />} onClick={browseMobile}>Browse for a mobile backup…</Button>
            <Button variant="ghost" leadingIcon={<FolderOpen size={15} />} onClick={browseBackupFolder}>iTunes / Huawei backup folder…</Button>
          </> : undefined} />
      </Card>
    );
  }

  return (
    <div className="pp-srcgrid">
      {dialog}
      <Card padding="sm" className="pp-srclist">
        <div className="pp-srclist__head">
          <div>
            <div className="pp-srclist__title">Sources <span className="ui-muted ui-tnum">{sources.length}</span></div>
            <div className="ui-small ui-muted ui-tnum">{sources.every((x) => x.kind === 'image')
              ? `${plural(sources.length, 'disk image')} · ${fmtBytes(totals.bytes)}`
              : <>{fmtNum(totals.files)} files · {fmtBytes(totals.bytes)} · {plural(totals.containers, 'container')}{totals.mail ? ` · ${plural(totals.mail, 'mail store')}` : ''}{sources.some((x) => x.kind === 'image') ? ` · ${plural(sources.filter((x) => x.kind === 'image').length, 'disk image')}` : ''}</>}</div>
          </div>
        </div>
        {addBar}
        <RowList aria-label="Evidence sources (processed in this order)" className="pp-rows">
          {sources.map((s, i) => {
            const w = warnings(s);
            const sc = s.scan;
            if (s.kind === 'mobile') {
              const mp = s.mobile;
              const bad = mobileProblem(mp);
              const mw = mobileWarning(mp, s.mobilePassword);
              return (
                <ListRow key={s.key} selected={s.key === sel} onClick={() => setSel(s.key)}
                  leading={<span className="pp-ordinal ui-tnum" aria-label={`Source ${i + 1}`}>{i + 1}</span>}
                  title={s.label || baseName(s.path)}
                  badge={s.scanning ? <Badge tone="neutral" size="sm" variant="soft" icon={<LoaderCircle size={11} className="pp-spin" />}>Reading extraction</Badge>
                    : s.scanError ? <Badge tone="alert" size="sm">Unreadable</Badge>
                      : bad ? <Badge tone="alert" size="sm" icon={<Smartphone size={11} />}>Not supported</Badge>
                        : <Badge tone="lavender" size="sm" icon={<Smartphone size={11} />}>{mp?.mobile ? 'Mobile' : 'File'}</Badge>}
                  metrics={mobileMetrics(mp)}
                  secondary={<span className="ui-mono pp-path" title={s.path}>{s.path}</span>}
                  tertiary={mp ? <MobileChips p={mp} /> : s.scanError ? <span className="pp-alerttext">{s.scanError}</span> : <span className="ui-muted">Reading the extraction…</span>}
                  status={s.custodian ? s.custodian : undefined}
                  warning={bad ? { text: bad, tone: 'alert' } : w.length ? { text: w.length > 1 ? `${w.length} warnings · ${w[0]}` : w[0], tone: 'warn' }
                    : mw ? { text: mw, tone: 'warn' } : undefined}
                />
              );
            }
            if (s.kind === 'image') {
              const pr = s.image?.probe;
              const vols = pr ? pr.volumes.filter((v) => v.scheme !== 'vss') : [];
              const locked = vols.filter((v) => v.encrypted && !v.unlocked && !s.image!.excluded.includes(v.id) && !s.image!.keys[v.id]?.trim());
              return (
                <ListRow key={s.key} selected={s.key === sel} onClick={() => setSel(s.key)}
                  leading={<span className="pp-ordinal ui-tnum" aria-label={`Source ${i + 1}`}>{i + 1}</span>}
                  title={s.label || baseName(s.path)}
                  badge={s.scanning ? <Badge tone="neutral" size="sm" variant="soft" icon={<LoaderCircle size={11} className="pp-spin" />}>Reading image</Badge>
                    : s.scanError ? <Badge tone="alert" size="sm">Unreadable</Badge>
                      : <Badge tone="lavender" size="sm" icon={<Disc3 size={11} />}>Disk image</Badge>}
                  metrics={pr ? [pr.format.toUpperCase(), fmtBytes(pr.size)] : undefined}
                  secondary={<span className="ui-mono pp-path" title={s.path}>{s.path}</span>}
                  tertiary={pr ? (
                    <span className="pp-chips">
                      {vols.filter((v) => !s.image!.excluded.includes(v.id)).map((v) => <Chip key={v.id} tone="neutral" size="sm" icon={<HardDrive size={11} />}>{volumeName(v)}</Chip>)}
                      {pr.segments.length > 1 && <Chip tone="lavender" size="sm">{plural(pr.segments.length, 'segment')}</Chip>}
                    </span>
                  ) : s.scanError ? <span className="pp-alerttext">{s.scanError}</span> : <span className="ui-muted">Reading partitions…</span>}
                  status={s.custodian ? s.custodian : undefined}
                  warning={w.length ? { text: w.length > 1 ? `${w.length} warnings · ${w[0]}` : w[0], tone: 'warn' }
                    : locked.length ? { text: `${plural(locked.length, 'encrypted volume')} without a key — will be recorded as locked`, tone: 'warn' } : undefined}
                />
              );
            }
            return (
              <ListRow key={s.key} selected={s.key === sel} onClick={() => setSel(s.key)}
                leading={<span className="pp-ordinal ui-tnum" aria-label={`Source ${i + 1}`}>{i + 1}</span>}
                title={s.label || baseName(s.path)}
                badge={s.scanning ? <Badge tone="neutral" size="sm" variant="soft" icon={<LoaderCircle size={11} className="pp-spin" />}>Scanning</Badge>
                  : s.scanError ? <Badge tone="alert" size="sm">Unreadable</Badge>
                    : sc?.partial ? <Badge tone="warn" size="sm" variant="soft">Partial count</Badge>
                      : sc ? <Badge tone="success" size="sm">Ready</Badge> : undefined}
                metrics={sc ? [`${fmtNum(sc.files)}${sc.partial ? '+' : ''} files`, fmtBytes(sc.bytes)] : undefined}
                secondary={<span className="ui-mono pp-path" title={s.path}>{s.path}</span>}
                tertiary={sc ? (
                  <span className="pp-chips">
                    {sc.containers.total > 0 && <Chip tone="lavender" size="sm" icon={<Archive size={11} />}>{plural(sc.containers.total, 'container')}</Chip>}
                    {sc.containers.mail_stores > 0 && <Chip tone="lavender" size="sm" icon={<Inbox size={11} />}>{plural(sc.containers.mail_stores, 'mail store')}</Chip>}
                    {extChips(sc, 4)}
                  </span>
                ) : s.scanError ? <span className="pp-alerttext">{s.scanError}</span> : <span className="ui-muted">Pre-scanning folder…</span>}
                status={s.custodian ? s.custodian : undefined}
                warning={w.length ? { text: w.length > 1 ? `${w.length} warnings · ${w[0]}` : w[0], tone: 'warn' } : undefined}
              />
            );
          })}
        </RowList>
        {problems.length > 0 && <div className="pp-srclist__foot"><Note tone="warn" icon={<TriangleAlert size={15} />}>{problems[0]}</Note></div>}
      </Card>

      {cur && (
        <Card variant="floating" padding="lg" className="pp-srcdetail" aria-label={`Source ${curIdx + 1} details`}
          eyebrow={`Source ${curIdx + 1} of ${sources.length}`}
          title={cur.label || baseName(cur.path)}
          subtitle={<span className="ui-mono pp-break">{cur.path}</span>}
          action={<>
            <IconButton label={cur.kind === 'image' ? 'Read image again' : cur.kind === 'mobile' ? 'Read extraction again' : 'Scan again'} variant="soft" icon={<RefreshCw size={16} />} onClick={() => (cur.kind === 'image' ? runProbe(cur.key, cur.path) : cur.kind === 'mobile' ? runMobile(cur.key, cur.path, cur.mobilePassword) : runScan(cur.key, cur.path))} disabled={cur.scanning} />
            <IconButton label="Remove source" variant="soft" icon={<Trash2 size={16} />} onClick={() => setSources((l) => l.filter((x) => x.key !== cur.key))} />
          </>}>
          <div className="pp-form">
            <Field label="Evidence label" htmlFor={`lbl-${cur.key}`}>
              <TextInput id={`lbl-${cur.key}`} value={cur.label} onChange={(e) => patch(cur.key, { label: e.target.value })} placeholder={baseName(cur.path)} />
            </Field>
            <Field label="Custodian" htmlFor={`cus-${cur.key}`}>
              <TextInput id={`cus-${cur.key}`} value={cur.custodian} onChange={(e) => patch(cur.key, { custodian: e.target.value })} placeholder="Person the data belongs to" />
            </Field>
            <Field label="Notes" className="pp-span2" htmlFor={`not-${cur.key}`} hint="Seizure reference, exhibit number, how it was extracted…">
              <TextArea id={`not-${cur.key}`} rows={2} value={cur.notes} onChange={(e) => patch(cur.key, { notes: e.target.value })} placeholder="e.g. Exhibit RM/3 — logical export made with FTK Imager on 12/03/2024" />
            </Field>
          </div>
          {warnings(cur).map((x) => <Note key={x} tone="warn" icon={<TriangleAlert size={15} />}>{x}</Note>)}
          <SourceScope value={cur.targeted} onChange={(v) => patch(cur.key, { targeted: v })} listing={cur.targetedListing} onListing={cur.kind === 'image' ? (v) => patch(cur.key, { targetedListing: v }) : undefined} />
          {cid && (
            <div className="pp-srcmode">
              <span className="pp-field__label">Add</span>
              <PillTabs aria-label="Which files to add" size="sm" value={cur.mode || 'all'}
                onChange={(v) => patch(cur.key, { mode: v as 'all' | 'new_only', dupAsk: false })}
                items={[{ id: 'all', label: 'All files' }, { id: 'new_only', label: 'New items only' }]} />
              <span className="ui-small ui-muted">
                {cur.dupChecking ? 'Comparing with the evidence in this case…'
                  : (cur.mode || 'all') === 'new_only' ? 'Files whose content (SHA-256) is already in the case are counted as “already present”, not added again.'
                    : 'Every file is added, even if the same content is already in the case.'}
              </span>
            </div>
          )}
          <hr className="ui-dashed-rule" />
          {cur.kind === 'mobile' ? (
            <MobileDetail p={cur.mobile} probing={cur.scanning} error={cur.scanError} password={cur.mobilePassword || ''}
              onPassword={(v) => patch(cur.key, { mobilePassword: v })} onCheck={() => runMobile(cur.key, cur.path, cur.mobilePassword)} />
          ) : cur.kind === 'image' ? (
            <ImageEvidenceStep draft={cur.image || newImageDraft()} onChange={(d) => patch(cur.key, { image: d })}
              probing={cur.scanning} error={cur.scanError} onReprobe={() => runProbe(cur.key, cur.path)} />
          ) : cur.scanning ? (
            <div className="pp-scanning"><LoaderCircle size={16} className="pp-spin" /> Pre-scanning folder…</div>
          ) : cur.scanError ? (
            <Note tone="alert" icon={<TriangleAlert size={15} />}>{cur.scanError}</Note>
          ) : cur.scan ? <ScanDetail s={cur.scan} /> : null}
        </Card>
      )}
    </div>
  );
}
