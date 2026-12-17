import { useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Plus, Tag as TagIcon } from 'lucide-react';
import { api } from '../api/client';
import { qk, useCaseId } from '../lib/hooks';
import { TAG_COLORS } from '../lib/palette';
import { Modal, Popover, useToast } from './ui';

/** Invalidate everything that shows tags after tagging. */
export function useRefreshTags(cid: string) {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && ['tags', 'search', 'item', 'overview', 'children'].includes(String(q.queryKey[2])) });
}

/** Apply (or create + apply) a tag to items. */
export function useTagItems(cid: string) {
  const toast = useToast();
  const refresh = useRefreshTags(cid);
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (t: { id?: number; name: string; itemIds: number[]; family?: boolean }) => {
      let id = t.id;
      if (!id) {
        const tags = qc.getQueryData<{ id: number }[]>(qk.sub(cid, 'tags')) || [];
        id = (await api.createTag(cid, { name: t.name, color: TAG_COLORS[tags.length % TAG_COLORS.length] })).id;
      }
      const r = await api.tagItems(cid, { tag_id: id, item_ids: t.itemIds, include_family: !!t.family });
      return { ...r, name: t.name };
    },
    onSuccess: (r) => { toast('success', `Tagged ${r.tagged} item${r.tagged === 1 ? '' : 's'} “${r.name}”`); refresh(); },
  });
}

/** Tag list with inline create; used in the popover, the Tag dialog (Ctrl+T) and context menus. */
export function TagChooser({ itemIds, onDone, autoFocus = true }: { itemIds: number[]; onDone?: () => void; autoFocus?: boolean }) {
  const cid = useCaseId();
  const [name, setName] = useState('');
  const [family, setFamily] = useState(false);
  const { data: tags } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const tag = useTagItems(cid);
  const apply = (t: { id?: number; name: string }) => tag.mutate({ ...t, itemIds, family }, { onSuccess: () => { setName(''); onDone?.(); } });
  const filtered = (tags || []).filter((t) => t.name.toLowerCase().includes(name.toLowerCase()));
  const exact = (tags || []).some((t) => t.name.toLowerCase() === name.trim().toLowerCase());
  return (
    <div className="menu" style={{ width: '100%' }}>
      <input className="input" style={{ width: '100%', marginBottom: 4 }} autoFocus={autoFocus} placeholder="Find or create tag…" value={name} onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter' && name.trim()) { const t = filtered[0]; apply(t && exact ? { id: t.id, name: t.name } : filtered.length === 1 ? { id: t.id, name: t.name } : { name: name.trim() }); } }} />
      <div style={{ maxHeight: 260, overflow: 'auto' }}>
        {filtered.map((t) => (
          <div key={t.id} className="menu-item" onClick={() => apply({ id: t.id, name: t.name })}>
            <span className="dot" style={{ background: t.color || 'var(--text-3)' }} />
            <span className="grow">{t.name}</span><span className="faint tiny">{t.count}</span>
          </div>
        ))}
        {name.trim() && !exact && (
          <div className="menu-item" onClick={() => apply({ name: name.trim() })}><Plus size={13} /> Create “{name.trim()}”</div>
        )}
        {!filtered.length && !name && <div className="faint small" style={{ padding: 8 }}>No tags yet — type a name to create one.</div>}
      </div>
      <label className="check small muted" style={{ padding: '8px 8px 4px', borderTop: '1px solid var(--border)', marginTop: 4 }}>
        <input type="checkbox" checked={family} onChange={(e) => setFamily(e.target.checked)} /> Include family (email + attachments)
      </label>
      {tag.isPending && <div className="faint small" style={{ padding: 6 }}><Check size={12} /> Applying…</div>}
    </div>
  );
}

/** Tag picker button: applies a tag to the given items (creating tags inline). */
export default function TagPicker({ itemIds, label = 'Tag', small = true }: { itemIds: number[]; label?: string; small?: boolean }) {
  const ref = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  return (
    <>
      <button ref={ref} className={`btn ${small ? 'sm' : ''}`} disabled={!itemIds.length} onClick={() => setOpen((o) => !o)} title="Tag items (Ctrl+T)">
        <TagIcon size={13} /> {label}{itemIds.length > 1 ? ` ${itemIds.length}` : ''}
      </button>
      <Popover anchor={ref} open={open} onClose={() => setOpen(false)}>
        <div style={{ width: 270 }}><TagChooser itemIds={itemIds} onDone={() => setOpen(false)} /></div>
      </Popover>
    </>
  );
}

export function TagDialog({ itemIds, onClose }: { itemIds: number[]; onClose: () => void }) {
  return (
    <Modal title={<span className="row"><TagIcon size={15} /> Tag {itemIds.length} item{itemIds.length === 1 ? '' : 's'}</span>} onClose={onClose} width={400}>
      <TagChooser itemIds={itemIds} onDone={onClose} />
    </Modal>
  );
}

