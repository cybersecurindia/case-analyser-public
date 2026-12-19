import { useEffect } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { FolderOpen, TriangleAlert } from 'lucide-react';
import { api } from '../api/client';
import type { CaseDetail } from '../api/types';
import { qk, useCaseId, useJobs } from '../lib/hooks';
import { bridge, useDesktop } from '../lib/desktop';
import { useAccelerators, type MenuItem } from '../components/Menu';
import { Button, Card, EmptyState } from '../ui';
import { WorkbenchProvider } from '../examine/workbench';
import { focusSearch, useExaminerMenus, useRefresh } from '../examine/menus';
import { lastViewKey, useShell } from '../examine/shell';
import { StatusBar } from '../examine/StatusBar';
import { OPENED_KEY } from '../examine/OpenCase';
import { CaseRail, CaseTopBar, useCaseView } from '../examine/chrome';
import { BookmarkDialogHost } from '../features';
import { IntegrityBanner } from '../features/court/IntegrityBanner';
import { DeepBanner } from '../features/speed';

function CaseShell({ cs, error }: { cs?: CaseDetail; error: unknown }) {
  const cid = useCaseId();
  const loc = useLocation();
  const nav = useNavigate();
  const shell = useShell();
  const { api: desk } = useDesktop();
  const view = useCaseView();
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
    const t = cs ? `Arcanix MIRA Examine — ${cs.name}` : 'Arcanix MIRA Examine';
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
    <div className="ex-shell ui-app">
      <CaseRail cid={cid} view={view} />
      <div className="ex-frame">
        <CaseTopBar cs={cs} cid={cid} menus={menus} view={view} />
        <main className="main ex-main" data-view={view}>
          {view !== 'court' && <IntegrityBanner cid={cid} link />}
          <DeepBanner cid={cid} />
          {error && !cs ? (
            <div className="page">
              <Card className="ex-error-card">
                <EmptyState
                  icon={<TriangleAlert size={22} />}
                  title={status === 404 ? 'Case not found' : 'Could not open case'}
                  description={<>{(error as Error).message}. The case may have been moved, or it was opened in an earlier session — open its folder again.</>}
                  actions={<>
                    <Button variant="primary" leadingIcon={<FolderOpen />} onClick={() => shell.pickAndOpen()}>Open case…</Button>
                    <Button onClick={() => nav('/')}>Start page</Button>
                  </>}
                />
              </Card>
            </div>
          ) : <Outlet />}
        </main>
        <StatusBar caseInfo={cs} jobs={jobs.data} />
        <BookmarkDialogHost />
      </div>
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
