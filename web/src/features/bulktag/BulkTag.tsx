// Bulk tagging UI: "Tag / Untag all N results" with a dry-run preview and typed confirmation, tag from a list of
// hashes / item ids / paths, recent tag changes with exact Undo, and tag groups (exclusive) for the tag manager.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ClipboardCopy, Download, FileUp, History, ListChecks, Tags as TagsIcon, Trash2, Undo2, X } from 'lucide-react';
import { api } from '../../api/client';
import type { SearchRequest, Tag } from '../../api/types';
import { fmtDate, fmtNum } from '../../lib/format';
import { qk } from '../../lib/hooks';
import { TAG_COLORS } from '../../lib/palette';
import { copyText } from '../../lib/clipboard';
import { useToast } from '../../components/ui';
import { Badge, Button, Card, Checkbox, Dialog, Menu, cx } from '../../ui';
import { bulkApi, selectingSearch, type BulkOp, type BulkPreview, type BulkTarget, type ListKind, type ListSummary, type TagBatch, type TagGroup } from './api';
import './bulktag.css';

const REFRESH = ['tags', 'search', 'item', 'overview', 'children', 'tag-batches', 'tag-groups', 'tag-stats', 'bulk-preview'];

export function useBulkRefresh(cid: string) {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && REFRESH.includes(String(q.queryKey[2])) });
}

/** Undo a batch from anywhere (toast action, history panel). */
export function useUndoBatch(cid: string) {
  const toast = useToast();
  const refresh = useBulkRefresh(cid);
  return useMutation({
    mutationFn: (id: number) => bulkApi.undo(cid, id),
    onSuccess: (r) => { toast('success', `Undone — tag “${r.batch.tag_name}”`, `${fmtNum(r.batch.removed)} tag(s) removed, ${fmtNum(r.batch.added)} restored. Recorded in the audit log.`); refresh(); },
    onError: (e) => toast('error', 'Undo refused', (e as Error).message),
  });
}

const digits = (s: string) => s.replace(/[^0-9]/g, '');

// ------------------------------------------------------------------------------------------ preview + apply
/** Tag chooser + dry-run counts + apply. Used by the bulk dialog and by tag-from-list. */
export function BulkTagPanel({ cid, op, target, onDone, what }: { cid: string; op: BulkOp; target: BulkTarget; onDone: () => void; what: string }) {
  const toast = useToast();
  const refresh = useBulkRefresh(cid);
  const undo = useUndoBatch(cid);
  const { data: tags } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const { data: groups } = useQuery({ queryKey: qk.sub(cid, 'tag-groups'), queryFn: () => bulkApi.groups(cid) });
  const [tagId, setTagId] = useState<number | ''>('');
  const [newName, setNewName] = useState('');
  const [family, setFamily] = useState(false);
  const [typed, setTyped] = useState('');
  const choices = useMemo(() => (tags || []).filter((t) => op === 'add' || t.count > 0), [tags, op]);
  const gname = (t: Tag & { group_id?: number | null }) => groups?.find((g) => g.id === t.group_id);
  const body = { ...target, include_family: family, tag_id: Number(tagId), op };
  const pv = useQuery({
    queryKey: qk.sub(cid, 'bulk-preview', JSON.stringify(body)),
    queryFn: () => bulkApi.preview(cid, body),
    enabled: tagId !== '', staleTime: 0, gcTime: 0, retry: false,
  });
  const p: BulkPreview | undefined = pv.data;
  useEffect(() => { setTyped(''); }, [tagId, family, op]);
  const create = useMutation({
    mutationFn: () => api.createTag(cid, { name: newName.trim(), color: TAG_COLORS[(tags?.length ?? 0) % TAG_COLORS.length] }),
    onSuccess: (t) => { setNewName(''); setTagId(t.id); refresh(); },
  });
  const apply = useMutation({
    mutationFn: () => bulkApi.apply(cid, { ...body, confirm_count: p?.confirm_required ? p.targeted : undefined }),
    onSuccess: (r) => {
      const n = op === 'add' ? r.added : r.removed;
      const excl = Object.entries(r.excl_by_tag || {}).map(([k, v]) => `${fmtNum(v)} × “${k}”`).join(', ');
      toast('success', `${op === 'add' ? 'Tagged' : 'Untagged'} ${fmtNum(n)} item${n === 1 ? '' : 's'} “${p?.tag.name}”`,
        [excl && `Exclusive group: removed ${excl}.`, r.batch_id ? `Batch #${r.batch_id} — can be undone from Tag history.` : 'Nothing changed.'].filter(Boolean).join(' '),
        r.batch_id ? [{ label: 'Undo', onClick: () => undo.mutate(r.batch_id!) }] : undefined);
      refresh();
      onDone();
    },
    onError: (e) => { toast('error', 'Not applied', (e as Error).message); pv.refetch(); },
  });
  const changes = p ? p.would_change + p.excl_items + p.noted : 0;
  const confirmOk = !p?.confirm_required || digits(typed) === String(p.targeted);
  const can = !!p && !p.over_cap && changes > 0 && confirmOk && !apply.isPending;
  return (
    <div className="bt-panel">
      <div className="bt-row">
        <label className="bt-label" htmlFor="bt-tag">{op === 'add' ? 'Apply tag' : 'Remove tag'}</label>
        <select id="bt-tag" className="bt-select" value={tagId} onChange={(e) => setTagId(e.target.value ? Number(e.target.value) : '')} data-testid="bulk-tag-select">
          <option value="">Choose a tag…</option>
          {choices.map((t) => {
            const g = gname(t as Tag & { group_id?: number | null });
            return <option key={t.id} value={t.id}>{t.name} ({fmtNum(t.count)}){g ? ` — ${g.name}${g.exclusive ? ' · exclusive' : ''}` : ''}</option>;
          })}
        </select>
        {op === 'add' && (
          <form className="bt-new" onSubmit={(e) => { e.preventDefault(); if (newName.trim()) create.mutate(); }}>
            <input className="bt-input" placeholder="or new tag…" aria-label="New tag name" value={newName} onChange={(e) => setNewName(e.target.value)} />
            <Button size="sm" type="submit" variant="ghost" disabled={!newName.trim()} loading={create.isPending}>Create</Button>
          </form>
        )}
      </div>
      <Checkbox checked={family} onChange={setFamily} label="Include family (e-mail + attachments, container members of the same family)" />
      {tagId === '' ? (
        <p className="bt-faint">Choose a tag to see exactly what would change. Nothing is changed until you apply.</p>
      ) : pv.isLoading ? (
        <p className="bt-faint">Counting…</p>
      ) : pv.error ? (
        <p className="bt-error" role="alert">{(pv.error as Error).message}</p>
      ) : p && (
        <div className="bt-preview" aria-live="polite" data-testid="bulk-preview">
          <dl className="bt-counts">
            <div><dt>Matched ({what})</dt><dd className="ui-tnum">{fmtNum(p.matched)}</dd></div>
            {family && <div><dt>+ family members</dt><dd className="ui-tnum">{fmtNum(p.family_added)}</dd></div>}
            <div><dt>Targeted</dt><dd className="ui-tnum">{fmtNum(p.targeted)}</dd></div>
            <div><dt>{op === 'add' ? 'Already tagged' : 'Carry the tag'}</dt><dd className="ui-tnum">{fmtNum(p.already)}</dd></div>
            <div className="is-key"><dt>{op === 'add' ? 'Will be tagged' : 'Will be untagged'}</dt><dd className="ui-tnum">{fmtNum(p.would_change)}</dd></div>
          </dl>
          {p.group?.exclusive && (
            <div className={cx('bt-excl', p.excl_removals.length > 0 && 'is-warn')}>
              <b>Exclusive group “{p.group.name}”:</b>{' '}
              {p.excl_removals.length ? <>these items lose their other tag of the group — {p.excl_removals.map((x) => `“${x.name}” from ${fmtNum(x.items)}`).join(', ')} ({fmtNum(p.excl_items)} items). Recorded for undo.</> : 'no item carries another tag of this group.'}
            </div>
          )}
          {p.over_cap && <p className="bt-error" role="alert">{fmtNum(p.targeted)} items — one bulk change is limited to {fmtNum(p.cap)} items. Narrow the search or split it.</p>}
          {p.confirm_required && !p.over_cap && changes > 0 && (
            <label className="bt-confirm">
              <span>This changes more than {fmtNum(p.confirm_over)} items. Type <b className="ui-tnum">{fmtNum(p.targeted)}</b> to confirm:</span>
              <input className="bt-input" inputMode="numeric" value={typed} onChange={(e) => setTyped(e.target.value)} aria-label="Type the number of targeted items" data-testid="bulk-confirm-count" />
            </label>
          )}
          {changes === 0 && !p.over_cap && <p className="bt-faint">Nothing would change.</p>}
        </div>
      )}
      <div className="bt-actions">
        <span className="bt-faint">Limit {fmtNum(p?.cap ?? 1_000_000)} items per change · every change is audited and can be undone.</span>
        <Button variant={op === 'remove' ? 'danger' : 'primary'} disabled={!can} loading={apply.isPending} onClick={() => apply.mutate()} data-testid="bulk-apply">
          {op === 'add' ? 'Tag' : 'Untag'} {p ? fmtNum(op === 'add' ? p.would_change : p.would_change) : ''} items
        </Button>
      </div>
    </div>
  );
}

export function BulkTagDialog({ open, onClose, cid, op, target, count, what = 'results' }: {
  open: boolean; onClose: () => void; cid: string; op: BulkOp; target: BulkTarget; count: number; what?: string;
}) {
  return (
    <Dialog open={open} onClose={onClose} size="md" title={`${op === 'add' ? 'Tag' : 'Untag'} all ${fmtNum(count)} ${what}`}
      description="Uses the current query and filters on the server — every matching item, not only the rows on screen. Review the counts before applying.">
      {open && <BulkTagPanel cid={cid} op={op} target={target} onDone={onClose} what={what} />}
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------- tag from list
const KINDS: { value: ListKind; label: string }[] = [
  { value: 'auto', label: 'Detect per line' }, { value: 'md5', label: 'MD5' }, { value: 'sha1', label: 'SHA-1' },
  { value: 'sha256', label: 'SHA-256' }, { value: 'id', label: 'Item IDs' }, { value: 'path', label: 'File paths' },
];

function download(text: string, name: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
}

export function TagFromListDialog({ open, onClose, cid }: { open: boolean; onClose: () => void; cid: string }) {
  const toast = useToast();
  const [text, setText] = useState('');
  const [kind, setKind] = useState<ListKind>('auto');
  const [res, setRes] = useState<ListSummary | null>(null);
  const [step, setStep] = useState<'list' | 'tag'>('list');
  const file = useRef<HTMLInputElement>(null);
  const resolve = useMutation({ mutationFn: () => bulkApi.resolveList(cid, { text, kind }), onSuccess: setRes, onError: (e) => toast('error', 'Could not read the list', (e as Error).message) });
  const reset = () => { setRes(null); setStep('list'); };
  const close = () => { reset(); setText(''); onClose(); };
  const csv = async () => {
    try { download(await bulkApi.unmatchedCsv(cid, { text, kind }), 'unmatched.csv'); } catch (e) { toast('error', 'Download failed', (e as Error).message); }
  };
  const readFile = async (f: File | undefined) => {
    if (!f) return;
    if (f.size > 64 * 1024 * 1024) { toast('error', 'File too large', 'Import lists of up to 64 MB.'); return; }
    setText(await f.text()); reset();
  };
  return (
    <Dialog open={open} onClose={close} size="lg" title="Tag from a list"
      description="Paste or import MD5 / SHA-1 / SHA-256 hashes, item IDs or file paths — one per line (md5sum and CSV lines work: the first value is used). Paths are matched case-insensitively, with or without the evidence prefix (ev1: or the evidence label).">
      {step === 'list' ? (
        <div className="bt-panel">
          <textarea className="bt-textarea" value={text} onChange={(e) => { setText(e.target.value); setRes(null); }} spellCheck={false}
            placeholder={'d41d8cd98f00b204e9800998ecf8427f\n/Documents/Invoices/INV-0031.pdf\n1234'} aria-label="List of hashes, item ids or paths" data-testid="taglist-text" />
          <div className="bt-row">
            <label className="bt-label" htmlFor="bt-kind">Values are</label>
            <select id="bt-kind" className="bt-select" value={kind} onChange={(e) => { setKind(e.target.value as ListKind); setRes(null); }}>
              {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
            </select>
            <input ref={file} type="file" hidden accept=".txt,.csv,.tsv,.md5,.sha1,.sha256,.hash,.lst,text/plain,text/csv" onChange={(e) => { readFile(e.target.files?.[0]); e.target.value = ''; }} />
            <Button size="sm" variant="ghost" leadingIcon={<FileUp size={14} />} onClick={() => file.current?.click()}>Import file…</Button>
            <span className="bt-grow" />
            <Button size="sm" variant="primary" disabled={!text.trim()} loading={resolve.isPending} onClick={() => resolve.mutate()} data-testid="taglist-resolve">Find matches</Button>
          </div>
          {res && (
            <>
              <dl className="bt-counts">
                <div><dt>Entries</dt><dd className="ui-tnum">{fmtNum(res.entries)}</dd></div>
                <div><dt>Matched</dt><dd className="ui-tnum">{fmtNum(res.matched_entries)}</dd></div>
                <div><dt>Unmatched</dt><dd className="ui-tnum">{fmtNum(res.unmatched_entries)}</dd></div>
                <div className="is-key"><dt>Items found</dt><dd className="ui-tnum">{fmtNum(res.items)}</dd></div>
              </dl>
              <div className="bt-lists">
                <div className="bt-list">
                  <div className="bt-list__head"><b>Matched</b><span className="bt-faint">{Object.entries(res.kinds).map(([k, n]) => `${k} ${fmtNum(n)}`).join(' · ')}</span></div>
                  <ul data-testid="taglist-matched">{res.matched.map((m) => <li key={m.kind + m.value}><span className="bt-mono">{m.value}</span><Badge size="sm" variant="soft">{m.kind}</Badge><span className="ui-tnum bt-faint">{fmtNum(m.items)} item{m.items === 1 ? '' : 's'}</span></li>)}</ul>
                </div>
                <div className="bt-list">
                  <div className="bt-list__head"><b>Unmatched</b>
                    {res.unmatched_entries > 0 && <span className="bt-links">
                      <Button size="sm" variant="ghost" leadingIcon={<Download size={13} />} onClick={csv}>CSV</Button>
                      <Button size="sm" variant="ghost" leadingIcon={<ClipboardCopy size={13} />} onClick={async () => { if (await copyText(res.unmatched.map((u) => u.value).join('\n'))) toast('success', 'Unmatched values copied'); }}>Copy</Button>
                    </span>}
                  </div>
                  <ul data-testid="taglist-unmatched">{res.unmatched.map((u) => <li key={u.kind + u.value}><span className="bt-mono">{u.value}</span><span className="bt-faint">{u.reason}</span></li>)}</ul>
                </div>
              </div>
              {res.truncated && <p className="bt-faint">Only the first 2,000 of each list are shown; the CSV has every unmatched entry.</p>}
              <div className="bt-actions"><span className="bt-faint">Matching uses the hashes and paths recorded at processing time.</span>
                <Button variant="primary" disabled={!res.items} onClick={() => setStep('tag')} data-testid="taglist-continue">Tag {fmtNum(res.items)} items…</Button></div>
            </>
          )}
        </div>
      ) : (
        <>
          <Button size="sm" variant="ghost" onClick={() => setStep('list')}>← Back to the list</Button>
          <BulkTagPanel cid={cid} op="add" target={{ list: { text, kind } }} onDone={close} what="from the list" />
        </>
      )}
    </Dialog>
  );
}

// --------------------------------------------------------------------------------------------- history
function describe(b: TagBatch): string {
  if (b.op === 'undo') return `Undo of #${b.undo_of}: −${fmtNum(b.removed)} / +${fmtNum(b.added)}`;
  const n = b.op === 'add' ? `+${fmtNum(b.added)}` : `−${fmtNum(b.removed)}`;
  const ex = b.excl_removed ? ` (−${fmtNum(b.excl_removed)} exclusive)` : '';
  const src = b.source?.kind ? ` · ${b.source.kind.replace(/\+/g, ' + ')}${b.source.include_family ? ' + family' : ''}` : '';
  return `${n}${ex}${src}`;
}

export function TagHistoryPanel({ cid, limit = 30 }: { cid: string; limit?: number }) {
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'tag-batches', limit), queryFn: () => bulkApi.batches(cid, limit) });
  const undo = useUndoBatch(cid);
  const [ask, setAsk] = useState<number | null>(null);
  const check = useQuery({ queryKey: qk.sub(cid, 'tag-batches', 'check', ask), queryFn: () => bulkApi.batch(cid, ask!), enabled: ask != null, staleTime: 0, gcTime: 0 });
  if (isLoading) return <p className="bt-faint">Loading…</p>;
  if (!data?.batches.length) return <p className="bt-faint">No tag changes yet.</p>;
  const c = check.data;
  return (
    <div className="bt-history" data-testid="tag-history">
      {ask != null && c && (
        <div className={cx('bt-excl', c.check.conflicts > 0 || c.check.deleted_tags.length ? 'is-warn' : '')} role="alert">
          {c.check.deleted_tags.length ? <>Batch #{ask} cannot be undone: its tag was deleted.</>
            : c.check.conflicts ? <>Batch #{ask} cannot be undone: {fmtNum(c.check.conflicts)} of its {fmtNum(c.check.rows)} tag changes were changed again afterwards. Undo the later changes first.</>
              : <>Undo batch #{ask} (“{c.tag_name}”): {c.rows['+'] ? `remove ${fmtNum(c.rows['+'])} tag(s)` : ''}{c.rows['+'] && c.rows['-'] ? ', ' : ''}{c.rows['-'] ? `restore ${fmtNum(c.rows['-'])} tag(s) exactly as they were` : ''}{c.rows['~'] ? `, restore ${fmtNum(c.rows['~'])} note(s)` : ''}.</>}
          <span className="bt-links">
            {!c.check.conflicts && !c.check.deleted_tags.length && <Button size="sm" variant="primary" loading={undo.isPending} onClick={() => undo.mutate(ask, { onSettled: () => setAsk(null) })} data-testid="tag-undo-confirm">Undo</Button>}
            <Button size="sm" variant="ghost" onClick={() => setAsk(null)}>Cancel</Button>
          </span>
        </div>
      )}
      <table className="bt-table">
        <thead><tr><th>When</th><th>Who</th><th>Tag</th><th>Change</th><th aria-label="Undo" /></tr></thead>
        <tbody>
          {data.batches.map((b) => (
            <tr key={b.id} className={cx(b.undone_at && 'is-undone')}>
              <td className="ui-tnum">{fmtDate(b.at)}</td>
              <td>{b.actor || '—'}</td>
              <td>{b.op === 'remove' ? 'Untag ' : b.op === 'undo' ? '' : 'Tag '}<b>{b.tag_name ?? '(deleted)'}</b></td>
              <td className="ui-tnum">{describe(b)}{b.undone_at && <span className="bt-faint"> · undone {fmtDate(b.undone_at)}{b.undone_by ? ` by ${b.undone_by}` : ''}</span>}</td>
              <td>{b.undoable && <Button size="sm" variant="ghost" leadingIcon={<Undo2 size={13} />} onClick={() => setAsk(b.id)} aria-label={`Undo batch ${b.id}`}>Undo</Button>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {data.total > data.batches.length && <p className="bt-faint">Showing the latest {fmtNum(data.batches.length)} of {fmtNum(data.total)} tag changes. The full record is in the audit log.</p>}
    </div>
  );
}

export function TagHistoryDialog({ open, onClose, cid }: { open: boolean; onClose: () => void; cid: string }) {
  return (
    <Dialog open={open} onClose={onClose} size="lg" title="Recent tag changes"
      description="Every tag / untag is a batch. Undo restores exactly the prior state (including tags removed by an exclusive group) and is itself audited. Undo is refused if any of the batch's rows were changed since.">
      {open && <TagHistoryPanel cid={cid} />}
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------- Analyse header menu
/** "Tag all ▾" in the Analyse results header: tag / untag every result of the current query + filters. */
export function AnalyseBulkTagMenu({ cid, search, total }: { cid: string; search: SearchRequest; total: number }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const [dlg, setDlg] = useState<'add' | 'remove' | 'list' | 'history' | null>(null);
  const target = useMemo<BulkTarget>(() => ({ search: selectingSearch(search) }), [search]);
  return (
    <>
      <Button ref={setAnchor} size="sm" variant="ghost" leadingIcon={<TagsIcon size={14} />} trailingIcon={<ChevronDown size={13} />}
        aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)} data-testid="analyse-bulktag-menu">Tag all</Button>
      <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} placement="bottom-end" aria-label="Bulk tagging"
        items={[
          { id: 'add', label: `Tag all ${fmtNum(total)} results…`, icon: <TagsIcon size={14} />, description: 'Every result of the current query and filters — preview first', onSelect: () => setDlg('add'), disabled: !total },
          { id: 'remove', label: `Untag all ${fmtNum(total)} results…`, icon: <X size={14} />, description: 'Remove one tag from every result', onSelect: () => setDlg('remove'), disabled: !total },
          { type: 'separator' },
          { id: 'list', label: 'Tag from a list…', icon: <ListChecks size={14} />, description: 'Hashes, item IDs or file paths', onSelect: () => setDlg('list') },
          { id: 'history', label: 'Recent tag changes / Undo…', icon: <History size={14} />, onSelect: () => setDlg('history') },
        ]} />
      <BulkTagDialog open={dlg === 'add' || dlg === 'remove'} onClose={() => setDlg(null)} cid={cid} op={dlg === 'remove' ? 'remove' : 'add'} target={target} count={total} />
      <TagFromListDialog open={dlg === 'list'} onClose={() => setDlg(null)} cid={cid} />
      <TagHistoryDialog open={dlg === 'history'} onClose={() => setDlg(null)} cid={cid} />
    </>
  );
}

// ------------------------------------------------------------------------------------------ tag groups card
/** Tag manager: groups of tags, optionally exclusive (Relevant / Not relevant / Privileged style). */
export function TagGroupsCard({ cid }: { cid: string }) {
  const toast = useToast();
  const refresh = useBulkRefresh(cid);
  const { data: tags } = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const { data: groups } = useQuery({ queryKey: qk.sub(cid, 'tag-groups'), queryFn: () => bulkApi.groups(cid) });
  const [name, setName] = useState('');
  const [exclusive, setExclusive] = useState(true);
  const err = (e: unknown) => toast('error', 'Tag group not saved', (e as Error).message);
  const create = useMutation({ mutationFn: () => bulkApi.createGroup(cid, { name: name.trim(), exclusive }), onSuccess: () => { setName(''); refresh(); }, onError: err });
  const update = useMutation({ mutationFn: (a: { id: number; b: Parameters<typeof bulkApi.updateGroup>[2] }) => bulkApi.updateGroup(cid, a.id, a.b), onSuccess: refresh, onError: err });
  const del = useMutation({ mutationFn: (id: number) => bulkApi.deleteGroup(cid, id), onSuccess: refresh, onError: err });
  const grouped = new Set((groups || []).flatMap((g) => g.tag_ids));
  const free = (tags || []).filter((t) => !grouped.has(t.id));
  const tagName = (id: number) => tags?.find((t) => t.id === id);
  return (
    <Card padding="sm" className="bt-groups" data-testid="tag-groups">
      <div className="bt-list__head"><b>Tag groups</b><span className="bt-faint">Exclusive: an item keeps at most one tag of the group — applying one removes the others (undoable).</span></div>
      {(groups || []).map((g: TagGroup) => (
        <div key={g.id} className="bt-group">
          <div className="bt-row">
            <b className="bt-group__name">{g.name}</b>
            <Checkbox checked={g.exclusive} onChange={(v) => update.mutate({ id: g.id, b: { exclusive: v } })} label="Exclusive" />
            <span className="bt-grow" />
            <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={13} />} aria-label={`Delete group ${g.name}`}
              onClick={() => { if (confirm(`Delete tag group “${g.name}”? The tags and tagged items are kept.`)) del.mutate(g.id); }}>Delete</Button>
          </div>
          <div className="bt-chips">
            {g.tag_ids.map((id) => {
              const t = tagName(id);
              return (
                <span key={id} className="bt-chip"><i style={{ background: t?.color || 'var(--ink-3)' }} />{t?.name ?? id}
                  <button type="button" aria-label={`Remove ${t?.name} from ${g.name}`} onClick={() => update.mutate({ id: g.id, b: { tag_ids: g.tag_ids.filter((x) => x !== id) } })}><X size={12} /></button>
                </span>
              );
            })}
            {free.length > 0 && (
              <select className="bt-select bt-select--sm" value="" aria-label={`Add a tag to ${g.name}`} onChange={(e) => { if (e.target.value) update.mutate({ id: g.id, b: { tag_ids: [...g.tag_ids, Number(e.target.value)] } }); }}>
                <option value="">+ Add tag…</option>
                {free.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            )}
          </div>
          {g.exclusive && g.conflicts > 0 && <p className="bt-warn">{fmtNum(g.conflicts)} item{g.conflicts === 1 ? '' : 's'} already carr{g.conflicts === 1 ? 'ies' : 'y'} more than one tag of this group (tagged before it was made exclusive). Existing tags are not changed automatically.</p>}
        </div>
      ))}
      <form className="bt-row" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
        <input className="bt-input" placeholder="New group, e.g. Relevance" aria-label="New tag group name" value={name} onChange={(e) => setName(e.target.value)} />
        <Checkbox checked={exclusive} onChange={setExclusive} label="Exclusive" />
        <Button size="sm" type="submit" variant="secondary" disabled={!name.trim()} loading={create.isPending}>Add group</Button>
      </form>
    </Card>
  );
}

/** Buttons for the tag manager page: tag from list + history. */
export function TagManagerTools({ cid }: { cid: string }) {
  const [dlg, setDlg] = useState<'list' | 'history' | null>(null);
  return (
    <>
      <Button size="sm" variant="secondary" leadingIcon={<ListChecks size={14} />} onClick={() => setDlg('list')}>Tag from list…</Button>
      <Button size="sm" variant="ghost" leadingIcon={<History size={14} />} onClick={() => setDlg('history')} data-testid="tag-history-open">Tag history / Undo</Button>
      <TagFromListDialog open={dlg === 'list'} onClose={() => setDlg(null)} cid={cid} />
      <TagHistoryDialog open={dlg === 'history'} onClose={() => setDlg(null)} cid={cid} />
    </>
  );
}
