// Artifact-level tagging UI (analyser/features/artifact_tags.py): tag chips on chat bubbles / artifact rows, a tag
// chooser that tags or untags selected records (or every record matching a query), a tag filter pill and a link
// from item-level tag views to the tagged records. Tags are the case's ordinary tags (same names and colours).
import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Minus, Plus, Tag as TagIcon, Tags as TagsIcon } from 'lucide-react';
import { api } from '../../api/client';
import { qk } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { TAG_COLORS } from '../../lib/palette';
import { useToast } from '../../components/ui';
import { Button, Dialog, PillSelect, PillTabs, Popover, SearchField, cx } from '../../ui';
import { atApi, type ArtifactQuery, type RecordTag } from './api';
import '../../components/TagPicker.css';
import './artifacttags.css';

export { atApi, starRecords } from './api';
import { starRecords as _star } from './api';

/** Star records as key evidence and refresh the key-evidence star cache (features/keyevidence). */
export function useStarRecords(cid: string) {
  const qc = useQueryClient();
  return async (ids: number[]) => {
    const r = await _star(cid, ids);
    void qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && (q.queryKey[2] === 'ke-status' || q.queryKey[2] === 'key-evidence') });
    return r;
  };
}
export type { ArtifactQuery, RecordTag, ArtifactTagSummary } from './api';

/** Query keys refreshed after a change (tag lists, artifacts pages, conversation lists). */
const REFRESH = ['tags', 'artifact-tags', 'artifacts', 'x-conversations'];

export function useArtifactTagSummary(cid: string, enabled = true) {
  return useQuery({ queryKey: qk.sub(cid, 'artifact-tags', 'summary'), queryFn: () => atApi.summary(cid), enabled, staleTime: 10_000 });
}

export interface TagChange { op: 'add' | 'remove'; tag: { id?: number; name: string }; ids?: number[]; query?: ArtifactQuery; note?: string }

/** Tag / untag records (creating the tag if needed); toast with Undo; refreshes lists; onApplied for local state. */
export function useArtifactTagChange(cid: string, onApplied?: () => void) {
  const qc = useQueryClient();
  const toast = useToast();
  const refresh = () => {
    void qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && REFRESH.includes(String(q.queryKey[2])) });
    onApplied?.();
  };
  return useMutation({
    mutationFn: async (ch: TagChange) => {
      let id = ch.tag.id;
      if (!id) {
        const tags = qc.getQueryData<{ id: number }[]>(qk.sub(cid, 'tags')) || [];
        id = (await api.createTag(cid, { name: ch.tag.name, color: TAG_COLORS[tags.length % TAG_COLORS.length] })).id;
      }
      const body = { tag_id: id, artifact_ids: ch.ids?.length ? ch.ids : undefined, query: ch.query };
      const r = ch.op === 'add' ? await atApi.tag(cid, { ...body, note: ch.note || undefined }) : await atApi.untag(cid, body);
      return { ...r, ch };
    },
    onSuccess: (r) => {
      const n = r.ch.op === 'add' ? r.tagged ?? 0 : r.untagged ?? 0;
      const what = `${fmtNum(n)} record${n === 1 ? '' : 's'}`;
      const excl = r.excl_removed ? ` · ${fmtNum(r.excl_removed)} other tag${r.excl_removed === 1 ? '' : 's'} of the exclusive group removed` : '';
      toast('success', r.ch.op === 'add' ? `Tagged ${what} “${r.ch.tag.name}”` : `Removed “${r.ch.tag.name}” from ${what}`,
        `${r.matched !== n ? `${fmtNum(r.matched)} selected; ` : ''}recorded in the audit log${excl}`,
        [{ label: 'Undo', onClick: () => { void atApi.undo(cid, r.batch_id).then(refresh).catch((e) => toast('error', 'Undo failed', (e as Error).message)); } }]);
      refresh();
    },
    onError: (e) => toast('error', 'Tagging failed', (e as Error).message),
  });
}

/** Small coloured tag chips (chat bubbles, artifact rows). */
export function RecordTagChips({ tags, max = 3, className }: { tags?: RecordTag[] | null; max?: number; className?: string }) {
  if (!tags?.length) return null;
  const shown = tags.slice(0, max);
  return (
    <span className={cx('at-chips', className)} aria-label={`Tags: ${tags.map((t) => t.name).join(', ')}`}>
      {shown.map((t) => (
        <span key={t.id} className="at-chip" style={{ ['--_c' as string]: t.color || 'var(--ink-3)' }} title={t.note ? `${t.name} — ${t.note}` : t.name}>
          <i aria-hidden="true" />{t.name}
        </span>
      ))}
      {tags.length > max && <span className="at-chip at-chip--more" title={tags.slice(max).map((t) => t.name).join(', ')}>+{tags.length - max}</span>}
    </span>
  );
}

export interface ChooserProps {
  cid: string;
  /** Explicit selection … */
  ids?: number[];
  /** … or every record matching this query (bulk). */
  query?: ArtifactQuery;
  /** Number of records the query matches (shown; fetched when omitted). */
  count?: number;
  /** Tags currently on the selected records (for the ✓ / – state and toggling). */
  current?: (RecordTag[] | undefined)[];
  onDone?: () => void;
  onApplied?: () => void;
  autoFocus?: boolean;
}

/** Tag list with inline create. With ids: click = add, or remove when every selected record has it. With a query:
 *  Add / Remove mode for all matching records. */
export function ArtifactTagChooser({ cid, ids, query, count, current, onDone, onApplied, autoFocus = true }: ChooserProps) {
  const [name, setName] = useState('');
  const [mode, setMode] = useState<'add' | 'remove'>('add');
  const { data: tags } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const summary = useArtifactTagSummary(cid);
  const matched = useQuery({
    queryKey: qk.sub(cid, 'artifact-tags', 'count', query),
    queryFn: () => atApi.count(cid, query!),
    enabled: !!query && count === undefined,
  });
  const change = useArtifactTagChange(cid, onApplied);
  const n = query ? count ?? matched.data?.matched : ids?.length ?? 0;
  const have = useMemo(() => {
    const m = new Map<number, number>();
    (current || []).forEach((ts) => ts?.forEach((t) => m.set(t.id, (m.get(t.id) ?? 0) + 1)));
    return m;
  }, [current]);
  const total = ids?.length ?? 0;
  const recCount = (id: number) => summary.data?.tags.find((t) => t.id === id)?.artifacts ?? 0;
  const apply = (t: { id?: number; name: string }) => {
    const all = !query && t.id !== undefined && total > 0 && have.get(t.id) === total;
    const op: 'add' | 'remove' = query ? mode : all ? 'remove' : 'add';
    change.mutate({ op, tag: t, ids, query }, { onSuccess: () => { setName(''); onDone?.(); } });
  };
  const filtered = (tags || []).filter((t) => t.name.toLowerCase().includes(name.toLowerCase()));
  const exact = (tags || []).some((t) => t.name.toLowerCase() === name.trim().toLowerCase());
  const submit = () => {
    if (!name.trim()) return;
    const t = filtered[0];
    apply(t && (exact || filtered.length === 1) ? { id: t.id, name: t.name } : { name: name.trim() });
  };
  return (
    <div className="ax-tagchooser at-chooser">
      <div className="at-chooser__scope ui-small">
        {query ? <>All <b className="ui-tnum">{n === undefined ? '…' : fmtNum(n)}</b> matching record{n === 1 ? '' : 's'}</>
          : <><b className="ui-tnum">{fmtNum(total)}</b> selected record{total === 1 ? '' : 's'}</>}
      </div>
      {query && (
        <PillTabs size="sm" aria-label="Add or remove" value={mode} onChange={(v) => setMode(v as 'add' | 'remove')}
          items={[{ id: 'add', label: 'Add tag' }, { id: 'remove', label: 'Remove tag' }]} />
      )}
      <SearchField variant="soft" size="sm" autoFocus={autoFocus} placeholder={mode === 'remove' ? 'Find tag…' : 'Find or create tag…'} label="Find or create tag"
        value={name} onChange={setName} onSubmit={submit} clearable={false} />
      <div className="ax-tagchooser__list" role="listbox" aria-label="Tags">
        {filtered.map((t) => {
          const h = have.get(t.id) ?? 0;
          const state = !query && total ? (h === total ? 'all' : h ? 'some' : 'none') : 'none';
          return (
            <button key={t.id} type="button" role="option" aria-selected={state === 'all'} className={cx('ax-tagchooser__opt', 'at-opt', `is-${state}`)}
              title={state === 'all' ? `Remove “${t.name}” from the selection` : `Tag the selection “${t.name}”`} onClick={() => apply({ id: t.id, name: t.name })}>
              <span className="at-opt__box" aria-hidden="true">{state === 'all' ? <Check size={11} /> : state === 'some' ? <Minus size={11} /> : null}</span>
              <i className="ax-tagchooser__dot" style={{ background: t.color || 'var(--ink-3)' }} />
              <span className="ax-tagchooser__name">{t.name}</span>
              <span className="ax-tagchooser__n ui-tnum" title={`${t.count} items · ${recCount(t.id)} records`}>{fmtNum(recCount(t.id))}</span>
            </button>
          );
        })}
        {name.trim() && !exact && mode === 'add' && (
          <button type="button" className="ax-tagchooser__opt is-create" onClick={() => apply({ name: name.trim() })}><Plus size={14} aria-hidden /> Create “{name.trim()}”</button>
        )}
        {!filtered.length && !name && <div className="ax-tagchooser__empty">No tags yet — type a name to create one.</div>}
      </div>
      <div className="ax-tagchooser__foot ui-small">
        <span className="ui-muted">Tags the records themselves, not their source file. Audited; Undo in the notice.</span>
        {change.isPending && <span className="ax-tagchooser__busy"><Check size={13} aria-hidden /> Applying…</span>}
      </div>
    </div>
  );
}

/** "Tag" button + popover for selected records or a query. */
export function ArtifactTagButton({ label = 'Tag', variant = 'secondary', size = 'sm', disabled, ...p }: ChooserProps & { label?: string; variant?: 'secondary' | 'ghost' | 'primary'; size?: 'sm' | 'md'; disabled?: boolean }) {
  const ref = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button ref={ref} size={size} variant={variant} leadingIcon={<TagIcon size={14} />} disabled={disabled || (!p.query && !p.ids?.length)}
        onClick={() => setOpen((o) => !o)} aria-haspopup="dialog" aria-expanded={open} data-testid="record-tag-button">
        {label}
      </Button>
      <Popover anchor={ref.current} open={open} onClose={() => setOpen(false)} placement="top-start" className="ax-tagpop" role="dialog" aria-label="Tag records">
        <ArtifactTagChooser {...p} onDone={() => { setOpen(false); p.onDone?.(); }} />
      </Popover>
    </>
  );
}

export function ArtifactTagDialog({ onClose, ...p }: ChooserProps & { onClose: () => void }) {
  const n = p.ids?.length ?? 0;
  return (
    <Dialog open onClose={onClose} size="sm" title={p.query ? 'Tag matching records' : `Tag ${n} record${n === 1 ? '' : 's'}`}
      description="Pick a tag or type a new name and press Enter. Tagging is recorded in the audit log.">
      <ArtifactTagChooser {...p} onDone={() => { onClose(); p.onDone?.(); }} />
    </Dialog>
  );
}

/** Tag filter pill: '' = all records, 'any' = tagged with any tag, '<id>' = that tag. */
export function RecordTagFilter({ cid, value, onChange, types, label = 'Tagged', allLabel = 'Tags: all records' }: { cid: string; value: string; onChange: (v: string) => void; types?: string[]; label?: string; allLabel?: string }) {
  const s = useArtifactTagSummary(cid);
  const tags = (s.data?.tags || []).map((t) => ({ ...t, n: types ? types.reduce((a, ty) => a + (t.by_type[ty] ?? 0), 0) : t.artifacts })).filter((t) => t.n > 0 || String(t.id) === value);
  if (!tags.length && !value) return null;
  const any = types ? tags.reduce((a, t) => a + t.n, 0) : s.data?.total_tagged ?? 0;
  return (
    <PillSelect size="sm" label={label} value={value} onChange={onChange}
      options={[{ value: '', label: allLabel }, { value: 'any', label: `Tagged (any tag)${any ? ` · ${fmtNum(any)}` : ''}` },
        ...tags.map((t) => ({ value: String(t.id), label: `${t.name} · ${fmtNum(t.n)}` }))]} />
  );
}

/** "N tagged records →" — from item-level tag views (Analyse tag facet, Tags page) to the tagged records. */
export function TaggedRecordsLink({ cid, tagId, className }: { cid: string; tagId?: number; className?: string }) {
  const nav = useNavigate();
  const s = useArtifactTagSummary(cid);
  const n = tagId ? s.data?.tags.find((t) => t.id === tagId)?.artifacts ?? 0 : s.data?.total_tagged ?? 0;
  if (!n) return null;
  return (
    <button type="button" className={cx('at-link ui-small', className)} data-testid="tagged-records-link"
      title="Messages, calls, locations and other records tagged individually (not counted in the item tag numbers)"
      onClick={() => nav(`/cases/${encodeURIComponent(cid)}/artifacts?tag=${tagId ?? 'any'}`)}>
      <TagsIcon size={12} aria-hidden="true" /> {fmtNum(n)} tagged record{n === 1 ? '' : 's'} (messages, calls …) →
    </button>
  );
}

/** Keep a {artifact_id: tags} map for visible rows fresh after changes (pages that do not get tags inline). */
export function useRecordTags(cid: string, ids: number[]) {
  const key = ids.join(',');
  const q = useQuery({ queryKey: qk.sub(cid, 'artifact-tags', 'of', key), queryFn: () => atApi.of(cid, ids), enabled: ids.length > 0 });
  const [map, setMap] = useState<Record<string, RecordTag[]>>({});
  useEffect(() => { if (q.data) setMap(q.data.tags); }, [q.data]);
  return map;
}
