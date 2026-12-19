// Case Examiner window chrome (docs/DESIGN.md "App chrome"): ref1 dark icon rail on the left, quiet top bar with the
// menu bar, case title, pill search, theme toggle and examiner avatar, and the slim status bar.
import { useRef, useState, type ReactNode } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Boxes, Briefcase, Ellipsis, FolderOpen, House, Lock, Moon, ScanSearch, Settings, Sun, TriangleAlert, UserRound } from 'lucide-react';
import { api } from '../api/client';
import type { CaseDetail } from '../api/types';
import { fmtNum } from '../lib/format';
import { qk, useExaminerName, useTheme } from '../lib/hooks';
import { useReviewed, unreviewedCount } from '../lib/reviewed';
import { analyseHref } from '../lib/searchState';
import { MenuBar, useContextMenu, type MenuItem, type TopMenu } from '../components/Menu';
import QueryHelp from '../components/QueryHelp';
import { Avatar, Badge, IconButton, IconRail, SearchField, Tooltip, type RailItem } from '../ui';
import { ALL_VIEWS, useHistoryNav, viewDef } from './menus';
import { useShell } from './shell';
import { useAppFinderNew } from '../features/appfinder/api';

/** Views on the rail, in rail order (DESIGN.md); the rest sit behind "More views". */
export const RAIL_VIEWS = ['overview', 'analyse', 'tree', 'pictures', 'review', 'findings', 'key-evidence', 'conversations', 'entities', 'connections', 'communications', 'timeline', 'keywords', 'locations', 'hashsets', 'reports'];
export const MORE_VIEWS = ['artifacts', 'tags', 'takeout', 'windows', 'phone', 'devices', 'socials', 'intel', 'watchlists', 'faces', 'tar', 'search-terms', 'automation', 'templates', 'portable', 'diary', 'qa', 'signing', 'evidence', 'audit', 'persons', 'colocation', 'tag-stats', 'key-evidence', 'app-finder', 'threat', 'raw-search', 'plugins', 'provenance', 'super-timeline', 'doc-activity', 'media-artifacts', 'crypto'];

const railLabel = (to: string) => {
  const v = viewDef(to);
  return v ? (v.shortcut ? `${v.label} (${v.shortcut})` : v.label) : to;
};

const Logo = () => (
  <span className="ex-logo" title="Case Examiner"><ScanSearch size={26} strokeWidth={2.3} aria-hidden="true" /></span>
);

/** Count dots: unreviewed Overview insights, known-bad hash hits (only when the hash-set backend answers). */
function useRailCounts(cid: string) {
  const ov = useQuery({ queryKey: qk.sub(cid, 'overview'), queryFn: () => api.overview(cid), enabled: !!cid });
  const [reviewed] = useReviewed(cid);
  const bad = useQuery({
    queryKey: qk.sub(cid, 'hash-hits-summary', 'known_bad'),
    queryFn: () => api.hashHitsSummary(cid, 'known_bad'),
    enabled: !!cid, retry: false, staleTime: 60_000, meta: { silent: true },
  });
  return { overview: unreviewedCount(ov.data?.insights, reviewed), hashsets: bad.data?.total ?? 0 };
}

export function CaseRail({ cid, view }: { cid: string; view: string }) {
  const nav = useNavigate();
  const shell = useShell();
  const ctx = useContextMenu();
  const counts = useRailCounts(cid);
  const afNew = useAppFinderNew(cid).data ?? 0;   // new "Possible app data" candidates (features/appfinder)
  const go = (to: string) => nav(`/cases/${encodeURIComponent(cid)}/${to}`);
  const items: RailItem[] = RAIL_VIEWS.map((to) => {
    const v = viewDef(to)!;
    return { id: to, icon: <v.icon />, label: railLabel(to), count: to === 'overview' ? counts.overview : to === 'hashsets' ? counts.hashsets : undefined };
  });
  items.push({ id: 'more', icon: <Ellipsis />, label: 'More views' });
  const moreMenu = (): MenuItem[] => MORE_VIEWS.map((to) => {
    const v = viewDef(to)!;
    return { label: to === 'app-finder' && afNew ? <>{v.label} <Badge size="sm" tone="info" variant="soft" aria-label={`${afNew} new`}>{fmtNum(afNew)}</Badge></> : v.label, icon: <v.icon size={14} />, shortcut: v.shortcut, checked: view === to, onClick: () => go(to) };
  });
  const active = RAIL_VIEWS.includes(view) ? view : MORE_VIEWS.includes(view) ? 'more' : undefined;
  return (
    <IconRail
      className="ex-rail"
      aria-label="Case views"
      logo={<Logo />}
      items={items}
      value={active}
      onChange={(id) => {
        if (id === 'more') {
          const b = document.querySelector('.ex-rail [aria-label="More views"]')?.getBoundingClientRect();
          if (b) ctx({ clientX: b.right + 10, clientY: b.top }, moreMenu());
          return;
        }
        if (id === 'settings') { shell.dialog('options'); return; }
        go(id);
      }}
      bottomItems={[{ id: 'settings', icon: <Settings />, label: 'Options' }]}
    />
  );
}

/** Rail of the start screen (no case open). */
export function StartRail() {
  const shell = useShell();
  return (
    <IconRail
      className="ex-rail"
      aria-label="Case Examiner"
      logo={<Logo />}
      value="home"
      items={[
        { id: 'home', icon: <House />, label: 'Start' },
        { id: 'open', icon: <FolderOpen />, label: 'Open case… (Ctrl+O)' },
        { id: 'processor', icon: <Boxes />, label: 'Case Processor' },
      ]}
      bottomItems={[{ id: 'settings', icon: <Settings />, label: 'Options' }]}
      onChange={(id) => {
        if (id === 'open') shell.pickAndOpen();
        else if (id === 'processor') shell.openProcessor();
        else if (id === 'settings') shell.dialog('options');
      }}
    />
  );
}

export function ThemeToggle() {
  const [theme, setTheme] = useTheme();
  return (
    <IconButton variant="ghost" size="sm" label={theme === 'dark' ? 'Light theme (Ctrl+Shift+L)' : 'Dark theme (Ctrl+Shift+L)'}
      icon={theme === 'dark' ? <Sun size={17} strokeWidth={1.8} aria-hidden="true" /> : <Moon size={17} strokeWidth={1.8} aria-hidden="true" />}
      onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')} />
  );
}

/** Examiner avatar (name recorded in the audit log) — click to change it in Options. */
export function ExaminerButton() {
  const shell = useShell();
  const examiner = useExaminerName();
  return (
    <Tooltip content={examiner ? `Examiner: ${examiner} — recorded in the audit log` : 'Set the examiner name recorded in the audit log'} placement="bottom-end">
      <button type="button" className="ex-avatar-btn" aria-label={examiner ? `Examiner ${examiner}, change` : 'Set examiner name'} onClick={() => shell.dialog('options')}>
        {examiner ? <Avatar name={examiner} size={32} /> : <span className="ex-avatar-empty"><UserRound size={16} aria-hidden="true" /></span>}
      </button>
    </Tooltip>
  );
}

function TopSearch({ cid }: { cid: string }) {
  const nav = useNavigate();
  const [q, setQ] = useState('');
  const ref = useRef<HTMLInputElement>(null);
  return (
    <SearchField
      ref={ref}
      className="ex-search"
      size="sm"
      value={q}
      onChange={setQ}
      onSubmit={(v) => nav(analyseHref(cid, { q: v.trim() }))}
      placeholder="Search this case…"
      label="Search this case (Ctrl+F)"
      shortcut="Ctrl F"
      data-search-focus=""
      trailing={<QueryHelp onInsert={(s) => { setQ((x) => (x ? `${x} ${s}` : s)); ref.current?.focus(); }} />}
    />
  );
}

/** Case flags from the case summary: read-only portable copy, not self-contained (source evidence still needed). */
export function CaseFlags({ cs }: { cs: CaseDetail }) {
  const portable = !!(cs.read_only || cs.portable_of);
  if (!portable && cs.self_contained !== false) return null;
  return (
    <span className="ex-flags">
      {portable && (
        <Tooltip content={cs.portable_of ? `Portable copy of “${cs.portable_of}”. Examination only — tags, notes and findings cannot be changed.` : 'This case is read-only: tags, notes and findings cannot be changed.'} placement="bottom">
          <span className="ex-flag" tabIndex={0}><Badge tone="info" variant="soft" size="sm" shape="pill" icon={<Lock />}>Read-only portable case</Badge></span>
        </Tooltip>
      )}
      {cs.self_contained === false && (
        <Tooltip content="Not self-contained: some evidence was indexed without stored originals, so the source media is still needed to open or export those files." placement="bottom">
          <span className="ex-flag" tabIndex={0}><Badge tone="warn" variant="soft" size="sm" shape="pill" icon={<TriangleAlert />}>Source required</Badge></span>
        </Tooltip>
      )}
    </span>
  );
}

/** Top bar inside the case frame. */
export function CaseTopBar({ cs, cid, menus, view }: { cs?: CaseDetail; cid: string; menus: TopMenu[]; view: string }) {
  const shell = useShell();
  const h = useHistoryNav();
  const label = viewDef(view)?.label;
  return (
    <header className="ex-topbar">
      <MenuBar menus={menus} />
      <span className="ex-topbar__sep" aria-hidden="true" />
      <div className="ex-topbar__nav">
        <IconButton glyph="prev" variant="ghost" size="sm" label="Back (Alt+←)" disabled={!h.canBack} onClick={h.back} />
        <IconButton glyph="next" variant="ghost" size="sm" label="Forward (Alt+→)" disabled={!h.canForward} onClick={h.forward} />
      </div>
      <button type="button" className="ex-case" onClick={() => shell.pickAndOpen()} title={`${cs?.path || cid}\nClick to open another case (Ctrl+O)`}>
        <Briefcase size={15} strokeWidth={1.8} aria-hidden="true" />
        <span className="ex-case__name">{cs?.name ?? '…'}</span>
        {label && view !== 'overview' && <><span className="ex-case__sep" aria-hidden="true">/</span><span className="ex-case__view">{label}</span></>}
      </button>
      {cs && <span className="ex-case__count ui-tnum" title="Indexed items in the case">{fmtNum(cs.items)} items</span>}
      {cs && <CaseFlags cs={cs} />}
      <span className="ex-topbar__spacer" />
      {view !== 'analyse' && <TopSearch cid={cid} />}
      <div className="ex-topbar__tools">
        <IconButton variant="ghost" size="sm" label="Add evidence in Case Processor" icon={<Boxes size={17} strokeWidth={1.8} aria-hidden="true" />} onClick={() => shell.openProcessor(cs?.path)} />
        <ThemeToggle />
        <ExaminerButton />
      </div>
    </header>
  );
}

/** Generic top bar (start screen, pop-out windows). */
export function PlainTopBar({ menus, children, right }: { menus?: TopMenu[]; children?: ReactNode; right?: ReactNode }) {
  return (
    <header className="ex-topbar">
      {menus && <MenuBar menus={menus} />}
      {children}
      <span className="ex-topbar__spacer" />
      {right}
      <div className="ex-topbar__tools">
        <ThemeToggle />
        <ExaminerButton />
      </div>
    </header>
  );
}

/** Current view segment of a case URL ("overview", "analyse", "conversations"…). */
export function useCaseView(): string {
  const loc = useLocation();
  return loc.pathname.split('/')[3] || 'overview';
}

export { ALL_VIEWS };
