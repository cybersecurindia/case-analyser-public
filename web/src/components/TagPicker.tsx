import { useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Plus, Tag as TagIcon } from 'lucide-react';
import { api } from '../api/client';
import { qk, useCaseId } from '../lib/hooks';
import { TAG_COLORS } from '../lib/palette';
import { Button, Checkbox, Dialog, Popover, SearchField } from '../ui';
import { useToast } from './ui';
import './TagPicker.css';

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
    onSuccess: (r) => {
      // exclusive tag groups may remove other tags of the group; every tag change is an undoable batch
      const ex = Object.entries(r.exclusive_removed || {}).map(([k, n]) => `${n} × “${k}”`).join(', ');
      toast('success', `Tagged ${r.tagged} item${r.tagged === 1 ? '' : 's'} “${r.name}”`, ex ? `Exclusive group: removed ${ex}.` : undefined,
        r.batch_id ? [{ label: 'Undo', onClick: () => { api.undoTagBatch(cid, r.batch_id!).then(refresh).catch((e) => toast('error', 'Undo refused', (e as Error).message)); } }] : undefined);
      refresh();
    },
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
  const submit = () => {
    if (!name.trim()) return;
    const t = filtered[0];
    apply(t && (exact || filtered.length === 1) ? { id: t.id, name: t.name } : { name: name.trim() });
  };
  return (
    <div className="ax-tagchooser">
      <SearchField variant="soft" size="sm" autoFocus={autoFocus} placeholder="Find or create tag…" label="Find or create tag" value={name} onChange={setName} onSubmit={submit} clearable={false} />
      <div className="ax-tagchooser__list" role="listbox" aria-label="Tags">
        {filtered.map((t) => (
          <button key={t.id} type="button" role="option" aria-selected={false} className="ax-tagchooser__opt" onClick={() => apply({ id: t.id, name: t.name })}>
            <i className="ax-tagchooser__dot" style={{ background: t.color || 'var(--ink-3)' }} />
            <span className="ax-tagchooser__name">{t.name}</span><span className="ax-tagchooser__n ui-tnum">{t.count}</span>
          </button>
        ))}
        {name.trim() && !exact && (
          <button type="button" className="ax-tagchooser__opt is-create" onClick={() => apply({ name: name.trim() })}><Plus size={14} aria-hidden /> Create “{name.trim()}”</button>
        )}
        {!filtered.length && !name && <div className="ax-tagchooser__empty">No tags yet — type a name to create one.</div>}
      </div>
      <div className="ax-tagchooser__foot">
        <Checkbox checked={family} onChange={setFamily} label="Include family (email + attachments)" />
        {tag.isPending && <span className="ax-tagchooser__busy"><Check size={13} aria-hidden /> Applying…</span>}
      </div>
    </div>
  );
}

/** Tag picker button: applies a tag to the given items (creating tags inline). */
export default function TagPicker({ itemIds, label = 'Tag', small = true }: { itemIds: number[]; label?: string; small?: boolean }) {
  const ref = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button ref={ref} size={small ? 'sm' : 'md'} variant="secondary" leadingIcon={<TagIcon size={14} />} disabled={!itemIds.length}
        onClick={() => setOpen((o) => !o)} title="Tag items (Ctrl+T)" aria-haspopup="dialog" aria-expanded={open}>
        {label}{itemIds.length > 1 ? ` ${itemIds.length}` : ''}
      </Button>
      <Popover anchor={ref.current} open={open} onClose={() => setOpen(false)} placement="bottom-start" className="ax-tagpop" role="dialog" aria-label="Tag items">
        <TagChooser itemIds={itemIds} onDone={() => setOpen(false)} />
      </Popover>
    </>
  );
}

export function TagDialog({ itemIds, onClose }: { itemIds: number[]; onClose: () => void }) {
  return (
    <Dialog open onClose={onClose} size="sm" title={`Tag ${itemIds.length} item${itemIds.length === 1 ? '' : 's'}`}
      description="Pick a tag or type a new name and press Enter. Tagging is recorded in the audit log.">
      <TagChooser itemIds={itemIds} onDone={onClose} />
    </Dialog>
  );
}
