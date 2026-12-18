// Keyboard review shortcuts for Analyse (list and thumbnail grid), like coding layouts in review platforms:
//   1–9        toggle favourite tag n on the current item
//   Shift+1–9  apply favourite tag n and move to the next item
//   J/K ↑/↓    next / previous result, Space check, Enter open (handled by Analyse itself)
//   ?          this cheat sheet
// Keys never fire while typing (inputs, text areas, search box, contenteditable) or while a menu / dialog / popover
// is open. Tag changes use the audited /tag-items and /untag-items routes; the item's tag chips update at once
// (optimistic) and roll back with an error toast when the server refuses (e.g. a read-only case).
import { useEffect, useRef, useSyncExternalStore } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import type { ItemDetail, TagRef } from '../../api/types';
import { qk } from '../../lib/hooks';
import { toast } from '../../components/ui';
import { Dialog } from '../../ui';
import { tagKeysApi, type ShortcutSlot } from './api';
import { useToggleKeyEvidence } from '../keyevidence';
import './tagkeys.css';

// ------------------------------------------------------------------ cheat-sheet store (shared with the strip)
let sheetOpen = false;
const subs = new Set<() => void>();
const emit = () => subs.forEach((f) => f());
export const openCheatSheet = () => { sheetOpen = true; emit(); };
const closeCheatSheet = () => { sheetOpen = false; emit(); };
const useSheetOpen = () => useSyncExternalStore((f) => { subs.add(f); return () => { subs.delete(f); }; }, () => sheetOpen);

// ------------------------------------------------------------------ data
export const shortcutsKey = (cid: string) => qk.sub(cid, 'tag-shortcuts');
export function useShortcutSlots(cid: string) {
  return useQuery({ queryKey: shortcutsKey(cid), queryFn: () => tagKeysApi.shortcuts(cid), enabled: !!cid, staleTime: 60_000, meta: { silent: true } });
}

const REFRESH = ['search', 'tags', 'overview', 'children', 'tag-stats'];

/** Toggle / apply a favourite tag on one item, optimistically (rollback on error). */
export function useTagToggle(cid: string) {
  const qc = useQueryClient();
  return async (itemId: number, slot: ShortcutSlot, mode: 'toggle' | 'apply'): Promise<boolean> => {
    if (slot.tag_id == null) return false;
    const key = qk.sub(cid, 'item', itemId);
    let d: ItemDetail | undefined = qc.getQueryData<ItemDetail>(key);
    if (!d) {
      try { d = (await qc.fetchQuery({ queryKey: key, queryFn: () => api.item(cid, itemId) })) as ItemDetail; } catch (e) { toast('error', 'Could not read the item', (e as Error).message); return false; }
    }
    const has = d.tags.some((t) => t.id === slot.tag_id);
    if (mode === 'apply' && has) return true;
    const remove = mode === 'toggle' && has;
    const prev = d;
    const ref: TagRef = { id: slot.tag_id, name: slot.name || '', color: slot.color };
    qc.setQueryData<ItemDetail>(key, { ...d, tags: remove ? d.tags.filter((t) => t.id !== slot.tag_id) : [...d.tags, ref] } as ItemDetail);
    try {
      if (remove) await api.untagItems(cid, { tag_id: slot.tag_id, item_ids: [itemId] });
      else await api.tagItems(cid, { tag_id: slot.tag_id, item_ids: [itemId] });
      toast('info', `${remove ? 'Removed' : 'Tagged'} “${slot.name}”`, `Key ${slot.slot} · item ${itemId}`);
      return true;
    } catch (e) {
      qc.setQueryData(key, prev);
      toast('error', `Tag “${slot.name}” was not ${remove ? 'removed' : 'applied'}`, (e as Error).message);
      return false;
    } finally {
      // server state wins (exclusive tag groups etc. may change other tags of the item)
      qc.invalidateQueries({ queryKey: key });
      qc.invalidateQueries({ predicate: (qq) => qq.queryKey[0] === 'case' && qq.queryKey[1] === cid && REFRESH.includes(String(qq.queryKey[2])) });
    }
  };
}

// ------------------------------------------------------------------ key evidence (star), key S
// Delegates to the key-evidence module's toggle (web/src/features/keyevidence: optimistic star state shared with
// every StarButton, rollback + error toast, audited key_evidence.* on the server).
export function useKeyEvidenceToggle(cid: string) {
  const tg = useToggleKeyEvidence(cid);
  return async (itemId: number): Promise<boolean> => {
    const on = await tg('item', itemId);
    toast('info', on ? 'Marked as key evidence' : 'Removed from key evidence', `Key S · item ${itemId}`);
    return true;
  };
}

// ------------------------------------------------------------------ key guard
const BLOCKING = '.cm, .modal, .menubar, [role="dialog"], [role="menu"], [role="listbox"][aria-label="Options"], .ui-popover';
export function shortcutBlocked(e: KeyboardEvent): boolean {
  if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return true;
  const t = e.target as HTMLElement | null;
  if (t && (['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable)) return true;
  if (t?.closest?.(BLOCKING)) return true;
  return !!document.querySelector('.cm, .modal, [role="dialog"][aria-modal="true"], .ui-popover');
}

/** Digit 1–9 of a key event by physical key (so Shift+1 works on every layout), else null. */
export function slotOf(e: KeyboardEvent): number | null {
  const m = /^(?:Digit|Numpad)([1-9])$/.exec(e.code || '');
  if (m) return Number(m[1]);
  return /^[1-9]$/.test(e.key) ? Number(e.key) : null;
}

// ------------------------------------------------------------------ component
/** Mount once in a result screen: global 1–9 / Shift+1–9 / ? handler + the cheat-sheet overlay. */
export function ReviewShortcuts({ cid, itemId, onNext }: { cid: string; itemId: number | null; onNext: () => void }) {
  const slots = useShortcutSlots(cid).data?.slots;
  const toggle = useTagToggle(cid);
  const star = useKeyEvidenceToggle(cid);
  const latest = useRef({ itemId, onNext, slots, toggle, star });
  latest.current = { itemId, onNext, slots, toggle, star };
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.key === '?') {
        if (shortcutBlocked(e)) return;
        e.preventDefault();
        openCheatSheet();
        return;
      }
      if ((e.code === 'KeyS' || e.key === 's' || e.key === 'S') && !e.shiftKey) {
        if (shortcutBlocked(e)) return;
        e.preventDefault();
        const id = latest.current.itemId;
        if (id == null) { toast('info', 'Select an item first', 'S marks the item shown in the detail pane as key evidence.'); return; }
        void latest.current.star(id);
        return;
      }
      const n = slotOf(e);
      if (n == null) return;
      if (shortcutBlocked(e)) return;
      const { itemId: id, slots: s, toggle: tg, onNext: next } = latest.current;
      e.preventDefault();
      if (id == null) { toast('info', 'Select an item first', 'Keys 1–9 tag the item shown in the detail pane.'); return; }
      const slot = s?.[n - 1];
      if (!slot || slot.tag_id == null) { toast('info', `No tag on key ${n}`, 'Choose favourite tags with “Review keys” in the detail pane.'); return; }
      if (e.shiftKey) {
        void tg(id, slot, 'apply').then((ok) => { if (ok) next(); });
      } else {
        void tg(id, slot, 'toggle');
      }
    };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  }, []);
  return <CheatSheet slots={slots} />;
}

const ROWS: [string[], string][] = [
  [['1', '…', '9'], 'Toggle favourite tag 1–9 on the current item'],
  [['Shift', '1', '…', '9'], 'Apply favourite tag and move to the next item'],
  [['S'], 'Mark / unmark the current item as key evidence (star)'],
  [['J', '↓'], 'Next result'],
  [['K', '↑'], 'Previous result'],
  [['Space'], 'Check / uncheck the current item'],
  [['Enter'], 'Open folder or container'],
  [['Ctrl', 'A'], 'Check all loaded results'],
  [['Esc'], 'Clear checked items'],
  [['Ctrl', 'T'], 'Tag dialog for the checked / current items'],
  [['?'], 'Show this list'],
];

export function CheatSheet({ slots }: { slots?: ShortcutSlot[] }) {
  const open = useSheetOpen();
  if (!open) return null;
  const fav = (slots || []).filter((s) => s.tag_id != null);
  return (
    <Dialog open onClose={closeCheatSheet} size="md" title="Review keyboard shortcuts" className="tk-sheet"
      description="Keys work in Analyse (list and thumbnails) when no text field, menu or dialog has focus. Every tag change is recorded in the audit log.">
      <div className="tk-sheet__grid">
        <table className="tk-sheet__table">
          <caption className="ui-micro">Keys</caption>
          <tbody>
            {ROWS.map(([keys, what]) => (
              <tr key={what}><th scope="row">{keys.map((k, i) => (k === '…' ? <span key={i} className="tk-sheet__dots">…</span> : <kbd key={i} className="tk-kbd">{k}</kbd>))}</th><td>{what}</td></tr>
            ))}
          </tbody>
        </table>
        <table className="tk-sheet__table">
          <caption className="ui-micro">Your favourite tags</caption>
          <tbody>
            {fav.length ? fav.map((s) => (
              <tr key={s.slot}><th scope="row"><kbd className="tk-kbd">{s.slot}</kbd></th><td><i className="tk-dot" style={{ background: s.color || 'var(--ink-3)' }} aria-hidden />{s.name}</td></tr>
            )) : <tr><td colSpan={2} className="tk-muted">No favourite tags yet — choose them with “Review keys” in the detail pane.</td></tr>}
          </tbody>
        </table>
      </div>
    </Dialog>
  );
}
