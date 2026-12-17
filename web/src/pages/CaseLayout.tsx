import { useEffect, useRef, useState } from 'react';
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  Boxes, Clock, FolderTree, HardDrive, KeyRound, LayoutDashboard, Moon, Network, ScrollText, Search, Sun, Tags, Users,
  Filter, Fingerprint, LoaderCircle, Globe, Briefcase,
} from 'lucide-react';
import { api } from '../api/client';
import { qk, useCaseId, useJobs, useTheme } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { pct, fmtNum, setTzMode, useTzMode } from '../lib/format';
import QueryHelp from '../components/QueryHelp';
import { Popover, Progress } from '../components/ui';

const NAV = [
  { to: 'overview', label: 'Overview', icon: LayoutDashboard },
  { to: 'analyse', label: 'Analyse', icon: Filter },
  { to: 'tree', label: 'File Tree', icon: FolderTree },
  { to: 'keywords', label: 'Keywords', icon: KeyRound },
  { to: 'entities', label: 'Entities', icon: Fingerprint },
  { to: 'communications', label: 'Communications', icon: Network },
  { to: 'timeline', label: 'Timeline', icon: Clock },
  { to: 'artifacts', label: 'Artifacts', icon: Globe },
  { to: 'tags', label: 'Tags & Export', icon: Tags },
];
const NAV2 = [
  { to: 'evidence', label: 'Evidence & Jobs', icon: HardDrive },
  { to: 'audit', label: 'Audit log', icon: ScrollText },
];

function JobIndicator() {
  const cid = useCaseId();
  const nav = useNavigate();
  const { data } = useJobs();
  const running = (data || []).filter((j) => j.status === 'running' || j.status === 'queued');
  if (!running.length) return null;
  const j = running[0];
  return (
    <div className="jobpill" onClick={() => nav(`/cases/${cid}/evidence`)} title="Open Evidence & Jobs">
      <LoaderCircle size={14} className="spin" color="var(--accent)" />
      <span><b style={{ textTransform: 'capitalize' }}>{j.kind}</b> · {j.phase || 'queued'}</span>
      <Progress value={pct(j.done, j.total)} indeterminate={!j.total} />
      <span className="faint">{j.total ? `${Math.round(pct(j.done, j.total))}%` : ''}{running.length > 1 ? ` +${running.length - 1}` : ''}</span>
    </div>
  );
}

function Settings() {
  const ref = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const tz = useTzMode();
  const [theme, setTheme] = useTheme();
  const [examiner, setExaminer] = useState(() => localStorage.getItem('ca.examiner') || '');
  return (
    <>
      <button className="btn ghost sm icon" title="Toggle theme" aria-label="Toggle theme" onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
        {theme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}
      </button>
      <button ref={ref} className="btn ghost sm" onClick={() => setOpen((o) => !o)} title="Examiner & display settings">
        <Users size={14} /> {examiner || 'Examiner'}
      </button>
      <Popover anchor={ref} open={open} onClose={() => setOpen(false)} align="right">
        <div className="col" style={{ padding: 14, width: 280 }}>
          <label className="field">Examiner name (recorded in audit log)
            <input className="input" value={examiner} placeholder="e.g. DS Kerr" onChange={(e) => { setExaminer(e.target.value); localStorage.setItem('ca.examiner', e.target.value); }} />
          </label>
          <div className="field small muted">Timestamps
            <div className="seg" style={{ marginTop: 4 }}>
              <button className={tz === 'utc' ? 'on' : ''} onClick={() => setTzMode('utc')}>UTC</button>
              <button className={tz === 'local' ? 'on' : ''} onClick={() => setTzMode('local')}>Local time</button>
            </div>
          </div>
        </div>
      </Popover>
    </>
  );
}

export default function CaseLayout() {
  const cid = useCaseId();
  const nav = useNavigate();
  const loc = useLocation();
  const onAnalyse = loc.pathname.endsWith('/analyse');
  const compact = onAnalyse || loc.pathname.endsWith('/tree');
  const { data: cs } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid) });
  const [q, setQ] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.key !== '/' || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable) return;
      const el = document.querySelector<HTMLInputElement>('[data-search-focus]');
      if (el) { e.preventDefault(); el.focus(); el.select(); }
    };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  }, []);

  useEffect(() => { document.title = cs ? `${cs.name} — Case Analyser` : 'Case Analyser'; }, [cs]);

  return (
    <div className={`shell ${compact ? 'compact' : ''}`}>
      <header className="topbar">
        <Link to="/" className="brand"><span className="brand-logo"><Search size={14} strokeWidth={2.6} /></span><span className="nl">Case Analyser</span></Link>
        <div className="case-name">
          <Briefcase size={15} color="var(--text-3)" />
          <span className="ellipsis" style={{ maxWidth: 300 }}>{cs?.name ?? '…'}</span>
          {cs && <span className="badge">{fmtNum(cs.items)} items</span>}
        </div>
        {!onAnalyse ? (
          <form className="global-search" onSubmit={(e) => { e.preventDefault(); nav(analyseHref(cid, { q: q.trim() })); }}>
            <Search size={15} className="lead" />
            <input ref={inputRef} data-search-focus className="input" placeholder='Search everything…  e.g. "bank transfer" from:alice  ext:pdf' value={q} onChange={(e) => setQ(e.target.value)} />
            <div className="trail"><span className="kbd">/</span><QueryHelp onInsert={(s) => setQ((x) => (x ? x + ' ' : '') + s)} /></div>
          </form>
        ) : <div style={{ flex: 1 }} />}
        <JobIndicator />
        <Settings />
      </header>
      <nav className="sidenav" aria-label="Case sections">
        {NAV.map((n) => <NavLink key={n.to} to={n.to} title={n.label}><n.icon size={16} /><span className="nl">{n.label}</span></NavLink>)}
        <div className="navsec section-title">Case</div>
        {NAV2.map((n) => <NavLink key={n.to} to={n.to} title={n.label}><n.icon size={16} /><span className="nl">{n.label}</span></NavLink>)}
        <div style={{ flex: 1 }} />
        <div className="faint tiny nl" style={{ padding: '8px 10px' }}><Boxes size={12} style={{ verticalAlign: -2 }} /> Self-contained case · read-only evidence</div>
      </nav>
      <main className="main"><Outlet /></main>
    </div>
  );
}
