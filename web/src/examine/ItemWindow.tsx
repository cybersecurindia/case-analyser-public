// Pop-out item viewer: /examine/cases/<case>/item/<id> (opened via /examine/?case=..&item=..&popout=1).
import { useEffect } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { ArrowLeft, ArrowRight, Briefcase, ChevronRight, LayoutDashboard, Save, X } from 'lucide-react';
import { api } from '../api/client';
import { qk, useCaseId } from '../lib/hooks';
import { useDesktop } from '../lib/desktop';
import { saveNativeAs } from '../lib/files';
import { analyseHref } from '../lib/searchState';
import DetailPane from '../components/DetailPane';
import { useAccelerators, type MenuItem } from '../components/Menu';
import TagPicker from '../components/TagPicker';
import { usePublishSelection, useWorkbench, WorkbenchProvider } from './workbench';
import { useHistoryNav, useRefresh } from './menus';
import { useShell } from './shell';
import { StatusBar } from './StatusBar';

function Popout() {
  const cid = useCaseId();
  const id = Number(useParams().itemId);
  const nav = useNavigate();
  const shell = useShell();
  const wb = useWorkbench();
  const h = useHistoryNav();
  const refresh = useRefresh(cid);
  const { api: desk } = useDesktop();
  const { data: cs } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid) });
  const { data: d } = useQuery({ queryKey: qk.sub(cid, 'item', id), queryFn: () => api.item(cid, id), enabled: id > 0 });
  usePublishSelection([], id || null);

  useEffect(() => {
    const t = d ? `${d.email?.subject || d.name} — Case Examiner` : 'Case Examiner';
    document.title = t;
    desk?.set_title(t).catch(() => {});
  }, [d, desk]);

  const go = (i: number) => nav(`/cases/${encodeURIComponent(cid)}/item/${i}`);
  const toMain = (href: string) => nav(href);
  const accels: MenuItem[] = [
    { shortcut: 'Ctrl+S', onClick: () => { if (d && !d.is_dir) saveNativeAs(cid, d); } },
    { shortcut: 'Ctrl+T', onClick: () => wb?.openTag([id]) },
    { shortcut: 'F5', onClick: refresh },
    { shortcut: 'Alt+Left', onClick: h.back, disabled: !h.canBack },
    { shortcut: 'Alt+Right', onClick: h.forward, disabled: !h.canForward },
    { shortcut: 'Ctrl+W', onClick: () => shell.closeWindow() },
  ];
  useAccelerators([], accels);

  return (
    <div className="app-frame popout">
      <div className="toolbar">
        <div className="tb-group">
          <button className="btn ghost sm icon" disabled={!h.canBack} onClick={h.back} title="Back (Alt+←)" aria-label="Back"><ArrowLeft size={15} /></button>
          <button className="btn ghost sm icon" disabled={!h.canForward} onClick={h.forward} title="Forward (Alt+→)" aria-label="Forward"><ArrowRight size={15} /></button>
        </div>
        <div className="tb-sep" />
        <div className="row ellipsis" style={{ gap: 6, minWidth: 0 }}>
          <Briefcase size={14} color="var(--accent)" /><span className="muted ellipsis">{cs?.name ?? '…'}</span>
          <ChevronRight size={13} className="faint" /><b className="ellipsis">{d ? d.email?.subject || d.name : '…'}</b>
        </div>
        <div style={{ flex: 1 }} />
        <div className="tb-group">
          {d && <TagPicker itemIds={[d.id]} />}
          {d && !d.is_dir && <button className="btn sm" onClick={() => saveNativeAs(cid, d)} title="Save native as… (Ctrl+S)"><Save size={13} /> Save native</button>}
          <button className="btn sm" onClick={() => toMain(`/cases/${encodeURIComponent(cid)}/overview`)} title="Show the full case in this window"><LayoutDashboard size={13} /> Full case view</button>
          <button className="btn ghost sm icon" onClick={() => shell.closeWindow()} title="Close window (Ctrl+W)" aria-label="Close window"><X size={15} /></button>
        </div>
      </div>
      <div className="pane pane-right popout-body">
        <DetailPane itemId={id || null} popout onSelect={go} onOpenContainer={go}
          onFilter={(f, q) => toMain(analyseHref(cid, { filters: f, q: q ?? '' }))} />
      </div>
      <StatusBar caseInfo={cs} />
    </div>
  );
}

export default function ItemWindow() {
  const cid = useCaseId();
  const { data: cs } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid) });
  return <WorkbenchProvider cid={cid} caseInfo={cs}><Popout /></WorkbenchProvider>;
}
