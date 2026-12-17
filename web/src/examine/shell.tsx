// App-level state for Case Examiner: opening/closing cases, recent cases, app info, app dialogs.
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Briefcase, FolderOpen, Keyboard, Search } from 'lucide-react';
import { api } from '../api/client';
import type { CaseSummary } from '../api/types';
import { bridge, useDesktop, whenBridge, type AppInfo } from '../lib/desktop';
import { fmtDate, fmtNum, fmtBytes, setTzMode, useTzMode } from '../lib/format';
import { setExaminerName, useExaminerName, useTheme } from '../lib/hooks';
import { setZoom, useZoom, ZOOM_STEPS } from '../lib/zoom';
import { QueryHelpTable } from '../components/QueryHelp';
import { Modal, toast } from '../components/ui';

export interface RecentEntry { path: string | null; name: string; opened_at: string | null; id?: string; items?: number; bytes?: number; error?: string }
type AppDialog = 'open' | 'about' | 'options' | 'shortcuts' | 'query' | null;

interface Shell {
  pickAndOpen: () => Promise<void>;
  openPath: (path: string, view?: 'overview' | 'last') => Promise<void>;
  openId: (id: string, view?: 'overview' | 'last', path?: string | null) => void;
  closeCase: () => void;
  openProcessor: (casePath?: string | null) => void;
  exitApp: () => void;
  closeWindow: () => void;
  dialog: (d: AppDialog) => void;
}
const ShellCtx = createContext<Shell | null>(null);
export const useShell = () => useContext(ShellCtx)!;

export const caseHome = (id: string) => `/cases/${encodeURIComponent(id)}/overview`;
export const lastViewKey = (id: string) => `ca.lastView.${id}`;

/** Recent cases: from the desktop shell when available, else every case the server knows about. */
export function useRecentCases() {
  const { status, api: b } = useDesktop();
  return useQuery({
    queryKey: ['recent', status],
    enabled: status !== 'pending',
    staleTime: 5_000,
    queryFn: async (): Promise<RecentEntry[]> => {
      if (b) {
        const r = await b.recent_cases();
        return (r || []).map((x) => ({ path: x.path, name: x.name, opened_at: x.opened_at }));
      }
      // the same folder can be known under two ids (workspace + registered): list each folder once
      const seen = new Set<string>();
      const cs = (await api.listCases()).filter((c) => { const k = (c.path || c.id).toLowerCase(); if (seen.has(k)) return false; seen.add(k); return true; });
      return cs.map((c: CaseSummary) => ({ path: c.path ?? null, name: c.name, opened_at: c.created_at, id: c.id, items: c.items, bytes: c.bytes, error: c.error }));
    },
  });
}

export function useAppInfo() {
  const { status, api: b } = useDesktop();
  return useQuery({
    queryKey: ['app-info', status],
    enabled: status !== 'pending',
    staleTime: Infinity,
    queryFn: async (): Promise<AppInfo> => {
      if (b) return b.app_info();
      const h = await api.health();
      return { app: 'examiner', version: h.version, data_dir: h.workspace, default_case_dir: h.workspace };
    },
  });
}

export function ShellProvider({ children }: { children: ReactNode }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const [dlg, setDlg] = useState<AppDialog>(null);

  const openId = useCallback((id: string, view: 'overview' | 'last' = 'last', path?: string | null) => {
    let target = caseHome(id);
    if (view === 'last') { try { target = localStorage.getItem(lastViewKey(id)) || target; } catch { /* ignore */ } }
    if (path) bridge()?.add_recent(path).then(() => qc.invalidateQueries({ queryKey: ['recent'] })).catch(() => {});
    nav(target);
  }, [nav, qc]);

  const openPath = useCallback(async (path: string, view: 'overview' | 'last' = 'last') => {
    try {
      const cs = await api.openCase(path);
      qc.invalidateQueries({ queryKey: ['cases'] });
      openId(cs.id, view, cs.path || path);
    } catch (e) {
      toast('error', 'Could not open case', `${path}\n${(e as Error).message}`);
    }
  }, [openId, qc]);

  const pickAndOpen = useCallback(async () => {
    const b = await whenBridge();
    if (!b) { setDlg('open'); return; }
    try {
      const p = await b.pick_case();
      if (p) await openPath(p);
    } catch (e) { toast('error', 'Open case failed', (e as Error).message); }
  }, [openPath]);

  const closeCase = useCallback(() => {
    nav('/');
    bridge()?.set_title('Case Examiner').catch(() => {});
  }, [nav]);

  const openProcessor = useCallback((casePath?: string | null) => {
    const b = bridge();
    if (b) { b.open_processor(casePath || undefined).catch((e) => toast('error', 'Could not start Case Processor', (e as Error).message)); return; }
    const w = window.open(`/process/${casePath ? `?case=${encodeURIComponent(casePath)}` : ''}`, '_blank');
    if (!w) toast('info', 'Case Processor', 'Open /process/ in a new browser tab to add evidence.');
  }, []);

  const exitApp = useCallback(() => {
    const b = bridge();
    if (b?.exit) { b.exit().catch(() => window.close()); return; }
    if (b?.close_window) { b.close_window().catch(() => window.close()); return; }
    window.close();
  }, []);
  const closeWindow = useCallback(() => {
    const b = bridge();
    if (b?.close_window) { b.close_window().catch(() => window.close()); return; }
    window.close();
  }, []);

  const shell = useMemo<Shell>(() => ({ pickAndOpen, openPath, openId, closeCase, openProcessor, exitApp, closeWindow, dialog: setDlg }),
    [pickAndOpen, openPath, openId, closeCase, openProcessor, exitApp, closeWindow]);

  return (
    <ShellCtx.Provider value={shell}>
      {children}
      {dlg === 'open' && <OpenCaseDialog onClose={() => setDlg(null)} />}
      {dlg === 'about' && <AboutDialog onClose={() => setDlg(null)} />}
      {dlg === 'options' && <OptionsDialog onClose={() => setDlg(null)} />}
      {dlg === 'shortcuts' && <ShortcutsDialog onClose={() => setDlg(null)} />}
      {dlg === 'query' && <Modal title="Search query syntax" onClose={() => setDlg(null)} width={640}><div className="help-pop" style={{ width: 'auto', padding: 0 }}><QueryHelpTable /></div></Modal>}
    </ShellCtx.Provider>
  );
}

// ------------------------------------------------------------------ dialogs
function OpenCaseDialog({ onClose }: { onClose: () => void }) {
  const shell = useShell();
  const [path, setPath] = useState('');
  const { data } = useQuery({ queryKey: ['cases'], queryFn: api.listCases });
  const go = async () => { if (path.trim()) { await shell.openPath(path.trim().replace(/^"|"$/g, '')); onClose(); } };
  return (
    <Modal title={<span className="row"><FolderOpen size={16} /> Open case</span>} onClose={onClose} width={620}
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn primary" disabled={!path.trim()} onClick={go}>Open</button></>}>
      <label className="field">Case folder (the <span className="mono">.case</span> folder or its <span className="mono">case.db</span>)
        <input className="input mono" autoFocus value={path} onChange={(e) => setPath(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && go()}
          placeholder="C:\Cases\Operation Silver Harbour.case" />
      </label>
      {!!data?.length && (
        <div>
          <div className="section-title" style={{ marginBottom: 6 }}>Known cases</div>
          <div className="card" style={{ maxHeight: 260, overflow: 'auto' }}>
            {data.map((c) => (
              <div key={c.id} className="mini-item" onDoubleClick={() => { shell.openId(c.id, 'last', c.path); onClose(); }} onClick={() => setPath(c.path || '')} title={c.path || c.id}>
                <Briefcase size={14} color="var(--accent)" />
                <div className="grow"><div className="ellipsis">{c.name}</div><div className="faint tiny ellipsis mono">{c.path || c.id}</div></div>
                <button className="btn sm" onClick={(e) => { e.stopPropagation(); shell.openId(c.id, 'last', c.path); onClose(); }}>Open</button>
              </div>
            ))}
          </div>
        </div>
      )}
    </Modal>
  );
}

function AboutDialog({ onClose }: { onClose: () => void }) {
  const { data: info } = useAppInfo();
  const { status } = useDesktop();
  return (
    <Modal title="About Case Examiner" onClose={onClose} width={460} footer={<button className="btn primary" onClick={onClose}>OK</button>}>
      <div className="row" style={{ gap: 14, alignItems: 'flex-start' }}>
        <span className="brand-logo" style={{ width: 48, height: 48, borderRadius: 12 }}><Search size={24} strokeWidth={2.6} /></span>
        <div className="col" style={{ gap: 2 }}>
          <b style={{ fontSize: 16 }}>Case Examiner</b>
          <span className="muted">Version {info?.version ?? '…'}</span>
          <span className="faint small">Part of Case Analyser — review, search and report on processed cases.</span>
        </div>
      </div>
      <div className="kv" style={{ border: '1px solid var(--border)', borderRadius: 8, gridTemplateColumns: '130px 1fr' }}>
        <div>Mode</div><div>{status === 'desktop' ? 'Desktop application' : 'Browser (developer mode)'}</div>
        <div>Data folder</div><div className="mono small" style={{ userSelect: 'text' }}>{info?.data_dir ?? '—'}</div>
        <div>Default cases</div><div className="mono small" style={{ userSelect: 'text' }}>{info?.default_case_dir ?? '—'}</div>
      </div>
      <div className="faint small">Evidence is opened read-only. Every view, export and report is recorded in the case audit log.</div>
    </Modal>
  );
}

function OptionsDialog({ onClose }: { onClose: () => void }) {
  const tz = useTzMode();
  const [theme, setTheme] = useTheme();
  const zoom = useZoom();
  const examiner = useExaminerName();
  return (
    <Modal title="Options" onClose={onClose} width={460} footer={<button className="btn primary" onClick={onClose}>Close</button>}>
      <label className="field">Examiner name (recorded in the audit log)
        <input className="input" autoFocus value={examiner} placeholder="e.g. DS Kerr" onChange={(e) => setExaminerName(e.target.value)} />
      </label>
      <div className="field">Timestamps
        <div className="seg" style={{ marginTop: 4, alignSelf: 'flex-start' }}>
          <button className={tz === 'utc' ? 'on' : ''} onClick={() => setTzMode('utc')}>UTC</button>
          <button className={tz === 'local' ? 'on' : ''} onClick={() => setTzMode('local')}>Local time</button>
        </div>
      </div>
      <div className="field">Theme
        <div className="seg" style={{ marginTop: 4, alignSelf: 'flex-start' }}>
          <button className={theme === 'dark' ? 'on' : ''} onClick={() => setTheme('dark')}>Dark</button>
          <button className={theme === 'light' ? 'on' : ''} onClick={() => setTheme('light')}>Light</button>
        </div>
      </div>
      <label className="field">Zoom
        <select className="select" style={{ width: 140 }} value={zoom} onChange={(e) => setZoom(Number(e.target.value))}>
          {ZOOM_STEPS.map((z) => <option key={z} value={z}>{Math.round(z * 100)}%</option>)}
        </select>
      </label>
    </Modal>
  );
}

export const SHORTCUTS: [string, string][] = [
  ['Ctrl+O', 'Open case…'], ['Ctrl+F4', 'Close case'], ['Ctrl+F', 'Search (focus the search box)'], ['/', 'Search (when not typing)'],
  ['Ctrl+1 … Ctrl+9', 'Switch view (Overview, Analyse, File Tree, Keywords, Entities, Communications, Timeline, Artifacts, Tags)'],
  ['F5', 'Refresh data'], ['Alt+← / Alt+→', 'Back / forward'], ['Ctrl+E', 'Export selected items…'], ['Ctrl+T', 'Tag selected items…'],
  ['Ctrl+S', 'Save native of the current item as…'], ['Ctrl+Shift+N', 'Open current item in a new window'],
  ['↑ ↓ / J K', 'Move through results'], ['Space', 'Check / uncheck the current item'], ['Enter', 'Open container'], ['Esc', 'Clear checked items'],
  ['Ctrl+Plus / Ctrl+Minus / Ctrl+0', 'Zoom in / out / actual size'], ['Ctrl+Shift+L', 'Toggle light / dark theme'], ['Alt', 'Focus the menu bar'], ['F1', 'Query syntax'],
];

function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  return (
    <Modal title={<span className="row"><Keyboard size={16} /> Keyboard shortcuts</span>} onClose={onClose} width={620} footer={<button className="btn primary" onClick={onClose}>Close</button>}>
      <table className="tbl"><tbody>{SHORTCUTS.map(([k, v]) => <tr key={k}><td style={{ width: 210 }}>{k.split(' / ').map((x, i) => <span key={x}>{i > 0 && ' / '}<span className="kbd">{x}</span></span>)}</td><td className="muted">{v}</td></tr>)}</tbody></table>
    </Modal>
  );
}

export function RecentRow({ r, onOpen, onContext }: { r: RecentEntry; onOpen: () => void; onContext?: (e: React.MouseEvent) => void }) {
  return (
    <div className="recent-row" role="button" tabIndex={0} onClick={onOpen} onKeyDown={(e) => e.key === 'Enter' && onOpen()} onContextMenu={onContext} title={r.path || r.name}>
      <span className="caticon" style={{ width: 30, height: 30, background: 'color-mix(in srgb, var(--accent) 15%, transparent)', color: 'var(--accent)' }}><Briefcase size={15} /></span>
      <div className="grow">
        <div className="ellipsis" style={{ fontWeight: 600 }}>{r.name}</div>
        <div className="faint tiny ellipsis mono">{r.path || r.id}</div>
      </div>
      <div className="faint tiny" style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
        {r.items != null && <div>{fmtNum(r.items)} items · {fmtBytes(r.bytes ?? 0)}</div>}
        {r.error ? <span className="badge bad">unavailable</span> : <div>{fmtDate(r.opened_at, { seconds: false })}</div>}
      </div>
    </div>
  );
}
