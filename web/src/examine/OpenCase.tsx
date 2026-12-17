// Start screen of Case Examiner: open a processed case (native picker on the desktop), recent cases,
// hand-off to Case Processor. Also resolves deep links: /examine/?case=<id>[&item=<id>&popout=1] and ?path=<case folder>.
import { useEffect, useRef } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Boxes, Copy, FolderOpen, FolderSearch, MousePointerClick, RefreshCw, Search } from 'lucide-react';
import { bridge, useDesktop } from '../lib/desktop';
import { copyText } from '../lib/clipboard';
import { MenuBar, SEP, useAccelerators, useContextMenu } from '../components/Menu';
import { SkeletonRows, toast } from '../components/ui';
import { caseHome, RecentRow, useAppInfo, useRecentCases, useShell, type RecentEntry } from './shell';
import { useExaminerMenus } from './menus';
import { StatusBar } from './StatusBar';

export const OPENED_KEY = 'ca.caseOpenedInWindow';

export default function OpenCase() {
  const shell = useShell();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const { status, api: desk } = useDesktop();
  const info = useAppInfo();
  const recent = useRecentCases();
  const ctx = useContextMenu();
  const menus = useExaminerMenus({});
  useAccelerators(menus);
  const handled = useRef(false);

  // deep links + case passed on the command line (CaseExaminer.exe <case path>)
  useEffect(() => {
    if (handled.current) return;
    const cid = params.get('case');
    const item = Number(params.get('item')) || null;
    const path = params.get('path') || params.get('open');
    if (cid) {
      handled.current = true;
      if (item && params.get('popout')) nav(`/cases/${encodeURIComponent(cid)}/item/${item}`, { replace: true });
      else if (item) nav(`/cases/${encodeURIComponent(cid)}/analyse?f=${encodeURIComponent(JSON.stringify({ ids: [item] }))}&item=${item}`, { replace: true });
      else nav(caseHome(cid), { replace: true });
      return;
    }
    if (path) { handled.current = true; shell.openPath(path, 'overview'); return; }
    // case given on the command line: open it once per window (not again after File › Close case)
    if (status === 'desktop' && info.data?.initial_case) {
      let done = false;
      try { done = sessionStorage.getItem(OPENED_KEY) === '1'; } catch { /* ignore */ }
      handled.current = true;
      if (!done) shell.openPath(info.data.initial_case, 'overview');
    }
  }, [params, status, info.data, nav, shell]);

  useEffect(() => {
    document.title = 'Case Examiner';
    desk?.set_title('Case Examiner').catch(() => {});
  }, [desk]);

  const open = (r: RecentEntry) => {
    if (r.path && (status === 'desktop' || !r.id)) shell.openPath(r.path);
    else if (r.id) shell.openId(r.id, 'last', r.path);
  };
  const rowMenu = (e: React.MouseEvent, r: RecentEntry) => ctx(e, [
    { label: 'Open', icon: <FolderOpen size={14} />, onClick: () => open(r) },
    { label: 'Open at Overview', onClick: () => (r.path && status === 'desktop' ? shell.openPath(r.path, 'overview') : r.id && shell.openId(r.id, 'overview', r.path)) },
    SEP,
    { label: 'Open in Case Processor', icon: <Boxes size={14} />, onClick: () => shell.openProcessor(r.path) },
    ...(status === 'desktop' && r.path ? [{ label: 'Show in folder', icon: <FolderSearch size={14} />, onClick: () => { bridge()?.reveal(r.path!); } }] : []),
    { label: 'Copy path', icon: <Copy size={14} />, disabled: !r.path, onClick: async () => { if (r.path && await copyText(r.path)) toast('info', 'Path copied', r.path); } },
  ]);

  const list = recent.data || [];
  return (
    <div className="app-frame">
      <MenuBar menus={menus} />
      <main className="start">
        <section className="start-hero">
          <div className="row" style={{ gap: 14, marginBottom: 26 }}>
            <span className="brand-logo" style={{ width: 44, height: 44, borderRadius: 11 }}><Search size={22} strokeWidth={2.6} /></span>
            <div>
              <h1>Case Examiner</h1>
              <div className="muted">Review, search and report on processed cases.</div>
            </div>
          </div>
          <button className="start-action primary" onClick={() => shell.pickAndOpen()} autoFocus>
            <FolderOpen size={22} />
            <span><b>Open case…</b><span>Choose a <span className="mono">.case</span> folder or its <span className="mono">case.db</span></span></span>
            <span className="kbd">Ctrl+O</span>
          </button>
          <button className="start-action" onClick={() => shell.openProcessor()}>
            <Boxes size={22} />
            <span><b>Process new evidence…</b><span>Create a case and add evidence in Case Processor</span></span>
          </button>
          <div className="drop-hint">
            <MousePointerClick size={16} />
            <span>Tip: double-click a case’s <span className="mono">case.db</span> in Explorer, or choose <b>Open with Case Examiner</b> on a <span className="mono">.case</span> folder, to open it directly.</span>
          </div>
        </section>
        <section className="start-recent">
          <div className="row" style={{ marginBottom: 8 }}>
            <div className="section-title">{status === 'desktop' ? 'Recent cases' : 'Cases'}</div>
            <span className="faint small">{list.length ? list.length : ''}</span>
            <div style={{ flex: 1 }} />
            <button className="btn ghost sm icon" title="Refresh" aria-label="Refresh list" onClick={() => recent.refetch()}><RefreshCw size={13} /></button>
          </div>
          <div className="card recent-list">
            {recent.isLoading || status === 'pending' ? <SkeletonRows n={4} /> : !list.length ? (
              <div className="faint" style={{ padding: 24, textAlign: 'center' }}>No recent cases yet. Use <b>Open case…</b> to browse to a case folder.</div>
            ) : list.map((r, i) => <RecentRow key={`${r.path}|${r.id}|${i}`} r={r} onOpen={() => open(r)} onContext={(e) => rowMenu(e, r)} />)}
          </div>
        </section>
      </main>
      <StatusBar />
    </div>
  );
}
