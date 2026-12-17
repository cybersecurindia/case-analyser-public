// Evidence sources: ref3 list of sources (pre-scan metrics in each row) + a floating detail card for the selected one.
import { useEffect, useId, useState } from 'react';
import {
  Archive, FileText, FolderOpen, FolderPlus, HardDrive, Inbox, LoaderCircle, Mail, Plus, RefreshCw, ScanText, Trash2, TriangleAlert,
} from 'lucide-react';
import { baseName, useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtDay, fmtNum } from '../../lib/format';
import { Badge, Button, Card, Chip, EmptyState, IconButton, ListRow, RowList, StatNumber } from '../../ui';
import { Field, Note, TextArea, TextInput, splitUnit } from '../bits';
import { papi, type ProcEvidence, type ScanResult } from '../api';
import { newKey } from '../queue';
import type { SourceDraft } from './Wizard';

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

export default function SourcesStep({ sources, setSources, existing, problems }: {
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

  const runScan = (key: string, path: string) => {
    patch(key, { scanning: true, scanError: null });
    papi.scan(path, 5)
      .then((r) => patch(key, { scan: r, scanning: false, path: r.path }))
      .catch((e) => patch(key, { scanning: false, scanError: (e as Error).message, scan: null }));
  };

  const add = (path: string) => {
    const p = path.trim().replace(/^"|"$/g, '');
    if (!p) return;
    const key = newKey();
    setSources((l) => [...l, { key, path: p, label: baseName(p), custodian: '', notes: '', scan: null, scanning: true, scanError: null }]);
    setSel(key);
    runScan(key, p);
  };

  const browse = async () => {
    if (!desk.api) return;
    const last = sources.length ? sources[sources.length - 1].path.replace(/[\\/][^\\/]+[\\/]?$/, '') : undefined;
    const p = await desk.api.pick_folder('Select an evidence folder', last);
    if (p) add(p);
  };

  const warnings = (s: SourceDraft): string[] => {
    const w: string[] = [];
    if (sources.some((o) => o.key !== s.key && norm(o.path) === norm(s.path))) w.push('This folder was added twice.');
    const parent = sources.find((o) => o.key !== s.key && inside(s.path, o.path));
    if (parent) w.push(`This folder is inside “${parent.label || parent.path}” — its files would be processed twice.`);
    const ev = existing.find((e) => norm(e.source_root) === norm(s.path));
    if (ev) w.push(`Already in this case as evidence #${ev.id} “${ev.label}” (${ev.status}).`);
    return w;
  };

  const totals = sources.reduce((a, s) => ({
    files: a.files + (s.scan?.files || 0), bytes: a.bytes + (s.scan?.bytes || 0), containers: a.containers + (s.scan?.containers.total || 0),
    mail: a.mail + (s.scan?.containers.mail_stores || 0),
  }), { files: 0, bytes: 0, containers: 0, mail: 0 });
  const cur = sources.find((s) => s.key === sel) || null;
  const curIdx = cur ? sources.indexOf(cur) : -1;

  const addBar = (
    <form className="pp-addsrc" onSubmit={(e) => { e.preventDefault(); add(typed); setTyped(''); }}>
      {desk.api && <Button variant="primary" leadingIcon={<FolderPlus size={16} />} onClick={browse}>Add evidence folder…</Button>}
      <label className="ui-sr-only" htmlFor={pathId}>Evidence folder path</label>
      <TextInput id={pathId} mono className="pp-grow" value={typed} onChange={(e) => setTyped(e.target.value)}
        placeholder={desk.api ? 'or type / paste a folder path' : 'Folder path on the processing machine, e.g. D:\\Exports\\Laptop'} />
      <Button type="submit" variant={desk.api ? 'secondary' : 'primary'} leadingIcon={<Plus size={15} />} disabled={!typed.trim()}>Add</Button>
    </form>
  );

  if (!sources.length) {
    return (
      <Card padding="lg">
        {addBar}
        <EmptyState variant="card" icon={<HardDrive size={22} />} title="No evidence sources yet"
          description="Typical sources: a laptop or USB export, a mailbox export, a logical phone extraction. Add one folder per device or custodian."
          actions={desk.api ? <Button variant="secondary" leadingIcon={<FolderOpen size={15} />} onClick={browse}>Browse for a folder…</Button> : undefined} />
      </Card>
    );
  }

  return (
    <div className="pp-srcgrid">
      <Card padding="sm" className="pp-srclist">
        <div className="pp-srclist__head">
          <div>
            <div className="pp-srclist__title">Sources <span className="ui-muted ui-tnum">{sources.length}</span></div>
            <div className="ui-small ui-muted ui-tnum">{fmtNum(totals.files)} files · {fmtBytes(totals.bytes)} · {plural(totals.containers, 'container')}{totals.mail ? ` · ${plural(totals.mail, 'mail store')}` : ''}</div>
          </div>
        </div>
        {addBar}
        <RowList aria-label="Evidence sources (processed in this order)" className="pp-rows">
          {sources.map((s, i) => {
            const w = warnings(s);
            const sc = s.scan;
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
            <IconButton label="Scan again" variant="soft" icon={<RefreshCw size={16} />} onClick={() => runScan(cur.key, cur.path)} disabled={cur.scanning} />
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
          <hr className="ui-dashed-rule" />
          {cur.scanning ? (
            <div className="pp-scanning"><LoaderCircle size={16} className="pp-spin" /> Pre-scanning folder…</div>
          ) : cur.scanError ? (
            <Note tone="alert" icon={<TriangleAlert size={15} />}>{cur.scanError}</Note>
          ) : cur.scan ? <ScanDetail s={cur.scan} /> : null}
        </Card>
      )}
    </div>
  );
}
