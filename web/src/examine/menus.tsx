// Menu bar definition for Case Examiner (also the source of keyboard accelerators).
import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate, useNavigationType } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  Boxes, Clock, FileOutput, FileText, FilterIcon, FingerprintIcon, FolderOpen, FolderTree, Globe, HardDrive, KeyRound,
  LayoutDashboard, Network, RefreshCw, ScrollText, ShieldCheck, Tags, X, Save, AppWindow, Search,
} from 'lucide-react';
import { api } from '../api/client';
import type { CaseDetail } from '../api/types';
import { bridge, useDesktop } from '../lib/desktop';
import { saveNativeAs } from '../lib/files';
import { setTzMode, useTzMode } from '../lib/format';
import { qk, useTheme } from '../lib/hooks';
import { zoomIn, zoomOut, zoomReset } from '../lib/zoom';
import { SEP, type MenuItem, type TopMenu } from '../components/Menu';
import { toast } from '../components/ui';
import { caseHome, useRecentCases, useShell } from './shell';
import { useWorkbench } from './workbench';
import { copyItem, openItemWindow } from './itemMenu';

export const VIEWS = [
  { to: 'overview', label: 'Overview', icon: LayoutDashboard },
  { to: 'analyse', label: 'Analyse', icon: FilterIcon },
  { to: 'tree', label: 'File Tree', icon: FolderTree },
  { to: 'keywords', label: 'Keywords', icon: KeyRound },
  { to: 'entities', label: 'Entities', icon: FingerprintIcon },
  { to: 'communications', label: 'Communications', icon: Network },
  { to: 'timeline', label: 'Timeline', icon: Clock },
  { to: 'artifacts', label: 'Artifacts', icon: Globe },
  { to: 'tags', label: 'Tags & Reports', icon: Tags },
];
export const VIEWS2 = [
  { to: 'evidence', label: 'Evidence', icon: HardDrive },
  { to: 'audit', label: 'Audit log', icon: ScrollText },
];

/** Back/forward availability for the in-window navigation buttons (no browser chrome on the desktop). */
const hist = { max: 0 };
export function useHistoryNav() {
  const loc = useLocation();
  const type = useNavigationType();
  const nav = useNavigate();
  const idx = (window.history.state as { idx?: number } | null)?.idx ?? 0;
  const [, force] = useState(0);
  const last = useRef(loc.key);
  useEffect(() => {
    if (last.current === loc.key) return;
    last.current = loc.key;
    if (type === 'PUSH') hist.max = idx; else hist.max = Math.max(hist.max, idx);
    force((n) => n + 1);
  }, [loc.key, type, idx]);
  return { canBack: idx > 0, canForward: idx < hist.max, back: () => nav(-1), forward: () => nav(1) };
}

export function focusSearch(): boolean {
  const el = document.querySelector<HTMLInputElement>('[data-search-focus]');
  if (!el) return false;
  el.focus();
  el.select();
  return true;
}

/** F5: re-fetch everything shown for the case (data changes when Case Processor adds evidence). */
export function useRefresh(cid?: string) {
  const qc = useQueryClient();
  return () => {
    if (cid) qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid });
    qc.invalidateQueries({ queryKey: ['recent'] });
    qc.invalidateQueries({ queryKey: ['cases'] });
    toast('info', 'Refreshed', cid ? 'Case data reloaded.' : undefined);
  };
}

export function useExaminerMenus({ cid, caseInfo }: { cid?: string; caseInfo?: CaseDetail }): TopMenu[] {
  const shell = useShell();
  const nav = useNavigate();
  const loc = useLocation();
  const qc = useQueryClient();
  const wb = useWorkbench();
  const [theme, setTheme] = useTheme();
  const tz = useTzMode();
  const recent = useRecentCases();
  const { status } = useDesktop();
  const h = useHistoryNav();
  const inCase = !!cid;
  const view = inCase ? loc.pathname.split('/')[3] : undefined;
  const go = (v: string) => cid && nav(`/cases/${encodeURIComponent(cid)}/${v}`);
  const focus = wb?.selection.focus ?? null;
  const targets = wb ? (wb.selection.ids.length ? wb.selection.ids : focus != null ? [focus] : []) : [];

  const refresh = useRefresh(cid);
  const verify = async () => {
    if (!cid) return;
    try {
      await api.verify(cid);
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'jobs') });
      toast('info', 'Integrity verification started', 'Every stored native is being re-hashed. Progress is shown in the status bar.');
    } catch (e) { toast('error', 'Verification failed to start', (e as Error).message); }
  };
  const search = () => {
    if (focusSearch()) return;
    if (cid) { nav(`/cases/${encodeURIComponent(cid)}/analyse`); setTimeout(focusSearch, 120); }
  };
  const focusDetail = async () => (focus != null && cid ? qc.fetchQuery({ queryKey: qk.sub(cid, 'item', focus), queryFn: () => api.item(cid, focus), staleTime: 60_000 }) : null);

  const recentItems: MenuItem[] = (recent.data || []).slice(0, 10).map((r, i) => ({
    id: `r${i}`,
    label: <span className="row" style={{ gap: 8 }}><span className="faint" style={{ width: 14 }}>{i + 1}</span>{r.name}</span>,
    hint: r.path || r.id,
    onClick: () => (r.path && status === 'desktop' ? shell.openPath(r.path) : r.id ? shell.openId(r.id, 'last', r.path) : r.path ? shell.openPath(r.path) : undefined),
  }));

  return [
    {
      label: 'File',
      items: [
        { label: 'Open case…', icon: <FolderOpen size={14} />, shortcut: 'Ctrl+O', onClick: () => { shell.pickAndOpen(); } },
        { label: 'Recent cases', submenu: recentItems.length ? recentItems : [{ label: 'No recent cases', disabled: true }] },
        { label: 'Close case', icon: <X size={14} />, shortcut: 'Ctrl+F4', disabled: !inCase, onClick: shell.closeCase },
        SEP,
        { label: 'Open item in new window', icon: <AppWindow size={14} />, shortcut: 'Ctrl+Shift+N', disabled: focus == null, onClick: () => { if (cid && focus != null) openItemWindow(cid, focus); } },
        { label: 'Save native as…', icon: <Save size={14} />, shortcut: 'Ctrl+S', disabled: focus == null, onClick: async () => { const d = await focusDetail(); if (d && cid && !d.is_dir) saveNativeAs(cid, d); } },
        SEP,
        { label: targets.length ? `Export ${targets.length > 1 ? `${targets.length} items` : 'item'}…` : 'Export…', icon: <FileOutput size={14} />, shortcut: 'Ctrl+E', disabled: !inCase, onClick: () => wb?.openExport(wb.selection.ids.length ? 'selected' : undefined) },
        { label: 'Generate report…', icon: <FileText size={14} />, shortcut: 'Ctrl+Shift+R', disabled: !inCase, onClick: () => wb?.openReport() },
        SEP,
        { label: 'Exit', shortcut: status === 'desktop' ? 'Alt+F4' : undefined, onClick: shell.exitApp },
      ],
    },
    {
      label: 'Edit',
      items: [
        { label: 'Search…', icon: <Search size={14} />, shortcut: 'Ctrl+F', disabled: !inCase, onClick: search },
        { label: targets.length > 1 ? `Tag ${targets.length} items…` : 'Tag…', icon: <Tags size={14} />, shortcut: 'Ctrl+T', disabled: !inCase, onClick: () => wb?.openTag() },
        SEP,
        { label: 'Copy item name', disabled: focus == null, ...pick(copyItem('Name', async () => (await focusDetail())?.name)) },
        { label: 'Copy item path', disabled: focus == null, ...pick(copyItem('Path', async () => { const d = await focusDetail(); return d ? d.vpath.replace(/^ev\d+:\//, '/').replace(/!\//g, ' ▸ ') : null; })) },
        { label: 'Copy SHA-256', disabled: focus == null, ...pick(copyItem('SHA-256', async () => (await focusDetail())?.sha256)) },
      ],
    },
    {
      label: 'View',
      items: [
        ...VIEWS.map<MenuItem>((v, i) => ({ label: v.label, icon: <v.icon size={14} />, shortcut: `Ctrl+${i + 1}`, checked: view === v.to, disabled: !inCase, onClick: () => go(v.to) })),
        ...VIEWS2.map<MenuItem>((v) => ({ label: v.label, icon: <v.icon size={14} />, checked: view === v.to, disabled: !inCase, onClick: () => go(v.to) })),
        SEP,
        { label: 'Back', shortcut: 'Alt+Left', disabled: !h.canBack, onClick: h.back },
        { label: 'Forward', shortcut: 'Alt+Right', disabled: !h.canForward, onClick: h.forward },
        { label: 'Refresh', icon: <RefreshCw size={14} />, shortcut: 'F5', onClick: refresh },
        SEP,
        { label: 'Dark theme', checked: theme === 'dark', shortcut: 'Ctrl+Shift+L', onClick: () => setTheme(theme === 'dark' ? 'light' : 'dark') },
        { label: 'Timestamps', submenu: [
          { label: 'UTC', checked: tz === 'utc', onClick: () => setTzMode('utc') },
          { label: 'Local time', checked: tz === 'local', onClick: () => setTzMode('local') },
        ] },
        SEP,
        { label: 'Zoom in', shortcut: 'Ctrl+Plus', onClick: zoomIn },
        { label: 'Zoom out', shortcut: 'Ctrl+Minus', onClick: zoomOut },
        { label: 'Actual size', shortcut: 'Ctrl+0', onClick: zoomReset },
      ],
    },
    {
      label: 'Tools',
      items: [
        { label: 'Keyword lists', icon: <KeyRound size={14} />, disabled: !inCase, onClick: () => go('keywords') },
        { label: 'Verify case integrity', icon: <ShieldCheck size={14} />, disabled: !inCase, onClick: verify },
        { label: 'Audit log', icon: <ScrollText size={14} />, disabled: !inCase, onClick: () => go('audit') },
        SEP,
        { label: inCase ? 'Open in Case Processor' : 'Case Processor', icon: <Boxes size={14} />, onClick: () => shell.openProcessor(caseInfo?.path) },
        ...(inCase && status === 'desktop' && caseInfo?.path ? [{ label: 'Show case folder', icon: <FolderOpen size={14} />, onClick: () => { bridge()?.reveal(caseInfo.path!); } }] : []),
        SEP,
        { label: 'Options…', onClick: () => shell.dialog('options') },
      ],
    },
    {
      label: 'Help',
      items: [
        { label: 'Query syntax', shortcut: 'F1', onClick: () => shell.dialog('query') },
        { label: 'Keyboard shortcuts', onClick: () => shell.dialog('shortcuts') },
        SEP,
        { label: 'About Case Examiner', onClick: () => shell.dialog('about') },
      ],
    },
  ];
}

const pick = (m: MenuItem) => ({ onClick: m.onClick });
export { caseHome };
