import { useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Plus, Tag as TagIcon } from 'lucide-react';
import { api } from '../api/client';
import { qk, useCaseId } from '../lib/hooks';
import { TAG_COLORS } from '../lib/palette';
import { Popover, useToast } from './ui';

/** Tag picker button: applies a tag to the given items (creating tags inline). */
export default function TagPicker({ itemIds, label = 'Tag', small = true }: { itemIds: number[]; label?: string; small?: boolean }) {
  const cid = useCaseId();
  const ref = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [family, setFamily] = useState(false);
  const qc = useQueryClient();
  const toast = useToast();
  const { data: tags } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid), enabled: open });
  const refresh = () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && ['tags', 'search', 'item', 'overview', 'children'].includes(String(q.queryKey[2])) });

  const tag = useMutation({
    mutationFn: async (t: { id?: number; name: string }) => {
      let id = t.id;
      if (!id) id = (await api.createTag(cid, { name: t.name, color: TAG_COLORS[(tags?.length || 0) % TAG_COLORS.length] })).id;
      const r = await api.tagItems(cid, { tag_id: id, item_ids: itemIds, include_family: family });
      return { ...r, name: t.name };
    },
    onSuccess: (r) => { toast('success', `Tagged ${r.tagged} item${r.tagged === 1 ? '' : 's'} “${r.name}”`); refresh(); setOpen(false); setName(''); },
  });
  const filtered = (tags || []).filter((t) => t.name.toLowerCase().includes(name.toLowerCase()));
  const exact = (tags || []).some((t) => t.name.toLowerCase() === name.trim().toLowerCase());
  return (
    <>
      <button ref={ref} className={`btn ${small ? 'sm' : ''}`} disabled={!itemIds.length} onClick={() => setOpen((o) => !o)} title="Tag items (T)">
        <TagIcon size={13} /> {label}{itemIds.length > 1 ? ` ${itemIds.length}` : ''}
      </button>
      <Popover anchor={ref} open={open} onClose={() => setOpen(false)}>
        <div className="menu" style={{ width: 260 }}>
          <input className="input" style={{ width: '100%', marginBottom: 4 }} autoFocus placeholder="Find or create tag…" value={name} onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && name.trim()) { const t = filtered[0]; tag.mutate(t && exact ? { id: t.id, name: t.name } : { name: name.trim() }); } }} />
          <div style={{ maxHeight: 240, overflow: 'auto' }}>
            {filtered.map((t) => (
              <div key={t.id} className="menu-item" onClick={() => tag.mutate({ id: t.id, name: t.name })}>
                <span className="dot" style={{ background: t.color || 'var(--text-3)' }} />
                <span className="grow">{t.name}</span><span className="faint tiny">{t.count}</span>
              </div>
            ))}
            {name.trim() && !exact && (
              <div className="menu-item" onClick={() => tag.mutate({ name: name.trim() })}><Plus size={13} /> Create “{name.trim()}”</div>
            )}
            {!filtered.length && !name && <div className="faint small" style={{ padding: 8 }}>No tags yet — type a name to create one.</div>}
          </div>
          <label className="check small muted" style={{ padding: '8px 8px 4px', borderTop: '1px solid var(--border)', marginTop: 4 }}>
            <input type="checkbox" checked={family} onChange={(e) => setFamily(e.target.checked)} /> Include family (email + attachments)
          </label>
          {tag.isPending && <div className="faint small" style={{ padding: 6 }}><Check size={12} /> Applying…</div>}
        </div>
      </Popover>
    </>
  );
}
