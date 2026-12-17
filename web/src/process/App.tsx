// Case Processor shell: start screen → new-case wizard / open case → processing dashboard.
// URL contract (docs/DESKTOP.md): /process/?case=<id> opens that case's dashboard directly.
// Also: ?new=1 (new-case wizard), ?case=<id>&add=1 (add evidence), ?case=<id>&tab=<tab>, ?path=<case folder>.
import { useCallback, useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ChevronRight, Cog, Moon, Sun } from 'lucide-react';
import { whenBridge, bridge } from '../lib/desktop';
import { useToast } from '../components/ui';
import { papi } from './api';
import { rememberRecent } from './recent';
import StartScreen from './StartScreen';
import Wizard from './wizard/Wizard';
import Dashboard, { type DashTab } from './dashboard/Dashboard';

export type View =
  | { kind: 'start' }
  | { kind: 'new' }
  | { kind: 'add'; cid: string }
  | { kind: 'case'; cid: string; tab: DashTab };

const TABS: DashTab[] = ['processing', 'evidence', 'issues', 'log'];

function viewFromUrl(): View {
  const u = new URLSearchParams(window.location.search);
  const cid = u.get('case');
  if (cid) {
    if (u.get('add')) return { kind: 'add', cid };
    const t = u.get('tab') as DashTab | null;
    return { kind: 'case', cid, tab: t && TABS.includes(t) ? t : 'processing' };
  }
  if (u.get('new')) return { kind: 'new' };
  return { kind: 'start' };
}

function urlFor(v: View): string {
  const base = window.location.pathname.replace(/[^/]*$/, '') || '/process/';
  const u = new URLSearchParams();
  if (v.kind === 'new') u.set('new', '1');
  if (v.kind === 'add') { u.set('case', v.cid); u.set('add', '1'); }
  if (v.kind === 'case') { u.set('case', v.cid); if (v.tab !== 'processing') u.set('tab', v.tab); }
  const s = u.toString();
  return base + (s ? `?${s}` : '');
}

export type Go = (v: View, opts?: { replace?: boolean }) => void;

function useTheme() {
  const [theme, setTheme] = useState<'dark' | 'light'>(() => (document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'));
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem('ca.theme', theme); } catch { /* ignore */ }
  }, [theme]);
  return [theme, setTheme] as const;
}

export default function App() {
  const [view, setView] = useState<View>(viewFromUrl);
  const [theme, setTheme] = useTheme();
  const [opening, setOpening] = useState<string | null>(null);
  const toast = useToast();

  const go: Go = useCallback((v, opts) => {
    const url = urlFor(v);
    if (opts?.replace) window.history.replaceState(null, '', url);
    else window.history.pushState(null, '', url);
    setView(v);
    window.scrollTo(0, 0);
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
      toast('error', 'Could not open case', (e as Error).message);
      if (replace) go({ kind: 'start' }, { replace: true });
    } finally {
      setOpening(null);
    }
  }, [go, toast]);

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

  const cid = view.kind === 'case' || view.kind === 'add' ? view.cid : null;
  const info = useQuery({ queryKey: ['pinfo', cid], queryFn: () => papi.info(cid!), enabled: !!cid, staleTime: 30_000, retry: false, meta: { silent: true } });

  useEffect(() => {
    const title = info.data && cid ? `${info.data.name} — Case Processor` : 'Case Processor';
    document.title = title;
    void bridge()?.set_title(title)?.catch?.(() => undefined);
  }, [info.data, cid]);

  return (
    <div className="pp-app">
      <header className="pp-top">
        <button className="pp-brand" onClick={() => go({ kind: 'start' })} title="Start screen">
          <span className="pp-logo"><Cog size={15} strokeWidth={2.4} /></span>
          <span>Case Processor</span>
        </button>
        {cid && (
          <div className="pp-crumb">
            <ChevronRight size={14} className="faint" />
            <button className="pp-crumb-b" onClick={() => go({ kind: 'case', cid, tab: 'processing' })}>{info.data?.name || cid}</button>
            {info.data?.case_number && <span className="pp-casenum">{info.data.case_number}</span>}
            {view.kind === 'add' && <><ChevronRight size={14} className="faint" /><span className="muted">Add evidence</span></>}
          </div>
        )}
        {view.kind === 'new' && <div className="pp-crumb"><ChevronRight size={14} className="faint" /><span className="muted">New case</span></div>}
        <div className="grow" />
        <button className="btn ghost sm icon" aria-label="Toggle theme" title={theme === 'dark' ? 'Light theme' : 'Dark theme'}
          onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}</button>
      </header>
      <div className="pp-body">
        {view.kind === 'start' && <StartScreen go={go} openPath={openPath} opening={opening} />}
        {view.kind === 'new' && <Wizard mode="new" go={go} />}
        {view.kind === 'add' && <Wizard mode="add" cid={view.cid} go={go} />}
        {view.kind === 'case' && <Dashboard key={view.cid} cid={view.cid} tab={view.tab} go={go} />}
      </div>
    </div>
  );
}
