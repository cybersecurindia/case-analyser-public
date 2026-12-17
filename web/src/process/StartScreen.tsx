import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Archive, Briefcase, CircleCheck, Cpu, FolderOpen, FolderPlus, Inbox, LoaderCircle, Plus, ScanText, TriangleAlert,
} from 'lucide-react';
import { useDesktop } from '../lib/desktop';
import { fmtBytes, fmtDate, fmtNum } from '../lib/format';
import { Modal, useToast } from '../components/ui';
import { papi } from './api';
import { recentCases } from './recent';
import type { Go } from './App';

function Readiness() {
  const sys = useQuery({ queryKey: ['system'], queryFn: papi.system, staleTime: 60_000, meta: { silent: true } });
  const defs = useQuery({ queryKey: ['pdefaults'], queryFn: papi.defaults, staleTime: Infinity, meta: { silent: true } });
  const ocr = sys.data?.ocr;
  const ar = (sys.data?.archives || {}) as Record<string, unknown>;
  const tools = (ar.tools || {}) as Record<string, unknown>;
  const z = tools['7z'] as { version?: string } | null | undefined;
  const rows: { icon: JSX.Element; label: string; ok: boolean | undefined; detail: string }[] = [
    { icon: <ScanText size={15} />, label: 'OCR engine', ok: ocr?.available,
      detail: ocr ? (ocr.available ? `${ocr.engines[0]?.name} ${ocr.engines[0]?.version} · ${ocr.languages.join(', ')}` : (ocr.hint || 'not installed')) : '…' },
    { icon: <Archive size={15} />, label: '7-Zip (RAR, CAB, ISO…)', ok: sys.data ? !!z : undefined, detail: z ? `version ${z.version || '?'}` : sys.data ? 'not found — those archives are recorded as unsupported' : '…' },
    { icon: <Inbox size={15} />, label: 'Outlook PST / OST', ok: sys.data ? !!ar.pst : undefined, detail: sys.data ? (ar.pst ? 'supported' : 'reader not installed') : '…' },
    { icon: <Cpu size={15} />, label: 'Processing workers', ok: true, detail: defs.data ? `${defs.data.cpu_count} CPU cores` : '…' },
  ];
  return (
    <div className="card pp-ready">
      <div className="pp-sec-h"><span className="t">System readiness</span></div>
      <div className="pp-ready-list">
        {rows.map((r) => (
          <div key={r.label} className="pp-ready-row">
            <span className="ic">{r.icon}</span>
            <div className="grow"><div className="nm">{r.label}</div><div className="faint small ellipsis" title={r.detail}>{r.detail}</div></div>
            {r.ok === undefined ? <LoaderCircle size={15} className="spin faint" /> : r.ok ? <CircleCheck size={16} color="var(--good)" /> : <TriangleAlert size={16} color="var(--warn)" />}
          </div>
        ))}
      </div>
    </div>
  );
}

function OpenByPath({ onClose, onOpen }: { onClose: () => void; onOpen: (p: string) => void }) {
  const [path, setPath] = useState('');
  return (
    <Modal title="Open case" onClose={onClose}
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn primary" disabled={!path.trim()} onClick={() => onOpen(path.trim())}>Open</button></>}>
      <label className="field">Case folder (<span className="mono">*.case</span>) or its <span className="mono">case.db</span>
        <input className="input mono" autoFocus value={path} onChange={(e) => setPath(e.target.value)} placeholder="D:\Cases\Operation-Nightjar.case"
          onKeyDown={(e) => e.key === 'Enter' && path.trim() && onOpen(path.trim())} />
      </label>
      <div className="faint small">Running in a browser — type the full path on the machine running the processing service.</div>
    </Modal>
  );
}

export default function StartScreen({ go, openPath, opening }: { go: Go; openPath: (p: string) => void; opening: string | null }) {
  const desk = useDesktop();
  const toast = useToast();
  const [byPath, setByPath] = useState(false);
  const recent = useQuery({ queryKey: ['recent', desk.status], queryFn: recentCases, enabled: desk.status !== 'pending' });
  const cases = useQuery({ queryKey: ['cases'], queryFn: papi.listCases, meta: { silent: true } });

  const rows = useMemo(() => {
    const known = new Map((cases.data || []).filter((c) => c.path).map((c) => [c.path!, c]));
    const seen = new Set<string>();
    const out: { path: string; name: string; when: string | null; items?: number; bytes?: number; recent: boolean; error?: string }[] = [];
    for (const r of recent.data || []) {
      if (seen.has(r.path)) continue;
      seen.add(r.path);
      const c = known.get(r.path);
      out.push({ path: r.path, name: c?.name || r.name, when: r.opened_at, items: c?.items, bytes: c?.bytes, recent: true, error: c?.error });
    }
    for (const c of cases.data || []) {
      if (!c.path || seen.has(c.path)) continue;
      seen.add(c.path);
      out.push({ path: c.path, name: c.name, when: c.created_at, items: c.items, bytes: c.bytes, recent: false, error: c.error });
    }
    return out.slice(0, 14);
  }, [recent.data, cases.data]);

  const openCase = async () => {
    if (desk.api) {
      try {
        const p = await desk.api.pick_case();
        if (p) openPath(p);
      } catch (e) { toast('error', 'Could not open the folder picker', (e as Error).message); }
    } else setByPath(true);
  };

  return (
    <div className="pp-start">
      <div className="pp-start-hero">
        <h1>Case Processor</h1>
        <p className="muted">Create a case, add evidence folders and process them into a self-contained, searchable case — then examine it in Case Examiner.</p>
      </div>
      <div className="pp-start-grid">
        <div className="col" style={{ gap: 14 }}>
          <div className="pp-bigactions">
            <button className="pp-bigaction primary" onClick={() => go({ kind: 'new' })}>
              <span className="ic"><FolderPlus size={22} /></span>
              <span className="grow"><b>New case</b><span>Create a case folder, add evidence sources, choose processing options and start.</span></span>
              <kbd className="kbd">Ctrl+N</kbd>
            </button>
            <button className="pp-bigaction" onClick={openCase}>
              <span className="ic"><FolderOpen size={22} /></span>
              <span className="grow"><b>Open case</b><span>Add more evidence to an existing case or monitor its processing.</span></span>
              <kbd className="kbd">Ctrl+O</kbd>
            </button>
          </div>
          <div className="card">
            <div className="pp-sec-h"><span className="t">Recent cases</span><span className="sub">{rows.length ? `${rows.length}` : ''}</span></div>
            {rows.length === 0 ? (
              <div className="pp-empty-small">
                {recent.isLoading || cases.isLoading ? 'Loading…' : <>No cases yet. <a href="#" onClick={(e) => { e.preventDefault(); go({ kind: 'new' }); }}>Create your first case</a>.</>}
              </div>
            ) : (
              <div className="pp-recent">
                {rows.map((r) => (
                  <button key={r.path} className="pp-recent-row" onClick={() => openPath(r.path)} disabled={!!opening} title={r.path}>
                    <span className="caticon" style={{ width: 30, height: 30, background: 'color-mix(in srgb, var(--accent) 14%, transparent)', color: 'var(--accent)' }}>
                      {opening === r.path ? <LoaderCircle size={15} className="spin" /> : <Briefcase size={15} />}
                    </span>
                    <span className="grow" style={{ minWidth: 0 }}>
                      <span className="nm ellipsis">{r.name}</span>
                      <span className="mono faint tiny ellipsis">{r.path}</span>
                    </span>
                    {r.error ? <span className="badge bad" title={r.error}>unavailable</span> : r.items !== undefined && (
                      <span className="faint small num" style={{ width: 150 }}>{fmtNum(r.items)} items · {fmtBytes(r.bytes)}</span>
                    )}
                    <span className="faint small" style={{ width: 150, textAlign: 'right' }}>{r.recent ? 'opened ' : 'created '}{fmtDate(r.when, { seconds: false, zone: false })}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
        <div className="col" style={{ gap: 14 }}>
          <Readiness />
          <div className="card pp-howto">
            <div className="pp-sec-h"><span className="t">How processing works</span></div>
            <ol>
              <li><b>Case details</b> — name, reference, examiner and where the case folder is created.</li>
              <li><b>Evidence sources</b> — pre-extracted logical folders, one per device or custodian.</li>
              <li><b>Options</b> — containers, e-mail stores, OCR, keyword lists, workers.</li>
              <li><b>Process</b> — every file and nested item is hashed, indexed and (optionally) copied into the case.</li>
            </ol>
            <button className="btn primary" onClick={() => go({ kind: 'new' })}><Plus size={14} /> Start a new case</button>
          </div>
        </div>
      </div>
      {byPath && <OpenByPath onClose={() => setByPath(false)} onOpen={(p) => { setByPath(false); openPath(p); }} />}
      <Shortcuts onNew={() => go({ kind: 'new' })} onOpen={openCase} />
    </div>
  );
}

function Shortcuts({ onNew, onOpen }: { onNew: () => void; onOpen: () => void }) {
  useKey((e) => {
    if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return false;
    if (e.key.toLowerCase() === 'n') { onNew(); return true; }
    if (e.key.toLowerCase() === 'o') { onOpen(); return true; }
    return false;
  });
  return null;
}

function useKey(fn: (e: KeyboardEvent) => boolean) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (ref.current(e)) e.preventDefault(); };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  }, []);
}
