import { useState } from 'react';
import {
  Archive, FileText, FolderOpen, FolderPlus, HardDrive, Inbox, LoaderCircle, Mail, Plus, RefreshCw, ScanText, StickyNote, Trash2, TriangleAlert,
} from 'lucide-react';
import { baseName, useDesktop } from '../../lib/desktop';
import { fmtBytes, fmtDay, fmtNum } from '../../lib/format';
import { papi, type ProcEvidence, type ScanResult } from '../api';
import { newKey } from '../queue';
import type { SourceDraft } from './Wizard';

const norm = (p: string) => p.replace(/[\\/]+$/, '').replace(/\\/g, '/').toLowerCase();
const inside = (a: string, b: string) => norm(a).startsWith(norm(b) + '/');

function ScanSummary({ s }: { s: ScanResult }) {
  const c = s.containers;
  const o = s.ocr_candidates;
  return (
    <div className="pp-scan">
      <div className="pp-scan-stats">
        <div><b>{fmtNum(s.files)}</b><span>files</span></div>
        <div><b>{fmtNum(s.folders)}</b><span>folders</span></div>
        <div><b>{fmtBytes(s.bytes)}</b><span>total size</span></div>
        <div><b>{fmtNum(c.total)}</b><span>containers</span></div>
        <div><b>{fmtNum(s.distinct_ext)}</b><span>file types</span></div>
      </div>
      <div className="pp-scan-rows">
        <div className="pp-scan-row">
          <span className="k">Containers</span>
          <span className="v">
            <span className="pp-mini"><Archive size={12} /> {fmtNum(c.archives)} archive{c.archives === 1 ? '' : 's'}</span>
            <span className="pp-mini"><Inbox size={12} /> {fmtNum(c.mail_stores)} mail store{c.mail_stores === 1 ? '' : 's'}</span>
            <span className="pp-mini"><Mail size={12} /> {fmtNum(c.emails)} e-mail file{c.emails === 1 ? '' : 's'}</span>
            {s.container_bytes > 0 && <span className="faint small">{fmtBytes(s.container_bytes)} to expand</span>}
          </span>
        </div>
        <div className="pp-scan-row">
          <span className="k">OCR candidates</span>
          <span className="v">
            <span className="pp-mini"><FileText size={12} /> {fmtNum(o.pdf)} PDF</span>
            <span className="pp-mini"><ScanText size={12} /> {fmtNum(o.tiff)} TIFF</span>
            <span className="pp-mini">{fmtNum(o.pictures)} pictures</span>
          </span>
        </div>
        <div className="pp-scan-row">
          <span className="k">Top types</span>
          <span className="v">
            {s.top_ext.slice(0, 10).map((e) => (
              <span key={e.ext || '(none)'} className="pp-extchip" title={`${fmtNum(e.count)} files · ${fmtBytes(e.bytes)}`}>
                {e.ext ? `.${e.ext}` : '(no ext)'} <b>{fmtNum(e.count)}</b>
              </span>
            ))}
          </span>
        </div>
        {s.container_samples.length > 0 && (
          <div className="pp-scan-row">
            <span className="k">Largest containers</span>
            <span className="v col" style={{ gap: 2, alignItems: 'stretch' }}>
              {s.container_samples.slice(0, 3).map((x) => (
                <span key={x.path} className="row small" style={{ gap: 6 }}>
                  {x.kind === 'mail_store' ? <Inbox size={12} className="faint" /> : <Archive size={12} className="faint" />}
                  <span className="mono ellipsis grow" title={x.path}>{x.path}</span><span className="faint">{fmtBytes(x.size)}</span>
                </span>
              ))}
            </span>
          </div>
        )}
        {(s.oldest_mtime || s.newest_mtime) && (
          <div className="pp-scan-row"><span className="k">Modified</span><span className="v small muted">{fmtDay(s.oldest_mtime)} → {fmtDay(s.newest_mtime)}</span></div>
        )}
      </div>
      {(s.partial || s.errors > 0 || s.symlinks > 0) && (
        <div className="pp-scan-warn">
          <TriangleAlert size={13} />
          {s.partial && <span>Pre-scan stopped after {s.seconds.toFixed(1)} s — figures are a partial count; processing reads everything.</span>}
          {s.errors > 0 && <span>{fmtNum(s.errors)} folder(s) or file(s) could not be read.</span>}
          {s.symlinks > 0 && <span>{fmtNum(s.symlinks)} symbolic link(s) will be recorded but not followed.</span>}
        </div>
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
  const [notesOpen, setNotesOpen] = useState<Record<string, boolean>>({});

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

  const totals = sources.reduce((a, s) => ({ files: a.files + (s.scan?.files || 0), bytes: a.bytes + (s.scan?.bytes || 0), containers: a.containers + (s.scan?.containers.total || 0) }), { files: 0, bytes: 0, containers: 0 });

  return (
    <div className="col" style={{ gap: 16 }}>
      <div className="pp-step-h">
        <h2>Evidence sources</h2>
        <p className="muted">Add each pre-extracted logical folder (one per device or custodian). Each is pre-scanned so you can see what will be processed; processing runs them one after another.</p>
      </div>
      <div className="card pp-addsrc">
        {desk.api && <button className="btn primary" onClick={browse}><FolderPlus size={15} /> Add evidence folder…</button>}
        <form className="row grow" onSubmit={(e) => { e.preventDefault(); add(typed); setTyped(''); }}>
          <input className="input mono grow" value={typed} onChange={(e) => setTyped(e.target.value)}
            placeholder={desk.api ? 'or type / paste a folder path' : 'Folder path on the processing machine, e.g. D:\\Exports\\Laptop'} />
          <button className="btn" type="submit" disabled={!typed.trim()}><Plus size={14} /> Add</button>
        </form>
      </div>
      {sources.length === 0 ? (
        <div className="card pp-dropzone">
          <HardDrive size={28} className="faint" />
          <b>No evidence sources yet</b>
          <span className="muted small">Typical sources: a laptop or USB export, a mailbox export, a logical phone extraction.</span>
          {desk.api && <button className="btn" onClick={browse}><FolderOpen size={14} /> Browse for a folder…</button>}
        </div>
      ) : (
        <div className="col" style={{ gap: 12 }}>
          {sources.map((s, i) => {
            const w = warnings(s);
            return (
              <div key={s.key} className={`card pp-src ${s.scanError ? 'err' : ''}`}>
                <div className="pp-src-h">
                  <span className="pp-src-n">{i + 1}</span>
                  <div className="grow" style={{ minWidth: 0 }}>
                    <div className="pp-src-fields">
                      <label className="field">Evidence label<input className="input" value={s.label} onChange={(e) => patch(s.key, { label: e.target.value })} placeholder={baseName(s.path)} /></label>
                      <label className="field">Custodian<input className="input" value={s.custodian} onChange={(e) => patch(s.key, { custodian: e.target.value })} placeholder="Person the data belongs to" /></label>
                    </div>
                    <div className="mono small faint ellipsis" style={{ marginTop: 6 }} title={s.path}><FolderOpen size={12} style={{ verticalAlign: -2 }} /> {s.path}</div>
                  </div>
                  <div className="row" style={{ alignSelf: 'flex-start', gap: 4 }}>
                    <button className={`btn ghost sm ${notesOpen[s.key] || s.notes ? 'on' : ''}`} title="Notes" onClick={() => setNotesOpen((o) => ({ ...o, [s.key]: !o[s.key] }))}><StickyNote size={14} /> Notes</button>
                    <button className="btn ghost sm icon" title="Scan again" onClick={() => runScan(s.key, s.path)} disabled={s.scanning}><RefreshCw size={14} /></button>
                    <button className="btn ghost sm icon danger" title="Remove" onClick={() => setSources((l) => l.filter((x) => x.key !== s.key))}><Trash2 size={14} /></button>
                  </div>
                </div>
                {(notesOpen[s.key] || s.notes) && (
                  <label className="field" style={{ marginTop: 10 }}>Notes (seizure reference, exhibit number, how it was extracted…)
                    <textarea className="textarea pp-plain" rows={2} value={s.notes} onChange={(e) => patch(s.key, { notes: e.target.value })} placeholder="e.g. Exhibit RM/3 — logical export made with FTK Imager on 12/03/2024" />
                  </label>
                )}
                {s.scanning ? (
                  <div className="pp-scan pp-scanning"><LoaderCircle size={15} className="spin" /> Pre-scanning folder…</div>
                ) : s.scanError ? (
                  <div className="pp-scan-err"><TriangleAlert size={14} /> {s.scanError}</div>
                ) : s.scan ? <ScanSummary s={s.scan} /> : null}
                {w.length > 0 && <div className="pp-src-warn">{w.map((x) => <div key={x}><TriangleAlert size={13} /> {x}</div>)}</div>}
              </div>
            );
          })}
          <div className="pp-src-total">
            <b>{sources.length}</b> source{sources.length > 1 ? 's' : ''} · <b>{fmtNum(totals.files)}</b> files · <b>{fmtBytes(totals.bytes)}</b> · <b>{fmtNum(totals.containers)}</b> containers
            {problems.length > 0 && <span className="warn" style={{ marginLeft: 'auto' }}><TriangleAlert size={13} /> {problems[0]}</span>}
          </div>
        </div>
      )}
    </div>
  );
}
