// MIRA Process shell: ref3 sidebar (NavTree) + quiet top bar; start screen → new-case wizard / open case → dashboard.
// URL contract (docs/DESKTOP.md): /process/?case=<id> opens that case's dashboard directly.
// Also: ?new=1 (new-case wizard), ?case=<id>&add=1 (add evidence), ?case=<id>&tab=<tab>, ?path=<case folder>.
import { useCallback, useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ChevronRight, Moon, Rows3, Rows4, Sun } from 'lucide-react';
import { whenBridge, bridge, useDesktop } from '../lib/desktop';
import { useDensity } from '../lib/density';
import { Badge, Button, Chip, Dialog, IconButton } from '../ui';
import { papi } from './api';
import { rememberRecent } from './recent';
import { useNotify } from './notify';
import { Field, TextInput, useKey } from './bits';
import Sidebar from './Sidebar';
import StartScreen from './StartScreen';
import Wizard from './wizard/Wizard';
import Dashboard, { type DashTab } from './dashboard/Dashboard';
import { AcquireWizard } from '../features/acquire';
import { ArraysTool } from '../features/volarrays';

export type View =
  | { kind: 'start' }
  | { kind: 'new' }
  | { kind: 'add'; cid: string }
  | { kind: 'case'; cid: string; tab: DashTab }
  | { kind: 'acquire'; cid?: string }
  | { kind: 'arrays'; cid: string };

const TABS: DashTab[] = ['processing', 'evidence', 'issues', 'log'];
export const TAB_TITLE: Record<DashTab, string> = { processing: 'Processing', evidence: 'Evidence & activity', issues: 'Problem items', log: 'Processing log' };

function viewFromUrl(): View {
  const u = new URLSearchParams(window.location.search);
  const cid = u.get('case');
  if (cid) {
    if (u.get('add')) return { kind: 'add', cid };
    if (u.get('arrays')) return { kind: 'arrays', cid };
    const t = u.get('tab') as DashTab | null;
    return { kind: 'case', cid, tab: t && TABS.includes(t) ? t : 'processing' };
  }
  if (u.get('new')) return { kind: 'new' };
  if (u.get('acquire')) return { kind: 'acquire', cid: u.get('acq_case') || undefined };
  return { kind: 'start' };
}

function urlFor(v: View): string {
  const base = window.location.pathname.replace(/[^/]*$/, '') || '/process/';
  const u = new URLSearchParams();
  if (v.kind === 'new') u.set('new', '1');
  if (v.kind === 'add') { u.set('case', v.cid); u.set('add', '1'); }
  if (v.kind === 'case') { u.set('case', v.cid); if (v.tab !== 'processing') u.set('tab', v.tab); }
  if (v.kind === 'acquire') { u.set('acquire', '1'); if (v.cid) u.set('acq_case', v.cid); }
  if (v.kind === 'arrays') { u.set('case', v.cid); u.set('arrays', '1'); }
  const s = u.toString();
  return base + (s ? `?${s}` : '');
}

export type Go = (v: View, opts?: { replace?: boolean }) => void;

const THEME_KEY = 'cp.theme.v2';
function useTheme() {
  const [theme, setThemeState] = useState<'dark' | 'light'>(() => (document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'));
  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  const setTheme = useCallback((t: 'dark' | 'light') => {
    setThemeState(t);
    try { localStorage.setItem(THEME_KEY, t); } catch { /* ignore */ }
  }, []);
  return [theme, setTheme] as const;
}

function OpenByPath({ open, onClose, onOpen }: { open: boolean; onClose: () => void; onOpen: (p: string) => void }) {
  const [path, setPath] = useState('');
  const submit = () => path.trim() && onOpen(path.trim());
  return (
    <Dialog open={open} onClose={onClose} title="Open case" size="md"
      description="Running in a browser — type the full path on the machine running the processing service."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!path.trim()} onClick={submit}>Open case</Button></>}>
      <Field label={<>Case folder (<span className="ui-mono">*.case</span>) or its <span className="ui-mono">case.db</span></>} htmlFor="pp-open-path">
        <TextInput id="pp-open-path" mono autoFocus value={path} onChange={(e) => setPath(e.target.value)} placeholder="D:\Cases\Operation-Nightjar.case"
          onKeyDown={(e) => { if (e.key === 'Enter') submit(); }} />
      </Field>
    </Dialog>
  );
}

export default function App() {
  const [view, setView] = useState<View>(viewFromUrl);
  const [theme, setTheme] = useTheme();
  const [density, setDensity] = useDensity();
  const [opening, setOpening] = useState<string | null>(null);
  const [byPath, setByPath] = useState(false);
  const [focusEv, setFocusEv] = useState<number | null>(null);
  const notify = useNotify();
  const desk = useDesktop();
  const scroller = useRef<HTMLDivElement>(null);

  const go: Go = useCallback((v, opts) => {
    const url = urlFor(v);
    if (opts?.replace) window.history.replaceState(null, '', url);
    else window.history.pushState(null, '', url);
    setView(v);
    scroller.current?.scrollTo(0, 0);
  }, []);

  useEffect(() => {
    const h = () => setView(viewFromUrl());
    window.addEventListener('popstate', h);
    return () => window.removeEventListener('popstate', h);
  }, []);

  const openPath = useCallback(async (path: string, replace = false) => {
    setOpening(path);
    try {
      const c = await papi.openCase(path);
      rememberRecent({ path: c.path, name: c.name, id: c.id });
      go({ kind: 'case', cid: c.id, tab: 'processing' }, { replace });
    } catch (e) {
      notify('error', 'Could not open case', (e as Error).message);
      if (replace) go({ kind: 'start' }, { replace: true });
    } finally {
      setOpening(null);
    }
  }, [go, notify]);

  const openCase = useCallback(async () => {
    if (desk.api) {
      try {
        const p = await desk.api.pick_case();
        if (p) void openPath(p);
      } catch (e) { notify('error', 'Could not open the folder picker', (e as Error).message); }
    } else setByPath(true);
  }, [desk.api, openPath, notify]);

  // ?path=<case folder> or the desktop shell's initial case (double-click on case.db / "Open with").
  useEffect(() => {
    const u = new URLSearchParams(window.location.search);
    const p = u.get('path');
    if (p) { void openPath(p, true); return; }
    if (u.get('case') || u.get('new')) return;
    let cancelled = false;
    whenBridge().then(async (b) => {
      if (!b || cancelled) return;
      try {
        const info = await b.app_info();
        if (info.initial_case && !cancelled) await openPath(info.initial_case, true);
      } catch { /* shell without app_info */ }
    });
    return () => { cancelled = true; };
  }, [openPath]);

  // Ctrl+N new case, Ctrl+O open case (not while a dialog is open)
  useKey((e) => {
    if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey) return false;
    if (document.querySelector('.ui-dialog')) return false;
    const k = e.key.toLowerCase();
    if (k === 'n') { go({ kind: 'new' }); return true; }
    if (k === 'o') { void openCase(); return true; }
    return false;
  });

  const cid = view.kind === 'case' || view.kind === 'add' || view.kind === 'arrays' ? view.cid : null;
  const info = useQuery({ queryKey: ['pinfo', cid], queryFn: () => papi.info(cid!), enabled: !!cid, staleTime: 30_000, retry: false, meta: { silent: true } });
  const status = useQuery({ queryKey: ['pstatus', cid], queryFn: () => papi.status(cid!), enabled: !!cid, staleTime: 5_000, meta: { silent: true } });
  const s = status.data && status.data.case.id === cid ? status.data : undefined;

  useEffect(() => {
    const title = info.data && cid ? `Arcanix MIRA Process — ${info.data.name}` : 'Arcanix MIRA Process';
    document.title = title;
    void bridge()?.set_title(title)?.catch?.(() => undefined);
  }, [info.data, cid]);

  const caseName = s?.case.name || info.data?.name || cid || '';
  const caseNo = s?.case.case_number || info.data?.case_number;
  const crumbs: string[] = view.kind === 'arrays' ? [caseName, 'RAID / multi-disk arrays'] : view.kind === 'acquire' ? ['Acquire image'] : view.kind === 'start' ? ['Start'] : view.kind === 'new' ? ['New case'] : view.kind === 'add' ? [caseName, 'Add evidence'] : [caseName, TAB_TITLE[view.tab]];
  const bg = s?.background_jobs || [];

  return (
    <div className="pp-app ui-app">
      <Sidebar view={view} go={go} status={s} caseName={caseName} caseNo={caseNo} onOpenCase={openCase} openPath={openPath} opening={opening}
        focusEv={focusEv} onFocusEv={(id) => { setFocusEv(id); if (cid) go({ kind: 'case', cid, tab: 'evidence' }); }} />
      <div className="pp-frame">
        <header className="pp-top">
          <nav className="pp-crumbs" aria-label="Breadcrumb">
            <span className="pp-crumbs__root">MIRA Process</span>
            {crumbs.map((c, i) => (
              <span key={i} className="pp-crumbs__part">
                <ChevronRight size={14} aria-hidden="true" className="pp-crumbs__sep" />
                {i === 0 && cid && crumbs.length > 1
                  ? <button type="button" className="pp-crumbs__link" onClick={() => go({ kind: 'case', cid, tab: 'processing' })}>{c}</button>
                  : <span className={i === crumbs.length - 1 ? 'pp-crumbs__cur' : ''}>{c}</span>}
              </span>
            ))}
            {cid && caseNo && <Badge tone="neutral" variant="outline" size="sm" caps={false}>{caseNo}</Badge>}
          </nav>
          <div className="pp-top__right">
            {s?.active && <Chip tone="cyan" size="sm" dot="cyan">Processing</Chip>}
            {bg.length > 0 && <Chip tone="neutral" size="sm" title="Other case jobs (keyword search, exports…)">{bg.map((j) => j.kind).join(', ')} job running</Chip>}
            <IconButton label={density === 'compact' ? 'Density: compact — switch to comfortable' : 'Density: comfortable — switch to compact'} variant="ghost" size="md"
              className="pp-density" aria-pressed={density === 'compact'}
              icon={density === 'compact' ? <Rows4 size={18} strokeWidth={1.75} /> : <Rows3 size={18} strokeWidth={1.75} />}
              onClick={() => setDensity(density === 'compact' ? 'comfortable' : 'compact')} />
            <IconButton label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'} variant="ghost" size="md"
              icon={theme === 'dark' ? <Sun size={18} strokeWidth={1.75} /> : <Moon size={18} strokeWidth={1.75} />}
              onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')} />
          </div>
        </header>
        <div className="pp-content ui-scroll" ref={scroller}>
          {view.kind === 'start' && <StartScreen go={go} openPath={openPath} onOpenCase={openCase} opening={opening} />}
          {view.kind === 'new' && <Wizard mode="new" go={go} />}
          {view.kind === 'add' && <Wizard key={view.cid} mode="add" cid={view.cid} go={go} />}
          {view.kind === 'acquire' && <AcquireWizard caseId={view.cid} onClose={() => (view.cid ? go({ kind: 'case', cid: view.cid, tab: 'evidence' }) : go({ kind: 'start' }))} />}
          {view.kind === 'arrays' && <ArraysTool key={view.cid} caseId={view.cid} onAddEvidence={() => go({ kind: 'add', cid: view.cid })} />}
          {view.kind === 'case' && <Dashboard key={view.cid} cid={view.cid} tab={view.tab} go={go} focusEv={focusEv} onFocusEv={setFocusEv} />}
        </div>
      </div>
      <OpenByPath open={byPath} onClose={() => setByPath(false)} onOpen={(p) => { setByPath(false); void openPath(p); }} />
    </div>
  );
}
