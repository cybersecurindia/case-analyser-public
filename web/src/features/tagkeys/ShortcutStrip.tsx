// Numbered strip of the examiner's favourite tags in the detail pane (keys 1–9 / Shift+1–9 in Analyse) and the
// dialog that chooses them (stored per examiner, per case, on the server; audited as tag.shortcuts).
import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Keyboard, Settings2 } from 'lucide-react';
import { api } from '../../api/client';
import type { ItemDetail } from '../../api/types';
import { qk } from '../../lib/hooks';
import { toast } from '../../components/ui';
import { Button, Dialog, IconButton, PillSelect, cx } from '../../ui';
import { tagKeysApi } from './api';
import { openCheatSheet, shortcutsKey, useShortcutSlots, useTagToggle } from './ReviewShortcuts';
import './tagkeys.css';

export function ShortcutStrip({ cid, item }: { cid: string; item: ItemDetail }) {
  const slots = useShortcutSlots(cid).data?.slots;
  const toggle = useTagToggle(cid);
  const [edit, setEdit] = useState(false);
  const fav = (slots || []).filter((s) => s.tag_id != null);
  const has = new Set(item.tags.map((t) => t.id));
  return (
    <div className="tk-strip" role="group" aria-label="Review keys (favourite tags)">
      {fav.map((s) => {
        const on = has.has(s.tag_id!);
        return (
          <button key={s.slot} type="button" className={cx('tk-key', on && 'is-on')} aria-pressed={on}
            aria-keyshortcuts={`${s.slot} Shift+${s.slot}`}
            title={`Key ${s.slot}: ${on ? 'remove' : 'apply'} “${s.name}” · Shift+${s.slot}: apply and go to the next item`}
            onClick={() => { void toggle(item.id, s, 'toggle'); }}>
            <kbd className="tk-kbd" aria-hidden>{s.slot}</kbd>
            <i className="tk-dot" style={{ background: s.color || 'var(--ink-3)' }} aria-hidden />
            <span className="tk-key__name">{s.name}</span>
          </button>
        );
      })}
      {!fav.length && <span className="tk-muted tk-strip__hint">Tag with keys 1–9:</span>}
      <Button size="sm" variant="ghost" leadingIcon={<Settings2 size={14} />} onClick={() => setEdit(true)}
        title="Choose up to 9 favourite tags for keys 1–9">{fav.length ? 'Keys' : 'Review keys…'}</Button>
      <IconButton label="Keyboard shortcuts (?)" icon={<Keyboard size={15} />} variant="ghost" size="sm" onClick={openCheatSheet}
        aria-keyshortcuts="?" />
      {edit && <ShortcutDialog cid={cid} onClose={() => setEdit(false)} />}
    </div>
  );
}

export function ShortcutDialog({ cid, onClose }: { cid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const cur = useShortcutSlots(cid).data;
  const tags = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const [sel, setSel] = useState<string[]>(Array(9).fill(''));
  useEffect(() => { if (cur) setSel(cur.slots.map((s) => (s.tag_id != null ? String(s.tag_id) : ''))); }, [cur]);
  const save = useMutation({
    mutationFn: () => tagKeysApi.setShortcuts(cid, sel.map((v) => (v ? Number(v) : null))),
    onSuccess: (r) => { qc.setQueryData(shortcutsKey(cid), r); toast('success', 'Review keys saved', 'Recorded in the audit log.'); onClose(); },
    onError: (e) => toast('error', 'Review keys were not saved', (e as Error).message),
  });
  const options = [{ value: '', label: '— none —' }, ...(tags.data || []).map((t) => ({ value: String(t.id), label: t.name }))];
  return (
    <Dialog open onClose={onClose} size="sm" title="Review keys"
      description={<>Choose a favourite tag for each key. In Analyse, <kbd className="tk-kbd">1</kbd>–<kbd className="tk-kbd">9</kbd> toggles the tag on the current item and <kbd className="tk-kbd">Shift</kbd>+number applies it and moves to the next item. Saved for you{cur?.user ? ` (${cur.user})` : ''} in this case.</>}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" onClick={() => save.mutate()} disabled={save.isPending}>Save</Button></>}>
      {!tags.data?.length && <p className="tk-muted">This case has no tags yet — create one with the Tag button first.</p>}
      <ol className="tk-slots">
        {sel.map((v, i) => (
          <li key={i} className="tk-slots__row">
            <kbd className="tk-kbd" aria-hidden>{i + 1}</kbd>
            <PillSelect size="sm" variant="soft" label={`Tag for key ${i + 1}`} value={v} options={options}
              onChange={(nv) => setSel((s) => s.map((x, j) => (j === i ? nv : x)))} />
          </li>
        ))}
      </ol>
    </Dialog>
  );
}
