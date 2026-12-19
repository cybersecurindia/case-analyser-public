// Menu bar definition for MIRA Examine (also the source of keyboard accelerators).
import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate, useNavigationType } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  Bookmark, Boxes, Clock, FileOutput, FileText, FilterIcon, FingerprintIcon, FolderOpen, FolderTree, Globe, Hash, HardDrive, KeyRound,
  BarChart3, CalendarClock, LayoutDashboard, ListChecks, MapPin, MessagesSquare, Network, RefreshCw, ScrollText, ShieldCheck, Tags, Waypoints, Workflow, X, Save,
  AppWindow, Search, FileBadge, ClipboardCheck, Images, PackageOpen, Package, Puzzle, Monitor, Smartphone, TabletSmartphone, Radar, ShieldAlert, AtSign, UsersRound, MapPinned, Bot, ScanFace, MonitorSmartphone, type LucideIcon,
} from 'lucide-react';
import { api } from '../api/client';
import type { CaseDetail } from '../api/types';
import { bridge, useDesktop } from '../lib/desktop';
import { saveNativeAs } from '../lib/files';
import { setTzMode, useTzMode } from '../lib/format';
import { openTimeZones } from '../features/tz';
import { qk, useTheme } from '../lib/hooks';
import { zoomIn, zoomOut, zoomReset } from '../lib/zoom';
import { useDensity } from '../lib/density';
import { SEP, type MenuItem, type TopMenu } from '../components/Menu';
import { Target } from 'lucide-react';
import { Clapperboard } from 'lucide-react';
import { ClipboardList, FileSignature, NotebookPen } from 'lucide-react';
import { BookTemplate } from 'lucide-react';
import { Star } from 'lucide-react';
import { FlaskConical } from 'lucide-react';
import { Plug } from 'lucide-react';
import { FolderDown } from 'lucide-react';
import { Binary } from 'lucide-react';
import { Bug } from 'lucide-react';
import { CalendarRange, Route } from 'lucide-react';
import { toast } from '../components/ui';
import { caseHome, useRecentCases, useShell } from './shell';
import { useWorkbench } from './workbench';
import { copyItem, openItemWindow } from './itemMenu';
import { openBookmarkDialog } from '../features';
import { useSearchParams } from 'react-router-dom';

export interface ViewDef { to: string; label: string; icon: LucideIcon; shortcut?: string; hint?: string }

/** Core views — Ctrl+1 … Ctrl+9 (order is the accelerator order; keep it stable for examiners' muscle memory). */
export const VIEWS: ViewDef[] = [
  { to: 'overview', label: 'Overview', icon: LayoutDashboard },
  { to: 'analyse', label: 'Analyse', icon: FilterIcon },
  { to: 'tree', label: 'File Tree', icon: FolderTree },
  { to: 'keywords', label: 'Keywords', icon: KeyRound },
  { to: 'entities', label: 'Entities', icon: FingerprintIcon },
  { to: 'communications', label: 'Communications', icon: Network },
  { to: 'timeline', label: 'Timeline', icon: Clock },
  { to: 'artifacts', label: 'Artifacts', icon: Globe },
  { to: 'tags', label: 'Tags & export', icon: Tags },
].map((v, i) => ({ ...v, shortcut: `Ctrl+${i + 1}` }));

/** Feature pages (docs/FEATURES_B1.md) — Ctrl+Shift+1 … Ctrl+Shift+8. */
export const FEATURE_VIEWS: ViewDef[] = [
  { to: 'findings', label: 'Findings', icon: Bookmark, hint: 'Bookmarked evidence with linked data' },
  { to: 'conversations', label: 'Conversations', icon: MessagesSquare, hint: 'Chats as message threads' },
  { to: 'connections', label: 'Connections', icon: Waypoints, hint: 'Links between items, identifiers and people' },
  { to: 'locations', label: 'Locations', icon: MapPin, hint: 'GPS positions from pictures, videos and chats' },
  { to: 'reports', label: 'Reports', icon: FileBadge, hint: 'Court report builder' },
  { to: 'hashsets', label: 'Hash sets', icon: Hash, hint: 'Known-bad / known-good hash matching' },
  { to: 'search-terms', label: 'Search term report', icon: ListChecks, hint: 'Hits per search term' },
  { to: 'automation', label: 'Automation', icon: Workflow, hint: 'Rules that tag and bookmark automatically' },
].map((v, i) => ({ ...v, shortcut: `Ctrl+Shift+${i + 1}` }));

export const VIEWS2: ViewDef[] = [
  { to: 'evidence', label: 'Evidence', icon: HardDrive },
  { to: 'audit', label: 'Audit log', icon: ScrollText },
];

/** Feature bundle 2 pages (no accelerators: Ctrl+1…9 / Ctrl+Shift+1…8 are taken and must stay stable). */
export const FEATURE2_VIEWS: ViewDef[] = [
  { to: 'pictures', label: 'Pictures', icon: Images, hint: 'Picture gallery with similarity grouping' },
  { to: 'review', label: 'Review', icon: ClipboardCheck, hint: 'Review sets and coding' },
  { to: 'portable', label: 'Portable case', icon: PackageOpen, hint: 'Export a self-contained, read-only copy of the case' },
  { to: 'takeout', label: 'Google Takeout', icon: Package, hint: 'Takeout products, person profile, journeys, activity, logins' },
  { to: 'windows', label: 'Windows artifacts', icon: Monitor, hint: 'Registry, event logs, USB devices, program execution, file access' },
  { to: 'phone', label: 'Phone extractions', icon: Smartphone, hint: 'Cellebrite UFDR: device, messages, calls, contacts, apps, accounts, Wi-Fi, locations' },
  { to: 'devices', label: 'Devices & apps', icon: TabletSmartphone, hint: 'Mobile devices, extraction provenance, decoded apps with recovered records, installed apps, usage, UPI / bank transactions' },
  { to: 'socials', label: 'Social accounts', icon: AtSign, hint: 'Account data exports: Facebook, Instagram, WhatsApp, X, Snapchat, Telegram, Apple Messages, Signal' },
  { to: 'intel', label: 'Cross-case intelligence', icon: Radar, hint: 'Identifiers of this case seen in other cases on this workstation; where else have we seen…?' },
  { to: 'watchlists', label: 'Watch lists', icon: ShieldAlert, hint: 'Persons of interest and identifiers matched against every case' },
  { to: 'custom-artifacts', label: 'Custom artifacts', icon: Puzzle, hint: 'Examiner-defined parsers for apps the built-in parsers do not know' },
  { to: 'chronology', label: 'Chronology', icon: CalendarClock, hint: 'Dated facts with status, people and sources — court table export' },
  { to: 'dashboards', label: 'Dashboards', icon: BarChart3, hint: 'Pivot a measure by custodian, month, domain, tag, coding… — chart, table, Excel' },
  { to: 'tar', label: 'Technology-assisted review', icon: Target, hint: 'Continuous active learning: ranked review queue, recall estimate (elusion test), stopping record' },
  { to: 'persons', label: 'Persons', icon: UsersRound, hint: 'Person profiles: one person across numbers, e-mails, chat accounts, UPI IDs and devices — suggestions with evidence, your decisions' },
  { to: 'colocation', label: 'Co-location', icon: MapPinned, hint: 'When were two persons / devices near each other; who was near a place at a time' },
  { to: 'faces', label: 'Faces', icon: ScanFace, hint: 'Similar faces grouped across pictures — investigative aid, not identification' },
  { to: 'assistant', label: 'AI assistant', icon: Bot, hint: 'Offline AI questions and summaries with checked citations — investigative aid, not evidence' },
  { to: 'tag-stats', label: 'Tag statistics', icon: Tags, hint: 'Items per tag (with families), who tagged last, per custodian / evidence, review progress' },
  { to: 'key-evidence', label: 'Key evidence', icon: Star, hint: 'Starred items and records in your order of importance — notes, package / report / Excel export' },
  { to: 'app-finder', label: 'Possible app data', icon: FlaskConical, hint: 'Unknown app databases: tables that look like chats, calls, contacts, locations — heuristic candidates to verify and accept' },
  { to: 'raw-search', label: 'Raw search', icon: Binary, hint: 'Search the bytes of disk images (files, deleted data, slack, unallocated, partition gaps) in several encodings, GREP and hex' },
  { to: 'threat', label: 'Threat analysis', icon: Bug, hint: 'YARA and Sigma rules, IOC lists (CSV / STIX), entropy and PE facts — malware triage leads to verify' },
  { to: 'plugins', label: 'Plugins', icon: Plug, hint: 'Examiner plugins: parsers, enrichers, report sections and actions — install, permissions, enable per case, run log' },
  { to: 'provenance', label: 'File provenance', icon: Route, hint: 'Where a file came from and what happened to it: downloads, shortcuts, USB, copies, attachments — each link with its matching rule' },
  { to: 'super-timeline', label: 'Super timeline', icon: CalendarRange, hint: 'Every timestamped event (file system incl. $FN, records, e-mail, chats, logs) in one list — density, ±N minutes pivot, export' },
  { to: 'templates', label: 'Case templates', icon: BookTemplate, hint: 'Set-ups by crime type: keyword packs, priority-review rules, report outline, investigative checklist' },
];

/** Court workflow (signing, peer review, case diary): More views + Tools › Court workflow, not the View menu. */
export const COURT_VIEWS: ViewDef[] = [
  { to: 'diary', label: 'Case diary', icon: NotebookPen, hint: 'Time-stamped, append-only examination notes — the contemporaneous record' },
  { to: 'qa', label: 'Peer review (QA)', icon: ClipboardList, hint: 'Second-examiner checklist, verify / dispute findings, sign-off' },
  { to: 'signing', label: 'Digital signatures', icon: FileSignature, hint: 'Sign reports and exports with your DSC token; verify signatures' },
];

/** Documents activity (features/docactivity): More views only, not the View menu. */
export const DOC_VIEWS: ViewDef[] = [
  { to: 'doc-activity', label: 'Documents activity', icon: FileText, hint: 'Recent / opened documents across apps, unsaved buffers, recovered documents, sticky notes and cloud documents' },
];
/** Media artifacts (features/media): More views only, not the View menu. */
export const MEDIA_VIEWS: ViewDef[] = [
  { to: 'media-artifacts', label: 'Media artifacts', icon: Clapperboard, hint: 'Thumbnail caches (incl. deleted pictures), Live / Motion Photos, media-player history, browser-cache media and web-video fragments' },
];
/** Encryption & Credentials (features/crypto_credentials): More views only, not the View menu. */
export const CRYPTO_VIEWS: ViewDef[] = [
  { to: 'crypto', label: 'Encryption & credentials', icon: ShieldAlert, hint: 'BitLocker recovery keys, stored credentials, Wi-Fi keys, browser logins, keychains, encryption / anti-forensics tools and encrypted files' },
];
/** Remote access & file transfers (features/remoteaccess): More views + Tools menu, not the View menu. */
export const REMOTE_VIEWS: ViewDef[] = [
  { to: 'remote-access', label: 'Remote access', icon: MonitorSmartphone, hint: 'AnyDesk, TeamViewer, RDP, AirDroid … sessions, files sent / received and where they are in the case, files not found, fraud leads' },
];
export const ALL_VIEWS: ViewDef[] = [...VIEWS, ...FEATURE_VIEWS, ...FEATURE2_VIEWS, ...VIEWS2, ...COURT_VIEWS, ...DOC_VIEWS, ...MEDIA_VIEWS, ...CRYPTO_VIEWS, ...REMOTE_VIEWS];
export const viewDef = (to: string) => ALL_VIEWS.find((v) => v.to === to);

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

/** F5: re-fetch everything shown for the case (data changes when MIRA Process adds evidence). */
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
  const [density, setDensity] = useDensity();
  const tz = useTzMode();
  const recent = useRecentCases();
  const { status } = useDesktop();
  const h = useHistoryNav();
  const inCase = !!cid;
  const view = inCase ? loc.pathname.split('/')[3] : undefined;
  const go = (v: string) => cid && nav(`/cases/${encodeURIComponent(cid)}/${v}`);
  const viewItem = (v: ViewDef): MenuItem => ({ label: v.label, icon: <v.icon size={14} />, shortcut: v.shortcut, hint: v.hint, checked: view === v.to, disabled: !inCase, onClick: () => go(v.to) });
  const featureItem = (to: string, label?: string) => { const v = FEATURE_VIEWS.find((x) => x.to === to)!; return { ...viewItem(v), label: label ?? v.label }; };
  const focus = wb?.selection.focus ?? null;
  const [sp] = useSearchParams();
  const bookmarkId = focus ?? wb?.selection.ids[0] ?? null;
  const strHref = () => { const p = new URLSearchParams(); const q = sp.get('q'); const f = sp.get('f'); if (q) p.set('q', q); if (f) p.set('f', f); const s = p.toString(); return `search-terms${s ? `?${s}` : ''}`; };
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
        { ...featureItem('reports', 'Court report builder'), checked: undefined, shortcut: undefined },
        { label: 'Export portable case…', icon: <PackageOpen size={14} />, disabled: !inCase, onClick: () => go('portable') },
        SEP,
        { label: 'Exit', shortcut: status === 'desktop' ? 'Alt+F4' : undefined, onClick: shell.exitApp },
      ],
    },
    {
      label: 'Edit',
      items: [
        { label: 'Search…', icon: <Search size={14} />, shortcut: 'Ctrl+F', disabled: !inCase, onClick: search },
        { label: 'Add to findings…', icon: <Bookmark size={14} />, shortcut: 'Ctrl+B', disabled: !inCase || bookmarkId == null, onClick: () => { if (cid && bookmarkId != null) openBookmarkDialog(cid, { kind: 'item', item_id: bookmarkId }); } },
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
        ...VIEWS.map(viewItem),
        SEP,
        ...FEATURE_VIEWS.filter((v) => ['findings', 'conversations', 'connections', 'locations', 'reports'].includes(v.to)).map(viewItem),
        ...FEATURE2_VIEWS.filter((v) => v.to !== 'portable' && v.to !== 'custom-artifacts' && v.to !== 'phone' && v.to !== 'devices' && v.to !== 'socials' && v.to !== 'intel' && v.to !== 'watchlists' && v.to !== 'chronology' && v.to !== 'dashboards' && v.to !== 'tar' && v.to !== 'persons' && v.to !== 'colocation' && v.to !== 'faces' && v.to !== 'assistant' && v.to !== 'templates' && v.to !== 'tag-stats' && v.to !== 'key-evidence' && v.to !== 'app-finder' && v.to !== 'threat' && v.to !== 'raw-search' && v.to !== 'plugins' && v.to !== 'provenance' && v.to !== 'super-timeline').map(viewItem),
        SEP,
        ...VIEWS2.map(viewItem),
        SEP,
        { label: 'Back', shortcut: 'Alt+Left', disabled: !h.canBack, onClick: h.back },
        { label: 'Forward', shortcut: 'Alt+Right', disabled: !h.canForward, onClick: h.forward },
        { label: 'Refresh', icon: <RefreshCw size={14} />, shortcut: 'F5', onClick: refresh },
        SEP,
        { label: 'Dark theme', checked: theme === 'dark', shortcut: 'Ctrl+Shift+L', onClick: () => setTheme(theme === 'dark' ? 'light' : 'dark') },
        { label: 'Timestamps', submenu: [
          { label: 'UTC', checked: tz === 'utc', onClick: () => setTzMode('utc') },
          { label: 'Local time', checked: tz === 'local', onClick: () => setTzMode('local') },
          { label: 'Case time zone', checked: tz === 'case', disabled: !inCase, onClick: () => setTzMode('case') },
          SEP,
          { label: 'Time zones…', disabled: !inCase, onClick: () => cid && openTimeZones(cid) },
        ] },
        { label: 'Density', submenu: [
          { label: 'Compact', checked: density === 'compact', onClick: () => setDensity('compact') },
          { label: 'Comfortable', checked: density === 'comfortable', onClick: () => setDensity('comfortable') },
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
        featureItem('hashsets'),
        featureItem('search-terms'),
        { label: 'Search term report (current results)', icon: <ListChecks size={14} />, disabled: !inCase || view !== 'analyse', onClick: () => go(strHref()) },
        featureItem('automation'),
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'templates')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'intel')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'watchlists')!), hint: undefined },
        { label: 'Exception report…', icon: <FileBadge size={14} />, hint: 'Items not fully processed + source reconciliation', disabled: !inCase, onClick: () => go('reports?exceptions=1') },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'portable')!), hint: undefined },
        { label: 'Export data…', icon: <FolderDown size={14} />, hint: 'Copy files out: original folders, by category, deleted or carved — with manifest', disabled: !inCase, onClick: () => go('data-export') },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'custom-artifacts')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'chronology')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'dashboards')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'tar')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'faces')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'assistant')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'key-evidence')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'app-finder')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'provenance')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'super-timeline')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'raw-search')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'threat')!), hint: undefined },
        { ...viewItem(FEATURE2_VIEWS.find((v) => v.to === 'plugins')!), hint: undefined },
        { ...viewItem(REMOTE_VIEWS[0]), hint: undefined },
        SEP,
        { label: 'Verify case integrity', icon: <ShieldCheck size={14} />, disabled: !inCase, onClick: verify },
        { label: 'Court readiness…', icon: <FileBadge size={14} />, hint: 'Integrity check, Section 63 certificate draft, validation report', disabled: !inCase, onClick: () => go('court') },
        { label: 'Court workflow', icon: <FileSignature size={14} />, disabled: !inCase, submenu: COURT_VIEWS.map((v) => ({ label: v.label, icon: <v.icon size={14} />, hint: v.hint, disabled: !inCase, onClick: () => go(v.to) })) },
        { label: 'Audit log', icon: <ScrollText size={14} />, disabled: !inCase, onClick: () => go('audit') },
        SEP,
        { label: inCase ? 'Open in MIRA Process' : 'MIRA Process', icon: <Boxes size={14} />, onClick: () => shell.openProcessor(caseInfo?.path) },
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
        { label: 'About Arcanix MIRA Examine', onClick: () => shell.dialog('about') },
      ],
    },
  ];
}

const pick = (m: MenuItem) => ({ onClick: m.onClick });
export { caseHome };
