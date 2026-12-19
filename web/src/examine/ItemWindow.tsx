// Pop-out item viewer: /examine/cases/<case>/item/<id> (opened via /examine/?case=..&item=..&popout=1).
import { useEffect } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Briefcase, ChevronRight, LayoutDashboard, Save } from 'lucide-react';
import { api } from '../api/client';
import { qk, useCaseId } from '../lib/hooks';
import { useDesktop } from '../lib/desktop';
import { saveNativeAs } from '../lib/files';
import { analyseHref } from '../lib/searchState';
import DetailPane from '../components/DetailPane';
import { useAccelerators, type MenuItem } from '../components/Menu';
import TagPicker from '../components/TagPicker';
import { StarButton } from '../features/keyevidence';
import { usePublishSelection, useWorkbench, WorkbenchProvider } from './workbench';
import { useHistoryNav, useRefresh } from './menus';
import { useShell } from './shell';
import { StatusBar } from './StatusBar';
import { IconButton } from '../ui';
import { PlainTopBar } from './chrome';
import { BookmarkDialogHost, openBookmarkDialog } from '../features';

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
    const t = d ? `${d.email?.subject || d.name} — Arcanix MIRA Examine` : 'Arcanix MIRA Examine';
    document.title = t;
    desk?.set_title(t).catch(() => {});
  }, [d, desk]);

  const go = (i: number) => nav(`/cases/${encodeURIComponent(cid)}/item/${i}`);
  const toMain = (href: string) => nav(href);
  const accels: MenuItem[] = [
    { shortcut: 'Ctrl+S', onClick: () => { if (d && !d.is_dir) saveNativeAs(cid, d); } },
    { shortcut: 'Ctrl+T', onClick: () => wb?.openTag([id]) },
    { shortcut: 'Ctrl+B', onClick: () => { if (id) openBookmarkDialog(cid, { kind: 'item', item_id: id }); } },
    { shortcut: 'F5', onClick: refresh },
    { shortcut: 'Alt+Left', onClick: h.back, disabled: !h.canBack },
    { shortcut: 'Alt+Right', onClick: h.forward, disabled: !h.canForward },
    { shortcut: 'Ctrl+W', onClick: () => shell.closeWindow() },
  ];
  useAccelerators([], accels);

  return (
    <div className="app-frame popout ui-app">
      <PlainTopBar right={
        <div className="popout-actions">
          {d && <TagPicker itemIds={[d.id]} />}
          {d && <StarButton cid={cid} kind="item" id={d.id} size="md" name={d.name} />}
          {d && !d.is_dir && <button className="btn sm" onClick={() => saveNativeAs(cid, d)} title="Save native as… (Ctrl+S)"><Save size={13} /> Save native</button>}
          <button className="btn sm" onClick={() => toMain(`/cases/${encodeURIComponent(cid)}/overview`)} title="Show the full case in this window"><LayoutDashboard size={13} /> Full case view</button>
          <IconButton glyph="close" variant="soft" size="sm" label="Close window (Ctrl+W)" onClick={() => shell.closeWindow()} />
        </div>
      }>
        <div className="ex-topbar__nav">
          <IconButton glyph="prev" variant="ghost" size="sm" label="Back (Alt+←)" disabled={!h.canBack} onClick={h.back} />
          <IconButton glyph="next" variant="ghost" size="sm" label="Forward (Alt+→)" disabled={!h.canForward} onClick={h.forward} />
        </div>
        <div className="popout-crumb">
          <Briefcase size={14} /><span className="popout-crumb__case">{cs?.name ?? '…'}</span>
          <ChevronRight size={13} /><span className="popout-crumb__item">{d ? d.email?.subject || d.name : '…'}</span>
        </div>
      </PlainTopBar>
      <div className="popout-body">
        <div className="pane pane-right popout-card">
          <DetailPane itemId={id || null} popout onSelect={go} onOpenContainer={go}
            onFilter={(f, q) => toMain(analyseHref(cid, { filters: f, q: q ?? '' }))} />
        </div>
      </div>
      <StatusBar caseInfo={cs} />
      <BookmarkDialogHost />
    </div>
  );
}

export default function ItemWindow() {
  const cid = useCaseId();
  const { data: cs } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid) });
  return <WorkbenchProvider cid={cid} caseInfo={cs}><Popout /></WorkbenchProvider>;
}
