// Right-click menus for items, entities and communication parties.
import { useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AppWindow, Bookmark, Copy, Star, CornerUpLeft, Eye, Filter, FolderOpen, FolderTree, Plus, Save, Search, Tag as TagIcon, Users,
} from 'lucide-react';
import { api } from '../api/client';
import type { SearchFilters } from '../api/types';
import { copyText } from '../lib/clipboard';
import { bridge, examineUrl } from '../lib/desktop';
import { saveNativeAs } from '../lib/files';
import { displayPath } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { SEP, useContextMenu, type MenuItem } from '../components/Menu';
import { useTagItems } from '../components/TagPicker';
import { toast } from '../components/ui';
import { useWorkbench } from './workbench';
import { openBookmarkDialog } from '../features';
import { keStatusKey, useKeyEvidenceChange } from '../features/keyevidence';
import { usePluginActionMenu } from '../features/plugins/actions';

export interface ItemLike {
  id: number;
  name: string;
  vpath?: string | null;
  category?: string;
  custodian?: string | null;
  ext?: string;
  parent_id?: number | null;
  family_id?: number | null;
  is_dir?: boolean;
  is_container?: boolean;
  email?: { from?: string | null; subject?: string | null } | null;
}

/** Open an item in its own window (desktop: new native window via the bridge; browser: new tab). */
export function openItemWindow(cid: string, id: number, name?: string) {
  const url = examineUrl({ case: cid, item: id, popout: 1 });
  const b = bridge();
  if (b?.open_window) { b.open_window(url, name ? `${name} — Case Examiner` : 'Case Examiner').catch((e) => toast('error', 'Could not open window', (e as Error).message)); return; }
  const w = window.open(url, '_blank', 'popup=yes,width=1100,height=820');
  if (!w) toast('info', 'Pop-up blocked', 'Allow pop-ups for this page to open items in a new window.');
}

export const copyItem = (label: string, get: () => string | null | undefined | Promise<string | null | undefined>): MenuItem => ({
  label,
  onClick: async () => {
    try {
      const v = await get();
      if (!v) { toast('info', `No ${label.toLowerCase()} available`); return; }
      if (await copyText(v)) toast('info', `${label} copied`, v.length > 90 ? `${v.slice(0, 90)}…` : v);
      else toast('error', 'Clipboard unavailable');
    } catch (e) { toast('error', 'Copy failed', (e as Error).message); }
  },
});

export interface ItemMenuOptions {
  onOpen?: (id: number) => void;                    // default: show in Analyse
  onBrowse?: (containerId: number, selectId?: number) => void;
  onFilter?: (f: SearchFilters) => void;            // default: Analyse with that filter
  /** Extra entries at the end (a function gets the right-clicked item). */
  extra?: MenuItem[] | ((it: ItemLike) => MenuItem[]);
}

export function useItemMenu(opts: ItemMenuOptions = {}) {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const wb = useWorkbench();
  const open = useContextMenu();
  const tagItems = useTagItems(cid);
  const keChange = useKeyEvidenceChange(cid);
  const pluginActions = usePluginActionMenu(cid);   // enabled action plugins (features/plugins)
  const { data: tags } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid), staleTime: 30_000 });
  const { onOpen, onBrowse, onFilter, extra } = opts;

  return useCallback((e: React.MouseEvent | MouseEvent, it: ItemLike) => {
    const sel = wb?.selection.ids || [];
    const ids = sel.length > 1 && sel.includes(it.id) ? sel : [it.id];
    const many = ids.length > 1;
    const detail = () => qc.fetchQuery({ queryKey: qk.sub(cid, 'item', it.id), queryFn: () => api.item(cid, it.id), staleTime: 60_000 });
    const filter = onFilter ?? ((f: SearchFilters) => nav(analyseHref(cid, { filters: f })));
    const browse = onBrowse ?? ((c: number, s?: number) => nav(analyseHref(cid, { filters: { parent_id: c }, item: s ?? null })));
    const openIt = onOpen ?? ((id: number) => nav(analyseHref(cid, { filters: { ids: [id] }, item: id })));
    const container = it.is_container || it.is_dir;

    const filters: MenuItem[] = [];
    if (it.category) filters.push({ label: <>Category: <b>{it.category}</b></>, onClick: () => filter({ category: [it.category!] }) });
    if (it.custodian) filters.push({ label: <>Custodian: <b>{it.custodian}</b></>, onClick: () => filter({ custodian: [it.custodian!] }) });
    if (it.ext) filters.push({ label: <>Extension: <b>.{it.ext}</b></>, onClick: () => filter({ ext: [it.ext!] }) });
    if (it.email?.from) filters.push({ label: <>Sender: <b>{it.email.from}</b></>, onClick: () => filter({ from: [it.email!.from!] }) });
    if (it.parent_id != null) filters.push({ label: 'Same folder / container', onClick: () => filter({ parent_id: it.parent_id! }) });

    const items: MenuItem[] = [
      { label: 'Open', icon: <Eye size={14} />, onClick: () => openIt(it.id) },
      { label: 'Open in new window', icon: <AppWindow size={14} />, shortcut: 'Ctrl+Shift+N', onClick: () => openItemWindow(cid, it.id, it.name) },
      ...(container ? [{ label: 'Browse contents', icon: <FolderOpen size={14} />, onClick: () => browse(it.id) }] : []),
      ...(it.parent_id != null ? [{ label: 'Open parent / container', icon: <CornerUpLeft size={14} />, onClick: () => browse(it.parent_id!, it.id) }] : []),
      { label: 'Show in File Tree', icon: <FolderTree size={14} />, onClick: () => nav(`/cases/${encodeURIComponent(cid)}/tree?node=${it.parent_id ?? it.id}&item=${it.id}`) },
      ...(it.family_id != null ? [{ label: 'Show family', icon: <Users size={14} />, onClick: () => filter({ family_id: it.family_id! }) }] : []),
      ...(!it.is_dir ? [{ label: 'File provenance', onClick: () => nav(`/cases/${encodeURIComponent(cid)}/provenance?item=${it.id}`) }] : []),
      SEP,
      { label: 'Add to findings…', icon: <Bookmark size={14} />, shortcut: 'Ctrl+B', onClick: () => openBookmarkDialog(cid, { kind: 'item', item_id: it.id }) },
      (() => {   // key evidence star (features/keyevidence); state from the status cache when known
        const starred = !many && qc.getQueryData<boolean>(keStatusKey(cid, 'item', it.id)) === true;
        const targets = ids.map((id) => ({ kind: 'item' as const, id }));
        return {
          label: starred ? 'Remove from key evidence' : many ? `Mark ${ids.length} checked items as key evidence` : 'Mark as key evidence',
          icon: <Star size={14} />, shortcut: many ? undefined : 'S',
          onClick: () => keChange.mutate({ targets, on: !starred }),
        };
      })(),
      {
        label: many ? `Tag ${ids.length} checked items` : 'Tag', icon: <TagIcon size={14} />,
        submenu: [
          ...(tags || []).map<MenuItem>((t) => ({
            label: <span className="row" style={{ gap: 8 }}><span className="dot" style={{ background: t.color || 'var(--text-3)' }} />{t.name}</span>,
            onClick: () => tagItems.mutate({ id: t.id, name: t.name, itemIds: ids }),
          })),
          ...(tags?.length ? [SEP] : []),
          { label: 'New tag…', icon: <Plus size={14} />, shortcut: 'Ctrl+T', onClick: () => wb?.openTag(ids) },
        ],
      },
      {
        label: 'Copy', icon: <Copy size={14} />,
        submenu: [
          copyItem('Name', () => it.email?.subject || it.name),
          copyItem('Path', async () => displayPath(it.vpath ?? (await detail()).vpath)),
          copyItem('MD5', async () => (await detail()).md5),
          copyItem('SHA-256', async () => (await detail()).sha256),
          copyItem('Item ID', () => String(it.id)),
        ],
      },
      ...(!it.is_dir ? [{ label: 'Save native as…', icon: <Save size={14} />, shortcut: 'Ctrl+S', onClick: () => { saveNativeAs(cid, it); } }] : []),
      ...(!it.is_dir && bridge()?.open_external ? [{ label: 'Open with default application', icon: <AppWindow size={14} />, onClick: () => {
        bridge()!.open_external!(api.contentUrl(cid, it.id, true), it.name)
          .then((ok) => { if (ok === false) toast('info', 'Not opened', 'This file type is not opened automatically for safety. Use Save native as… instead.'); })
          .catch((e) => toast('error', 'Could not open', (e as Error).message));
      } }] : []),
      SEP,
      { label: 'Filter to this', icon: <Filter size={14} />, submenu: filters, disabled: !filters.length },
      ...pluginActions(ids),
      ...((typeof extra === 'function' ? extra(it) : extra) || []),
    ];
    open(e, items);
  }, [cid, nav, qc, wb, open, tagItems, keChange, pluginActions, tags, onOpen, onBrowse, onFilter, extra]);
}

/** Entity right-click: show items, filter, copy value. */
export function useEntityMenu() {
  const cid = useCaseId();
  const nav = useNavigate();
  const open = useContextMenu();
  return useCallback((e: React.MouseEvent | MouseEvent, ent: { id?: number; type: string; value: string; display?: string }, onFilter?: (f: SearchFilters) => void) => {
    const show = (f: SearchFilters) => (onFilter ? onFilter(f) : nav(analyseHref(cid, { filters: f })));
    open(e, [
      ...(ent.id != null ? [
        { label: 'Show items containing this', icon: <Search size={14} />, onClick: () => nav(analyseHref(cid, { filters: { entity: [ent.id!] } })) },
        { label: 'Filter to this entity', icon: <Filter size={14} />, onClick: () => show({ entity: [ent.id!] }) },
      ] : [
        { label: 'Find in Entities', icon: <Search size={14} />, onClick: () => nav(`/cases/${encodeURIComponent(cid)}/entities?type=${encodeURIComponent(ent.type)}&q=${encodeURIComponent(ent.value)}`) },
      ]),
      ...(ent.type === 'email' ? [{ label: 'Messages from / to this address', icon: <Filter size={14} />, onClick: () => nav(analyseHref(cid, { q: `from:${ent.value} OR to:${ent.value}` })) }] : []),
      { label: 'Search for this value', icon: <Search size={14} />, onClick: () => nav(analyseHref(cid, { q: `"${ent.value.replace(/"/g, '')}"` })) },
      SEP,
      { label: 'Copy', icon: <Copy size={14} />, submenu: [copyItem('Value', () => ent.value), ...(ent.display && ent.display !== ent.value ? [copyItem('Display text', () => ent.display)] : [])] },
    ]);
  }, [cid, nav, open]);
}
