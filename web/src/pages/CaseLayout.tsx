import { useEffect, useRef, useState } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  ArrowLeft, ArrowRight, Boxes, Briefcase, ChevronsLeft, ChevronsRight, FolderOpen, Moon, Search, Sun, TriangleAlert, type LucideIcon,
} from 'lucide-react';
import { api } from '../api/client';
import type { CaseDetail } from '../api/types';
import { qk, useCaseId, useJobs, useLocalStorage, useTheme } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { fmtNum } from '../lib/format';
import { bridge, useDesktop } from '../lib/desktop';
import QueryHelp from '../components/QueryHelp';
import { MenuBar, useAccelerators, type MenuItem } from '../components/Menu';
import { usePaneSize } from '../components/Splitter';
import { Empty } from '../components/ui';
import { WorkbenchProvider } from '../examine/workbench';
import { focusSearch, useExaminerMenus, useHistoryNav, useRefresh, VIEWS, VIEWS2 } from '../examine/menus';
import { lastViewKey, useShell } from '../examine/shell';
import { StatusBar } from '../examine/StatusBar';
import { OPENED_KEY } from '../examine/OpenCase';

function NavButton({ to, label, icon: Icon, active, compact }: { to: string; label: string; icon: LucideIcon; active: boolean; compact: boolean }) {
  const nav = useNavigate();
  const cid = useCaseId();
  return (
    <button className={`navbtn ${active ? 'active' : ''}`} title={compact ? label : undefined} aria-current={active ? 'page' : undefined}
      onClick={() => nav(`/cases/${encodeURIComponent(cid)}/${to}`)}>
      <Icon size={16} /><span className="nl">{label}</span>
    </button>
  );
}

function Toolbar({ cs, onAnalyse }: { cs?: CaseDetail; onAnalyse: boolean }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const h = useHistoryNav();
  const shell = useShell();
  const [theme, setTheme] = useTheme();
  const [q, setQ] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <div className="toolbar">
      <div className="tb-group">
        <button className="btn ghost sm icon" disabled={!h.canBack} onClick={h.back} title="Back (Alt+←)" aria-label="Back"><ArrowLeft size={15} /></button>
        <button className="btn ghost sm icon" disabled={!h.canForward} onClick={h.forward} title="Forward (Alt+→)" aria-label="Forward"><ArrowRight size={15} /></button>
      </div>
      <div className="tb-sep" />
      <button className="tb-case" onClick={() => shell.pickAndOpen()} title={`${cs?.path || cid}\nClick to open another case (Ctrl+O)`}>
        <Briefcase size={15} color="var(--accent)" />
        <span className="ellipsis" style={{ maxWidth: 280 }}>{cs?.name ?? '…'}</span>
        {cs && <span className="badge">{fmtNum(cs.items)} items</span>}
      </button>
      {!onAnalyse ? (
        <form className="global-search" onSubmit={(e) => { e.preventDefault(); nav(analyseHref(cid, { q: q.trim() })); }}>
          <Search size={15} className="lead" />
          <input ref={inputRef} data-search-focus className="input" placeholder='Search everything…  e.g. "bank transfer" from:alice  ext:pdf' value={q} onChange={(e) => setQ(e.target.value)} />
          <div className="trail"><span className="kbd">Ctrl+F</span><QueryHelp onInsert={(s) => setQ((x) => (x ? x + ' ' : '') + s)} /></div>
        </form>
      ) : <div style={{ flex: 1 }} />}
      <div className="tb-group">
        <button className="btn ghost sm" onClick={() => shell.openProcessor(cs?.path)} title="Add or process evidence in Case Processor"><Boxes size={14} /> Case Processor</button>
        <button className="btn ghost sm icon" title="Toggle theme (Ctrl+Shift+L)" aria-label="Toggle theme" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
          {theme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}
        </button>
      </div>
    </div>
  );
}

function CaseShell({ cs, error }: { cs?: CaseDetail; error: unknown }) {
  const cid = useCaseId();
  const loc = useLocation();
  const nav = useNavigate();
  const shell = useShell();
  const { api: desk } = useDesktop();
  const view = loc.pathname.split('/')[3] || 'overview';
  const onAnalyse = view === 'analyse';
  const [navMode, setNavMode] = useLocalStorage<'auto' | 'expanded' | 'collapsed'>('ca.navMode', 'auto');
  const compact = navMode === 'collapsed' || (navMode === 'auto' && (view === 'analyse' || view === 'tree'));
  const [navW, startNav, resetNav] = usePaneSize('ca.navW', 200, 160, 320);
  const jobs = useJobs();
  const menus = useExaminerMenus({ cid, caseInfo: cs });

  const refresh = useRefresh(cid);
  const extra: MenuItem[] = [
    { shortcut: 'Ctrl+R', accelOnly: true, onClick: refresh },
    { shortcut: '/', accelOnly: true, onClick: () => { focusSearch(); } },
  ];
  useAccelerators(menus, extra);

  // window title + remember the last view per case
  useEffect(() => {
    const t = cs ? `Case Examiner — ${cs.name}` : 'Case Examiner';
    document.title = t;
    desk?.set_title(t).catch(() => {});
  }, [cs?.name, desk]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    try { localStorage.setItem(lastViewKey(cid), loc.pathname.replace(/^\/examine/, '') + loc.search); } catch { /* ignore */ }
  }, [cid, loc.pathname, loc.search]);
  useEffect(() => { if (cs?.path) bridge()?.add_recent(cs.path).catch(() => {}); }, [cs?.path]);
  useEffect(() => { try { sessionStorage.setItem(OPENED_KEY, '1'); } catch { /* ignore */ } }, []);

  const status = (error as { status?: number } | null)?.status;
  return (
    <div className={`shell ${compact ? 'compact' : ''}`} style={{ ['--nav-w' as string]: `${compact ? 52 : navW}px` }}>
      <MenuBar menus={menus} />
      <Toolbar cs={cs} onAnalyse={onAnalyse} />
      <nav className="sidenav" aria-label="Case views">
        {VIEWS.map((n) => <NavButton key={n.to} {...n} active={view === n.to} compact={compact} />)}
        <div className="navsec section-title">Case</div>
        {VIEWS2.map((n) => <NavButton key={n.to} {...n} active={view === n.to} compact={compact} />)}
        <div style={{ flex: 1 }} />
        <button className="navbtn subtle" onClick={() => setNavMode(compact ? 'expanded' : 'collapsed')} title={compact ? 'Expand navigation' : 'Collapse navigation'}>
          {compact ? <ChevronsRight size={16} /> : <ChevronsLeft size={16} />}<span className="nl">Collapse</span>
        </button>
        {!compact && <div className="nav-splitter" onMouseDown={(e) => startNav(e, 1)} onDoubleClick={resetNav} title="Drag to resize" />}
      </nav>
      <main className="main">
        {error && !cs ? (
          <div className="page"><div className="card" style={{ marginTop: 40 }}>
            <Empty icon={<TriangleAlert size={22} />} title={status === 404 ? 'Case not found' : 'Could not open case'}
              action={<div className="row" style={{ justifyContent: 'center' }}><button className="btn primary" onClick={() => shell.pickAndOpen()}><FolderOpen size={14} /> Open case…</button><button className="btn" onClick={() => nav('/')}>Start page</button></div>}>
              {(error as Error).message}. The case may have been moved, or it was opened in an earlier session — open its folder again.
            </Empty>
          </div></div>
        ) : <Outlet />}
      </main>
      <StatusBar caseInfo={cs} jobs={jobs.data} />
    </div>
  );
}

export default function CaseLayout() {
  const cid = useCaseId();
  const { data: cs, error } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid), retry: false, meta: { silent: true } });
  return (
    <WorkbenchProvider cid={cid} caseInfo={cs}>
      <CaseShell cs={cs} error={error} />
    </WorkbenchProvider>
  );
}

