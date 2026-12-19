// Start screen of MIRA Examine: open a processed case (native picker on the desktop), recent cases,
// hand-off to MIRA Process. Also resolves deep links: /examine/?case=<id>[&item=<id>&popout=1] and ?path=<case folder>.
import { useEffect, useRef } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowRight, Boxes, RefreshCw, Copy, FolderOpen, FolderSearch, Lock, MousePointerClick, ScrollText, ShieldCheck } from 'lucide-react';
import { bridge, useDesktop } from '../lib/desktop';
import { copyText } from '../lib/clipboard';
import { SEP, useAccelerators, useContextMenu } from '../components/Menu';
import { SkeletonRows, toast } from '../components/ui';
import { Card, EmptyState, IconButton } from '../ui';
import { PlainTopBar, StartRail } from './chrome';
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
    document.title = 'Arcanix MIRA Examine';
    desk?.set_title('Arcanix MIRA Examine').catch(() => {});
  }, [desk]);

  const open = (r: RecentEntry) => {
    if (r.path && (status === 'desktop' || !r.id)) shell.openPath(r.path);
    else if (r.id) shell.openId(r.id, 'last', r.path);
  };
  const rowMenu = (e: React.MouseEvent, r: RecentEntry) => ctx(e, [
    { label: 'Open', icon: <FolderOpen size={14} />, onClick: () => open(r) },
    { label: 'Open at Overview', onClick: () => (r.path && status === 'desktop' ? shell.openPath(r.path, 'overview') : r.id && shell.openId(r.id, 'overview', r.path)) },
    SEP,
    { label: 'Open in MIRA Process', icon: <Boxes size={14} />, onClick: () => shell.openProcessor(r.path) },
    ...(status === 'desktop' && r.path ? [{ label: 'Show in folder', icon: <FolderSearch size={14} />, onClick: () => { bridge()?.reveal(r.path!); } }] : []),
    { label: 'Copy path', icon: <Copy size={14} />, disabled: !r.path, onClick: async () => { if (r.path && await copyText(r.path)) toast('info', 'Path copied', r.path); } },
  ]);

  const list = recent.data || [];
  return (
    <div className="ex-shell ui-app">
      <StartRail />
      <div className="ex-frame">
        <PlainTopBar menus={menus} />
        <main className="ex-start">
          <div className="ex-start__inner">
            <section className="ex-start__hero">
              <h1 className="ui-display-xl ex-start__title">MIRA Examine</h1>
              <p className="ex-start__sub">Review, search and report on processed cases. Evidence is always opened read-only.</p>
              <div className="ex-start__actions">
                <button className="start-action primary ui-surface-dark" onClick={() => shell.pickAndOpen()} autoFocus>
                  <span className="start-action__ic"><FolderOpen size={22} /></span>
                  <span className="start-action__text"><b>Open case…</b><span>Choose a <span className="mono">.case</span> folder or its <span className="mono">case.db</span></span></span>
                  <span className="kbd">Ctrl+O</span>
                </button>
                <button className="start-action" onClick={() => shell.openProcessor()}>
                  <span className="start-action__ic"><Boxes size={22} /></span>
                  <span className="start-action__text"><b>Process new evidence…</b><span>Create a case and add evidence in MIRA Process</span></span>
                  <ArrowRight size={18} className="start-action__go" />
                </button>
              </div>
              <div className="drop-hint">
                <MousePointerClick size={16} />
                <span>Tip: double-click a case’s <span className="mono">case.db</span> in Explorer, or choose <b>Open with MIRA Examine</b> on a <span className="mono">.case</span> folder, to open it directly.</span>
              </div>
              <div className="ex-start__facts">
                <div className="ex-fact"><Lock size={16} /><b>Read-only</b>Source evidence is never modified.</div>
                <div className="ex-fact"><ScrollText size={16} /><b>Audited</b>Views, exports and reports are logged.</div>
                <div className="ex-fact"><ShieldCheck size={16} /><b>Verifiable</b>Every native is SHA-256 hashed.</div>
              </div>
            </section>
            <Card className="ex-start__recent" title={status === 'desktop' ? 'Recent cases' : 'Cases'}
              subtitle={list.length ? `${list.length} case${list.length === 1 ? '' : 's'}` : undefined}
              action={<IconButton glyph="arrow" icon={<RefreshCw size={15} aria-hidden="true" />} variant="soft" size="sm" label="Refresh list" onClick={() => recent.refetch()} />}>
              <span className="section-title ui-sr-only">{status === 'desktop' ? 'Recent cases' : 'Cases'}</span>
              <div className="recent-list">
                {recent.isLoading || status === 'pending' ? <SkeletonRows n={4} /> : !list.length ? (
                  <EmptyState size="sm" icon={<FolderOpen size={20} />} title="No recent cases yet" description={<>Use <b>Open case…</b> to browse to a case folder.</>} />
                ) : list.map((r, i) => <RecentRow key={`${r.path}|${r.id}|${i}`} r={r} onOpen={() => open(r)} onContext={(e) => rowMenu(e, r)} />)}
              </div>
            </Card>
          </div>
        </main>
        <StatusBar />
      </div>
    </div>
  );
}
