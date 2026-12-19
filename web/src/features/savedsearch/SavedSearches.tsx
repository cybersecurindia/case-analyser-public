/** Saved searches on the Analyse page: save the current query + filters + sort + fuzzy settings, re-open, rename,
 *  re-describe and delete. Stored in the case (audited); Review batches, TAR and tag statistics use the same list. */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Bookmark, BookmarkPlus, ChevronDown, FolderOpen, Pencil, Settings2, Trash2 } from 'lucide-react';
import { api } from '../../api/client';
import type { SavedSearch, SearchRequest } from '../../api/types';
import { fmtNum } from '../../lib/format';
import { qk, useCaseDetail } from '../../lib/hooks';
import { useToast } from '../../components/ui';
import { Button, Dialog, IconButton, Menu } from '../../ui';
import type { MenuEntry } from '../../ui';
import './savedsearch.css';

type Q = SearchRequest & { fuzzy?: boolean; exclude_alts?: string[] };

/** What is stored: the query, filters, sort and fuzzy settings — not paging or facet flags. */
export function storedQuery(req: Q): Q {
  const { page: _p, page_size: _s, facets: _f, ...rest } = req;
  const filters = rest.filters && Object.keys(rest.filters).length ? rest.filters : undefined;
  return { ...rest, filters };
}

const SORT_TXT: Record<string, string> = { score: 'relevance', doc_time: 'date', mtime: 'modified', name: 'name', size: 'size', category: 'type', hits: 'hits', from: 'sender', to: 'recipient' };

/** One-line plain description of a saved query, for lists and the save dialog. */
export function describeSaved(q: Q): { query: string; filters: string; sort: string; fuzzy: string } {
  const f = (q.filters || {}) as Record<string, unknown>;
  const parts = Object.entries(f).filter(([, v]) => v !== undefined && v !== null && v !== false && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => (Array.isArray(v) ? `${k}: ${v.length > 3 ? `${v.slice(0, 3).join(', ')} +${v.length - 3}` : v.join(', ')}` : v === true ? k : `${k}: ${String(v)}`));
  return {
    query: q.q || '(none — filters only)',
    filters: parts.length ? parts.join(' · ') : 'none',
    sort: q.sort ? `${SORT_TXT[q.sort.field] ?? q.sort.field} ${q.sort.dir === 'asc' ? '↑' : '↓'}` : 'default',
    fuzzy: q.fuzzy ? `on${q.exclude_alts?.length ? ` (${fmtNum(q.exclude_alts.length)} alternative${q.exclude_alts.length === 1 ? '' : 's'} excluded)` : ''}` : 'off',
  };
}

function Summary({ q }: { q: Q }) {
  const d = describeSaved(q);
  return (
    <div className="ss-summary" data-testid="saved-search-summary">
      <span><b>Query</b><span className="ui-mono">{d.query}</span></span>
      <span><b>Filters</b>{d.filters}</span>
      <span><b>Sort</b>{d.sort}<b style={{ marginLeft: 12 }}>Fuzzy</b>{d.fuzzy}</span>
    </div>
  );
}

function useSaved(cid: string) {
  return useQuery({ queryKey: qk.sub(cid, 'saved-searches'), queryFn: () => api.savedSearches(cid) });
}

function SaveDialog({ open, onClose, cid, query }: { open: boolean; onClose: () => void; cid: string; query: Q }) {
  const toast = useToast();
  const qc = useQueryClient();
  const saved = useSaved(cid);
  const [name, setName] = useState('');
  const [desc, setDesc] = useState('');
  const dup = (saved.data || []).find((s) => s.name.trim().toLowerCase() === name.trim().toLowerCase());
  const save = useMutation({
    mutationFn: () => api.saveSearch(cid, { name: name.trim(), description: desc.trim() || undefined, query: storedQuery(query) }),
    onSuccess: (s) => { qc.invalidateQueries({ queryKey: qk.sub(cid, 'saved-searches') }); toast('success', `Saved search “${s.name}”`); setName(''); setDesc(''); onClose(); },
    onError: (e) => toast('error', 'Search not saved', (e as Error).message),
  });
  return (
    <Dialog open={open} onClose={onClose} size="md" title="Save search"
      description="Stores the current query, filters, sort order and fuzzy settings in the case (recorded in the audit log). Re-open it from Saved searches, or use it as the source of review batches, TAR and tag statistics."
      footer={<>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!name.trim() || save.isPending} onClick={() => save.mutate()} data-testid="saved-search-save">Save</Button>
      </>}>
      <form className="ss-form" onSubmit={(e) => { e.preventDefault(); if (name.trim()) save.mutate(); }}>
        <label className="ss-field">Name
          <input className="ss-input" value={name} maxLength={200} autoFocus onChange={(e) => setName(e.target.value)} data-testid="saved-search-name" placeholder="e.g. Hawala transfers 2024" />
        </label>
        {dup && <p className="ss-faint">A saved search with this name already exists — this one will be saved alongside it.</p>}
        <label className="ss-field">Description (optional)
          <textarea className="ss-textarea" value={desc} maxLength={2000} onChange={(e) => setDesc(e.target.value)} data-testid="saved-search-desc" placeholder="Why this search matters, who asked for it…" />
        </label>
        <Summary q={storedQuery(query)} />
      </form>
    </Dialog>
  );
}

function ManageRow({ cid, s, ro, onOpen }: { cid: string; s: SavedSearch; ro: boolean; onOpen: (q: Q) => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [edit, setEdit] = useState(false);
  const [name, setName] = useState(s.name);
  const [desc, setDesc] = useState(s.description || '');
  const [confirm, setConfirm] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'saved-searches') });
  const upd = useMutation({
    mutationFn: () => api.updateSavedSearch(cid, s.id, { name: name.trim(), description: desc.trim() }),
    onSuccess: () => { refresh(); setEdit(false); },
    onError: (e) => toast('error', 'Saved search not changed', (e as Error).message),
  });
  const del = useMutation({
    mutationFn: () => api.deleteSavedSearch(cid, s.id),
    onSuccess: () => { refresh(); toast('success', `Deleted saved search “${s.name}”`); },
    onError: (e) => toast('error', 'Saved search not deleted', (e as Error).message),
  });
  const d = describeSaved(s.query as Q);
  if (edit) {
    return (
      <li className="ss-row ss-row--edit" data-testid="saved-search-row">
        <label className="ss-field">Name<input className="ss-input" value={name} maxLength={200} autoFocus onChange={(e) => setName(e.target.value)} data-testid="saved-search-rename" /></label>
        <label className="ss-field">Description<textarea className="ss-textarea" value={desc} maxLength={2000} onChange={(e) => setDesc(e.target.value)} /></label>
        <div className="ss-row__acts" style={{ justifyContent: 'flex-end' }}>
          <Button size="sm" variant="ghost" onClick={() => { setEdit(false); setName(s.name); setDesc(s.description || ''); }}>Cancel</Button>
          <Button size="sm" variant="primary" disabled={!name.trim() || upd.isPending} onClick={() => upd.mutate()} data-testid="saved-search-rename-save">Save</Button>
        </div>
      </li>
    );
  }
  return (
    <li className="ss-row" data-testid="saved-search-row">
      <div className="ss-row__main">
        <span className="ss-row__name">{s.name}</span>
        {s.description && <span className="ss-faint">{s.description}</span>}
        <span className="ss-row__q" title={`Query: ${d.query}\nFilters: ${d.filters}\nSort: ${d.sort}\nFuzzy: ${d.fuzzy}`}>{d.query} · filters: {d.filters} · sort: {d.sort} · fuzzy: {d.fuzzy}</span>
      </div>
      <div className="ss-row__acts">
        {confirm ? (
          <>
            <Button size="sm" variant="ghost" onClick={() => setConfirm(false)}>Keep</Button>
            <Button size="sm" variant="danger" onClick={() => del.mutate()} disabled={del.isPending} data-testid="saved-search-delete-confirm">Delete</Button>
          </>
        ) : (
          <>
            <Button size="sm" variant="secondary" leadingIcon={<FolderOpen size={14} />} onClick={() => onOpen(s.query as Q)}>Open</Button>
            {!ro && <IconButton size="sm" variant="ghost" icon={<Pencil size={15} />} label={`Rename ${s.name}`} onClick={() => setEdit(true)} />}
            {!ro && <IconButton size="sm" variant="ghost" icon={<Trash2 size={15} />} label={`Delete ${s.name}`} onClick={() => setConfirm(true)} />}
          </>
        )}
      </div>
    </li>
  );
}

function ManageDialog({ open, onClose, cid, ro, onOpen }: { open: boolean; onClose: () => void; cid: string; ro: boolean; onOpen: (q: Q) => void }) {
  const saved = useSaved(cid);
  const list = saved.data || [];
  return (
    <Dialog open={open} onClose={onClose} size="lg" title="Saved searches"
      description={ro ? 'This is a read-only case: saved searches can be opened but not changed.' : 'Open, rename, re-describe or delete. Every change is recorded in the audit log. Review batches, TAR and tag statistics can also use these searches.'}>
      {list.length === 0 ? <p className="ss-faint">No saved searches yet. Run a search, then choose Saved searches → Save current search….</p> : (
        <ul className="ss-list" aria-label="Saved searches">
          {list.map((s) => <ManageRow key={s.id} cid={cid} s={s} ro={ro} onOpen={(q) => { onOpen(q); onClose(); }} />)}
        </ul>
      )}
    </Dialog>
  );
}

/** "Saved searches" menu for the Analyse results header. `current` is the request the results were run with. */
export function SavedSearchMenu({ cid, current, onOpen }: { cid: string; current: Q; onOpen: (q: Q) => void }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const [dlg, setDlg] = useState<'save' | 'manage' | null>(null);
  const saved = useSaved(cid);
  const ro = !!useCaseDetail(cid).data?.read_only;
  const list = saved.data || [];
  const items: MenuEntry[] = [
    { id: 'save', label: 'Save current search…', icon: <BookmarkPlus size={14} />, description: ro ? 'Read-only case' : 'Query, filters, sort and fuzzy settings', disabled: ro, onSelect: () => setDlg('save') },
    { id: 'manage', label: 'Manage saved searches…', icon: <Settings2 size={14} />, description: 'Open, rename, delete', onSelect: () => setDlg('manage') },
    ...(list.length ? [{ type: 'separator' } as const, { type: 'label', label: 'Open' } as const] : []),
    ...list.slice(0, 15).map((s) => ({ id: `s${s.id}`, label: s.name, icon: <Bookmark size={14} />, description: s.description || describeSaved(s.query as Q).query, onSelect: () => onOpen(s.query as Q) })),
    ...(list.length > 15 ? [{ id: 'more', label: `All ${fmtNum(list.length)} saved searches…`, onSelect: () => setDlg('manage') }] : []),
  ];
  return (
    <>
      <Button ref={setAnchor} size="sm" variant="ghost" leadingIcon={<Bookmark size={14} />} trailingIcon={<ChevronDown size={13} />}
        aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)} title="Saved searches: save the current search, or re-open one" data-testid="saved-search-menu">Saved</Button>
      <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} placement="bottom-end" aria-label="Saved searches" items={items} />
      <SaveDialog open={dlg === 'save'} onClose={() => setDlg(null)} cid={cid} query={current} />
      <ManageDialog open={dlg === 'manage'} onClose={() => setDlg(null)} cid={cid} ro={ro} onOpen={onOpen} />
    </>
  );
}
