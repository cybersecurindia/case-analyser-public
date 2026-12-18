// Phone-style chat view over GET /conversations/{key}/messages (docs/FEATURES_B1.md §5): windows around a message,
// infinite scroll in both directions, search-in-conversation with next/prev, multi-select (click, Shift+click range,
// Ctrl/⌘+click or the check circle to add single messages) → bookmark / tag (artifact-level tags, features/artifacttags)
// / star as key evidence.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { CornerUpRight, FileText, Info, MessagesSquare, Paperclip, Star, X } from 'lucide-react';
import {
  Avatar, AvatarStack, Badge, Button, ContextMenu, EmptyState, IconButton, SearchField, Skeleton, SkeletonGroup, Tooltip, cx,
  type MenuEntry,
} from '../../ui';
import { BookmarkButton } from '../core';
import { StarButton } from '../keyevidence';
import { ArtifactTagButton, ArtifactTagDialog, RecordTagChips, RecordTagFilter, atApi, useStarRecords, type ArtifactQuery } from '../artifacttags';
import { analyseHref } from '../../lib/searchState';
import { copyText } from '../../lib/clipboard';
import { useDebounced } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { xapi, type ChatMessage, type Conversation, type MessagesPage } from './api';
import { Highlight, PlatformIcon, dayKey, fmtDate, fmtDayLong, fmtRange, fmtTime, platformInfo, tzSuffix, useNotify, useTz } from './shared';

const PAGE = 80;
const GROUP_GAP_MS = 5 * 60 * 1000;

/** Words of a search-language query that can be highlighted literally (operators and field prefixes dropped). */
export function highlightTerms(q: string): string {
  return q
    .replace(/\b[a-z_]+:/gi, ' ')
    .split(/\s+/)
    .map((w) => w.replace(/^[("'+-]+|[)"'*]+$/g, ''))
    .filter((w) => w && !/^(AND|OR|NOT|NEAR)$/.test(w))
    .join(' ');
}

const OWNER_BASIS: Record<string, string> = {
  export_owner: 'named as the account owner in the export',
  custodian: 'matches the evidence custodian',
  one_to_one_export: 'the exporting party of a one-to-one chat export',
};

interface Win {
  msgs: ChatMessage[];
  hasBefore: boolean;
  hasAfter: boolean;
  meta: MessagesPage | null;
  version: number;
}
const EMPTY: Win = { msgs: [], hasBefore: false, hasAfter: false, meta: null, version: 0 };

type Pending = { kind: 'top' } | { kind: 'center'; id: number } | { kind: 'keep'; prevHeight: number; prevTop: number } | null;

function mergeSorted(a: ChatMessage[], b: ChatMessage[]): ChatMessage[] {
  const seen = new Set<number>();
  const out: ChatMessage[] = [];
  for (const m of [...a, ...b]) { if (!seen.has(m.artifact_id)) { seen.add(m.artifact_id); out.push(m); } }
  const seq = (m: ChatMessage) => (m as ChatMessage & { seq?: number }).seq;
  if (out.every((m) => typeof seq(m) === 'number')) out.sort((x, y) => (seq(x) as number) - (seq(y) as number));
  return out;
}

function lineFor(m: ChatMessage): string {
  return `[${fmtDate(m.ts)}] ${m.direction === 'system' ? 'System' : m.sender || 'Unknown'}: ${m.text || ''}${m.attachments?.length ? ` [attachments: ${m.attachments.join(', ')}]` : ''}`;
}

export interface ChatViewProps {
  cid: string;
  /** Decoded conversation key ("<item_id>:<chat>"). */
  convKey: string;
  conv?: Conversation | null;
  around?: number | null;
  compact?: boolean;
  /** Compact mode: "Open full conversation" (optionally around a message). */
  onOpenFull?: (aid?: number) => void;
}

export function ChatView({ cid, convKey, conv, around, compact, onOpenFull }: ChatViewProps) {
  useTz();
  const nav = useNavigate();
  const notify = useNotify();
  const scroller = useRef<HTMLDivElement>(null);
  const topRef = useRef<HTMLDivElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const reqSeq = useRef(0);
  const pending = useRef<Pending>(null);

  const [win, setWin] = useState<Win>(EMPTY);
  const [loading, setLoading] = useState<'init' | 'before' | 'after' | null>('init');
  const [error, setError] = useState<string | null>(null);
  const [flashId, setFlashId] = useState<number | null>(null);
  const [focusId, setFocusId] = useState<number | null>(null);
  const [sel, setSel] = useState<{ a: number; b: number } | null>(null);
  const [picked, setPicked] = useState<Set<number>>(() => new Set());   // Ctrl/⌘+click: single messages added
  const [tagFilter, setTagFilter] = useState('');                         // '' | 'any' | tag id
  const [tagVer, setTagVer] = useState(0);
  const [tagDlg, setTagDlg] = useState<{ ids?: number[]; query?: ArtifactQuery; current?: ChatMessage['tags'][] } | null>(null);
  const [search, setSearch] = useState('');
  const dq = useDebounced(search.trim(), 300);
  const [hits, setHits] = useState<{ q: string; ids: number[]; error?: string } | null>(null);
  const [hitIdx, setHitIdx] = useState(-1);
  const winRef = useRef(win);
  winRef.current = win;

  const meta = win.meta;
  const ownerBasis = (meta as (MessagesPage & { owner_basis?: string }) | null)?.owner_basis ?? (conv as (Conversation & { owner_basis?: string }) | null | undefined)?.owner_basis;
  const owner = meta?.owner ?? conv?.owner ?? null;
  const sourceItemId = conv?.source_item_id ?? (meta as (MessagesPage & { source_item_id?: number }) | null)?.source_item_id ?? Number(convKey.split(':')[0]);
  const sourceName = conv?.source_name ?? (meta as (MessagesPage & { source_name?: string }) | null)?.source_name ?? '';
  const platform = conv?.platform ?? (meta as (MessagesPage & { platform?: string }) | null)?.platform ?? null;
  const title = (conv as (Conversation & { display_name?: string }) | null | undefined)?.display_name ?? conv?.chat ?? (meta as (MessagesPage & { display_name?: string }) | null)?.display_name ?? convKey.split(':').slice(1).join(':');

  // ------------------------------------------------------------------------------------------- loading
  const flash = useCallback((id: number) => {
    setFlashId(id);
    window.setTimeout(() => setFlashId((f) => (f === id ? null : f)), 1800);
  }, []);

  const loadWindow = useCallback(async (anchor?: number | null, q?: string) => {
    const my = ++reqSeq.current;
    setLoading('init');
    setError(null);
    try {
      const res = await xapi.messages(cid, convKey, anchor ? { around: anchor, page_size: PAGE, q: q || undefined } : { page: 1, page_size: PAGE });
      if (my !== reqSeq.current) return;
      pending.current = anchor ? { kind: 'center', id: anchor } : { kind: 'top' };
      setWin((w) => ({ msgs: res.items, hasBefore: !!res.has_more_before, hasAfter: !!res.has_more_after, meta: res, version: w.version + 1 }));
      setSel(null);
      setPicked(new Set());
      if (anchor) { setFocusId(anchor); flash(anchor); }
      else setFocusId(res.items[0]?.artifact_id ?? null);
    } catch (e) {
      if (my === reqSeq.current) setError((e as Error).message);
    } finally {
      if (my === reqSeq.current) setLoading(null);
    }
  }, [cid, convKey, flash]);

  const loadMore = useCallback(async (dir: 'before' | 'after') => {
    const w = winRef.current;
    if (loading || !w.msgs.length) return;
    if (dir === 'before' ? !w.hasBefore : !w.hasAfter) return;
    const my = reqSeq.current;
    setLoading(dir);
    try {
      const edge = dir === 'before' ? w.msgs[0].artifact_id : w.msgs[w.msgs.length - 1].artifact_id;
      const res = await xapi.messages(cid, convKey, { [dir]: edge, page_size: PAGE });
      if (my !== reqSeq.current) return;
      const el = scroller.current;
      if (dir === 'before' && el) pending.current = { kind: 'keep', prevHeight: el.scrollHeight, prevTop: el.scrollTop };
      setWin((cur) => ({
        ...cur,
        msgs: dir === 'before' ? mergeSorted(res.items, cur.msgs) : mergeSorted(cur.msgs, res.items),
        hasBefore: dir === 'before' ? !!res.has_more_before : cur.hasBefore,
        hasAfter: dir === 'after' ? !!res.has_more_after : cur.hasAfter,
        version: cur.version + 1,
      }));
    } catch (e) {
      notify('alert', 'Could not load more messages', (e as Error).message);
    } finally {
      if (my === reqSeq.current) setLoading(null);
    }
  }, [cid, convKey, loading, notify]);

  // (re)load when the conversation or the requested anchor changes
  useEffect(() => {
    setSearch('');
    setTagFilter('');
    setHits(null);
    setHitIdx(-1);
    setWin(EMPTY);
    void loadWindow(around ?? null);
  }, [cid, convKey, around]); // eslint-disable-line react-hooks/exhaustive-deps

  // scroll positioning after a window change
  useLayoutEffect(() => {
    const el = scroller.current;
    const p = pending.current;
    if (!el || !p) return;
    pending.current = null;
    if (p.kind === 'top') el.scrollTop = 0;
    else if (p.kind === 'keep') el.scrollTop = p.prevTop + (el.scrollHeight - p.prevHeight);
    else {
      const node = el.querySelector<HTMLElement>(`[data-aid="${p.id}"]`);
      if (node) {
        const top = node.offsetTop - el.clientHeight / 2 + node.offsetHeight / 2;
        el.scrollTop = Math.max(0, top);
      }
    }
  }, [win.version]);

  // infinite scroll in both directions
  useEffect(() => {
    const root = scroller.current;
    if (!root || typeof IntersectionObserver === 'undefined') return;
    const io = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        if (e.target === topRef.current) void loadMore('before');
        if (e.target === bottomRef.current) void loadMore('after');
      }
    }, { root, rootMargin: '240px 0px' });
    if (topRef.current) io.observe(topRef.current);
    if (bottomRef.current) io.observe(bottomRef.current);
    return () => io.disconnect();
  }, [loadMore, win.version]);

  const scrollToMsg = useCallback((id: number) => {
    const el = scroller.current;
    const node = el?.querySelector<HTMLElement>(`[data-aid="${id}"]`);
    if (!el || !node) return false;
    el.scrollTo({ top: Math.max(0, node.offsetTop - el.clientHeight / 2 + node.offsetHeight / 2), behavior: 'smooth' });
    return true;
  }, []);

  const jumpTo = useCallback((id: number, q?: string) => {
    if (winRef.current.msgs.some((m) => m.artifact_id === id) && scrollToMsg(id)) {
      setFocusId(id);
      flash(id);
      return;
    }
    void loadWindow(id, q);
  }, [flash, loadWindow, scrollToMsg]);

  // search in conversation: the filtered list (q without anchor) gives the ordered hit ids
  // (with a tag filter the same navigation steps through the tagged messages, combined with the search)
  const lastHitKey = useRef('');
  useEffect(() => {
    if (!dq && !tagFilter) { setHits(null); setHitIdx(-1); lastHitKey.current = ''; return; }
    let live = true;
    const hk = `${dq}\u0000${tagFilter}`;
    xapi.messages(cid, convKey, { q: dq || undefined, tag: tagFilter || undefined, page_size: 1000 })
      .then((res) => {
        if (!live) return;
        const ids = res.items.map((m) => m.artifact_id);
        setHits({ q: dq, ids, error: (res as MessagesPage & { query_error?: string }).query_error });
        if (lastHitKey.current === hk) { setHitIdx((i) => Math.min(i, ids.length - 1)); return; }   // refresh after a tag change: stay
        lastHitKey.current = hk;
        setHitIdx(ids.length ? 0 : -1);
        if (ids.length) jumpTo(ids[0], dq || undefined);
      })
      .catch((e) => { if (live) setHits({ q: dq, ids: [], error: (e as Error).message }); });
    return () => { live = false; };
  }, [cid, convKey, dq, tagFilter, tagVer]); // eslint-disable-line react-hooks/exhaustive-deps

  // after tagging: refresh the tags of the loaded messages in place (no reload, scroll position kept)
  const onTagsChanged = useCallback(() => {
    const ids = winRef.current.msgs.map((m) => m.artifact_id);
    setTagVer((v) => v + 1);
    if (!ids.length) return;
    void atApi.of(cid, ids).then((r) => {
      setWin((w) => ({ ...w, msgs: w.msgs.map((m) => (r.tags[String(m.artifact_id)] || m.tags ? { ...m, tags: r.tags[String(m.artifact_id)] } : m)) }));
    }).catch(() => {});
  }, [cid]);

  const hitSet = useMemo(() => new Set(hits?.ids ?? []), [hits]);
  const currentHit = hits && hitIdx >= 0 ? hits.ids[hitIdx] : null;
  const stepHit = (d: 1 | -1) => {
    if (!hits || !hits.ids.length) return;
    const i = (hitIdx + d + hits.ids.length) % hits.ids.length;
    setHitIdx(i);
    jumpTo(hits.ids[i], hits.q || undefined);
  };
  const hlq = hits ? highlightTerms(hits.q) : '';

  // ------------------------------------------------------------------------------------------- selection
  const idx = useMemo(() => new Map(win.msgs.map((m, i) => [m.artifact_id, i])), [win.msgs]);
  const range = useMemo(() => {
    if (!sel) return null;
    const ia = idx.get(sel.a), ib = idx.get(sel.b);
    if (ia === undefined || ib === undefined) return null;
    return [Math.min(ia, ib), Math.max(ia, ib)] as const;
  }, [sel, idx]);
  const selected = useMemo(() => (range || picked.size
    ? win.msgs.filter((m, i) => (range && i >= range[0] && i <= range[1]) || picked.has(m.artifact_id)) : []), [range, picked, win.msgs]);
  const selIds = useMemo(() => new Set(selected.map((m) => m.artifact_id)), [selected]);

  const clearSel = () => { setSel(null); setPicked(new Set()); };
  const togglePick = (id: number) => {
    if (selIds.has(id)) {   // remove one message: the range becomes individual picks
      const keep = selected.map((m) => m.artifact_id).filter((x) => x !== id);
      setSel(null);
      setPicked(new Set(keep));
    } else setPicked((p) => new Set(p).add(id));
    setFocusId(id);
  };
  const selectAt = (id: number, extend: boolean) => {
    if (extend && sel) setSel({ a: sel.a, b: id });
    else if (sel && sel.a === id && sel.b === id && !picked.size) setSel(null);
    else { setSel({ a: id, b: id }); setPicked(new Set()); }
    setFocusId(id);
  };
  const onMsgClick = (e: MouseEvent, id: number) => {
    const s = window.getSelection();
    if (s && !s.isCollapsed && (e.currentTarget as HTMLElement).contains(s.anchorNode)) return; // text selection, not a click
    if ((e.target as HTMLElement).closest?.('button, a, [role="button"]')) return;   // a control inside the bubble (star …)
    const onCheck = !!(e.target as HTMLElement).closest?.('.xa-msg__check');
    if (e.ctrlKey || e.metaKey || (onCheck && selected.length > 0)) togglePick(id);
    else selectAt(id, e.shiftKey);
  };
  const onListKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const msgs = win.msgs;
    if (!msgs.length) return;
    const cur = focusId != null ? idx.get(focusId) ?? 0 : 0;
    const move = (to: number) => {
      const t = Math.max(0, Math.min(msgs.length - 1, to));
      const id = msgs[t].artifact_id;
      setFocusId(id);
      if (e.shiftKey) setSel((s) => ({ a: s?.a ?? msgs[cur].artifact_id, b: id }));
      const node = scroller.current?.querySelector<HTMLElement>(`[data-aid="${id}"]`);
      node?.focus({ preventScroll: false });
      node?.scrollIntoView({ block: 'nearest' });
      if (t === 0) void loadMore('before');
      if (t === msgs.length - 1) void loadMore('after');
    };
    if (e.key === 'ArrowDown') move(cur + 1);
    else if (e.key === 'ArrowUp') move(cur - 1);
    else if (e.key === 'Home') move(0);
    else if (e.key === 'End') move(msgs.length - 1);
    else if (e.key === ' ' || e.key === 'Enter') { if (focusId != null) selectAt(focusId, e.shiftKey); }
    else if (e.key === 'Escape') { if (sel || picked.size) clearSel(); else return; }
    else if (e.key.toLowerCase() === 't' && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const tgt = selected.length ? selected : msgs.filter((m) => m.artifact_id === focusId);
      if (!tgt.length) return;
      setTagDlg({ ids: tgt.map((m) => m.artifact_id), current: tgt.map((m) => m.tags) });
    }
    else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'c' && selected.length && window.getSelection()?.isCollapsed) { void copySelected(); }
    else return;
    e.preventDefault();
  };

  const provenance = () => `Source: ${sourceName || `item ${sourceItemId}`} (item #${sourceItemId})${meta && (meta as MessagesPage & { vpath?: string }).vpath ? `, ${(meta as MessagesPage & { vpath?: string }).vpath}` : conv?.vpath ? `, ${conv.vpath}` : ''}`;
  const copySelected = async () => {
    const txt = [`${title} — ${platformInfo(platform).label}`, ...selected.map(lineFor), '', `${provenance()}; locators ${selected[0]?.locator ?? '?'} – ${selected[selected.length - 1]?.locator ?? '?'}`].join('\n');
    if (await copyText(txt)) notify('success', `Copied ${selected.length} ${selected.length === 1 ? 'message' : 'messages'}`);
  };
  const openSource = () => nav(analyseHref(cid, { item: sourceItemId }));
  const starIt = useStarRecords(cid);
  const starSel = async (ids: number[]) => {
    if (!ids.length) return;
    try {
      const r = await starIt(ids);
      notify('success', `Starred ${r.added} ${r.added === 1 ? 'message' : 'messages'} as key evidence`, r.already ? `${r.already} already starred` : undefined);
    } catch (e) {
      notify('alert', 'Could not mark key evidence', (e as Error).message);
    }
  };

  const menuFor = (target: EventTarget | null): MenuEntry[] => {
    const node = (target as HTMLElement | null)?.closest?.('[data-aid]') as HTMLElement | null;
    const id = node ? Number(node.dataset.aid) : null;
    const m = id != null ? win.msgs.find((x) => x.artifact_id === id) : undefined;
    const entries: MenuEntry[] = [];
    if (m) {
      entries.push(
        { id: 'copy', label: 'Copy text', onSelect: () => { void copyText(m.text || '').then((ok) => ok && notify('success', 'Message text copied')); } },
        { id: 'copy-line', label: 'Copy with sender and time', onSelect: () => { void copyText(lineFor(m)).then((ok) => ok && notify('success', 'Message copied')); } },
        { id: 'copy-loc', label: 'Copy locator', description: m.locator ? `${m.locator} · artifact #${m.artifact_id}` : `artifact #${m.artifact_id}`, onSelect: () => { void copyText(`${provenance()}; ${m.locator ?? ''}; artifact ${m.artifact_id}`).then((ok) => ok && notify('success', 'Locator copied')); } },
        { type: 'separator' },
        sel ? { id: 'extend', label: 'Extend selection to here', shortcut: 'Shift+Click', onSelect: () => selectAt(m.artifact_id, true) }
          : { id: 'select', label: 'Select message', shortcut: 'Click', onSelect: () => selectAt(m.artifact_id, false) },
      );
      if (compact && onOpenFull) entries.push({ id: 'full', label: 'Open full conversation here', onSelect: () => onOpenFull(m.artifact_id) });
    }
    if (selected.length) entries.push({ id: 'copy-sel', label: `Copy ${selected.length} selected ${selected.length === 1 ? 'message' : 'messages'}`, onSelect: () => { void copySelected(); } });
    if (m || selected.length) {
      const tgt = selected.length && (!m || selIds.has(m.artifact_id)) ? selected : m ? [m] : [];
      entries.push({ type: 'separator' }, {
        id: 'tag', label: tgt.length > 1 ? `Tag ${tgt.length} selected messages…` : 'Tag message…', shortcut: 'T',
        onSelect: () => setTagDlg({ ids: tgt.map((x) => x.artifact_id), current: tgt.map((x) => x.tags) }),
      }, {
        id: 'star', label: tgt.length > 1 ? `Star ${tgt.length} selected as key evidence` : 'Star as key evidence',
        onSelect: () => { void starSel(tgt.map((x) => x.artifact_id)); },
      });
    }
    if (hits && hits.ids.length && (hits.q || tagFilter)) {
      entries.push({ id: 'tag-hits', label: `Tag all ${fmtNum(hits.ids.length)} ${hits.q ? 'search matches' : 'filtered messages'}…`,
        onSelect: () => setTagDlg({ query: { conversation: convKey, q: hits.q || undefined, tag: tagFilter || undefined } }) });
    }
    entries.push({ type: 'separator' }, { id: 'source', label: 'Open source item', description: sourceName || undefined, onSelect: openSource });
    return entries;
  };

  // ---------------------------------------------------------------------------------------------- render
  const rows: ReactNode[] = [];
  let prevDay = '';
  let prev: ChatMessage | null = null;
  win.msgs.forEach((m) => {
    const dk = dayKey(m.ts);
    if (dk !== prevDay) {
      rows.push(<div key={`d-${dk}-${m.artifact_id}`} className="xa-daysep" role="presentation"><span>{fmtDayLong(m.ts)}</span></div>);
      prevDay = dk;
      prev = null;
    }
    const p = prev as ChatMessage | null;
    const first = !p || p.direction !== m.direction || p.sender !== m.sender || p.direction === 'system'
      || (m.ts && p.ts ? new Date(m.ts).getTime() - new Date(p.ts).getTime() > GROUP_GAP_MS : false);
    prev = m;
    const isSel = selIds.has(m.artifact_id);
    const mtags = m.tags;
    const common = {
      'data-aid': m.artifact_id,
      role: 'option',
      'aria-selected': isSel,
      tabIndex: focusId === m.artifact_id ? 0 : -1,
      onClick: (e: MouseEvent) => onMsgClick(e, m.artifact_id),
      onMouseDown: (e: MouseEvent) => { if (e.shiftKey) e.preventDefault(); }, // shift-click extends the selection, not the text selection
      onFocus: () => setFocusId(m.artifact_id),
    };
    const cls = cx('xa-msg', `xa-msg--${m.direction}`, first && 'is-first', isSel && 'is-selected',
      isSel && range && win.msgs[range[0]].artifact_id === m.artifact_id && 'is-sel-start',
      isSel && range && win.msgs[range[1]].artifact_id === m.artifact_id && 'is-sel-end',
      hitSet.has(m.artifact_id) && 'is-hit', currentHit === m.artifact_id && 'is-current-hit', flashId === m.artifact_id && 'is-flash',
      !!mtags?.length && 'is-tagged');
    if (m.direction === 'system') {
      rows.push(
        <div key={m.artifact_id} {...common} className={cls} aria-label={`System message, ${fmtDate(m.ts)}: ${m.text}`}>
          <span className="xa-msg__check" aria-hidden="true" />
          <span className="xa-sysmsg"><Highlight text={m.text || ''} q={hlq} /><span className="xa-sysmsg__time"> · {fmtTime(m.ts)}</span><RecordTagChips tags={mtags} /></span>
        </div>,
      );
      return;
    }
    const fwd = (m as ChatMessage & { forwarded_from?: string }).forwarded_from;
    rows.push(
      <div key={m.artifact_id} {...common} className={cls} aria-label={`${m.sender || 'Unknown'}, ${fmtDate(m.ts)}: ${m.text}${mtags?.length ? ` (tagged ${mtags.map((t) => t.name).join(', ')})` : ''}`}
        style={mtags?.length ? { ['--_tc' as string]: mtags[0].color || 'var(--ink-3)' } : undefined}>
        <span className="xa-msg__check" aria-hidden="true" />
        {m.direction === 'in' && (first ? <Avatar name={m.sender || '?'} size="sm" className="xa-msg__avatar" /> : <span className="xa-msg__avatar-gap" />)}
        <div className="xa-bubble">
          {first && <div className="xa-bubble__sender">{m.sender || 'Unknown sender'}</div>}
          {fwd && <div className="xa-bubble__fwd"><CornerUpRight size={12} aria-hidden="true" /> Forwarded from {fwd}</div>}
          {m.text ? <div className="xa-bubble__text"><Highlight text={m.text} q={hlq} /></div> : !m.attachments?.length ? <div className="xa-bubble__text ui-muted"><i>(no text)</i></div> : null}
          {!!m.attachments?.length && (
            <div className="xa-bubble__att">
              {m.attachments.map((a, i) => (
                <span key={i} className="xa-attchip" title={a}><Paperclip size={12} aria-hidden="true" /><span className="ui-ellipsis"><Highlight text={a} q={hlq} /></span></span>
              ))}
            </div>
          )}
          <RecordTagChips tags={mtags} />{/* key-evidence star slot (KE-2): after the message tags */}
          <div className="xa-bubble__meta ui-tnum"><StarButton cid={cid} kind="artifact" id={m.artifact_id} name={`message from ${m.sender || 'unknown sender'}`} tabIndex={focusId === m.artifact_id ? 0 : -1} /><time dateTime={m.ts || undefined} title={fmtDate(m.ts)}>{fmtTime(m.ts)}</time></div>
        </div>
      </div>,
    );
  });

  const focused = focusId != null ? win.msgs.find((m) => m.artifact_id === focusId) : undefined;
  const total = meta?.total ?? conv?.message_count ?? 0;
  const participants = conv?.participants ?? [];
  const basisText = ownerBasis ? OWNER_BASIS[ownerBasis] ?? ownerBasis : null;

  const header = compact ? (
    <div className="xa-chat__head xa-chat__head--compact">
      <PlatformIcon platform={platform} size={30} />
      <div className="xa-chat__titles">
        <div className="xa-chat__title ui-ellipsis">{title}</div>
        <div className="ui-small ui-muted ui-ellipsis">{platformInfo(platform).label} · {fmtNum(total)} messages{conv ? ` · ${fmtRange(conv.first_ts, conv.last_ts)}` : ''}</div>
      </div>
      {onOpenFull && <Button size="sm" variant="secondary" onClick={() => onOpenFull(focusId ?? around ?? undefined)}>Open full conversation</Button>}
    </div>
  ) : (
    <div className="xa-chat__head">
      <PlatformIcon platform={platform} size={44} />
      <div className="xa-chat__titles">
        <h2 className="xa-chat__title ui-ellipsis">{title}</h2>
        <div className="xa-chat__sub ui-small">
          <span>{platformInfo(platform).label}</span>
          <span>{fmtNum(total)} messages</span>
          {conv && <span>{fmtRange(conv.first_ts, conv.last_ts)}</span>}
          {conv?.custodian && <span>Custodian {conv.custodian}</span>}
        </div>
        {owner && (
          <div className="xa-chat__owner ui-small">
            <span className="xa-legend xa-legend--out" aria-hidden="true" />
            Outgoing = <b>{owner}</b>
            {basisText && (
              <Tooltip content={<span>Derived: the owner of this conversation is {basisText}. Messages from anyone else are shown as incoming.</span>}>
                <button type="button" className="xa-infobtn" aria-label={`Why ${owner} is the owner`}><Info size={13} /></button>
              </Tooltip>
            )}
            <span className="ui-muted">· {basisText ?? 'derived'}</span>
          </div>
        )}
      </div>
      {participants.length > 0 && <AvatarStack people={participants.map((n) => ({ name: n }))} max={4} label="Participants" />}
    </div>
  );

  return (
    <section className={cx('xa-chat', compact && 'xa-chat--compact')} aria-label={`Conversation ${title}`}>
      {header}
      {!compact && (
        <div className="xa-chat__search">
          <SearchField
            size="sm"
            variant="soft"
            value={search}
            onChange={setSearch}
            onSubmit={() => stepHit(1)}
            placeholder="Search in this conversation"
            label="Search in this conversation"
            onKeyDown={(e) => { if (e.key === 'Enter' && e.shiftKey) { e.preventDefault(); stepHit(-1); } }}
          />
          <span className="xa-chat__hitcount ui-small ui-tnum" aria-live="polite">
            {hits ? (hits.error ? <span className="xa-error-text">{hits.error}</span> : hits.ids.length ? `${hitIdx + 1} of ${hits.ids.length}${!hits.q && tagFilter ? ' tagged' : ''}` : hits.q ? 'No matches' : 'None tagged') : ''}
          </span>
          <IconButton label="Previous match (Shift+Enter)" glyph="up" size="sm" variant="outline" disabled={!hits?.ids.length} onClick={() => stepHit(-1)} />
          <IconButton label="Next match (Enter)" glyph="down" size="sm" variant="outline" disabled={!hits?.ids.length} onClick={() => stepHit(1)} />
          <RecordTagFilter cid={cid} value={tagFilter} onChange={setTagFilter} types={['chat.message']} label="Tagged messages" allLabel="Tags: all messages" />
        </div>
      )}

      <ContextMenu items={menuFor} aria-label="Message actions">
        <div className="xa-chat__screen">
          <div
            ref={scroller}
            className="xa-chat__scroll ui-scroll"
            role="listbox"
            aria-multiselectable="true"
            aria-label={`Messages in ${title}`}
            aria-busy={loading === 'init'}
            onKeyDown={onListKey}
          >
            <div ref={topRef} className="xa-chat__sentinel" aria-hidden="true" />
            {win.hasBefore && <div className="xa-chat__more" role="presentation">{loading === 'before' ? 'Loading earlier messages…' : 'Scroll up for earlier messages'}</div>}
            {!win.hasBefore && win.msgs.length > 0 && <div className="xa-chat__edge" role="presentation">Start of conversation</div>}
            {loading === 'init' && !win.msgs.length ? (
              <SkeletonGroup label="Loading messages" className="xa-chat__skel">
                {[60, 40, 70, 35, 55].map((w, i) => (
                  <div key={i} className={cx('xa-skelbubble', i % 2 ? 'is-out' : 'is-in')}><Skeleton variant="rect" width={`${w}%`} height={44} /></div>
                ))}
              </SkeletonGroup>
            ) : error ? (
              <EmptyState icon={<MessagesSquare size={22} />} title="Messages could not be loaded" description={error} actions={<Button size="sm" onClick={() => loadWindow(around ?? null)}>Retry</Button>} />
            ) : !win.msgs.length ? (
              <EmptyState icon={<MessagesSquare size={22} />} title="No messages" description="This conversation has no parsed messages." />
            ) : rows}
            {!win.hasAfter && win.msgs.length > 0 && <div className="xa-chat__edge" role="presentation">End of conversation</div>}
            {win.hasAfter && <div className="xa-chat__more" role="presentation">{loading === 'after' ? 'Loading later messages…' : 'Scroll down for later messages'}</div>}
            <div ref={bottomRef} className="xa-chat__sentinel" aria-hidden="true" />
          </div>

          {selected.length > 0 && (
            <div className="xa-selbar ui-surface-dark" role="toolbar" aria-label="Selected messages">
              <span className="xa-selbar__count ui-tnum">
                <b>{selected.length}</b> {selected.length === 1 ? 'message' : 'messages'} selected
                <span className="xa-selbar__range"> · {fmtTime(selected[0].ts)}{selected.length > 1 ? `–${fmtTime(selected[selected.length - 1].ts)}` : ''}</span>
              </span>
              <Button size="sm" variant="ghost" onClick={copySelected}>Copy</Button>
              <ArtifactTagButton cid={cid} ids={selected.map((m) => m.artifact_id)} current={selected.map((m) => m.tags)} variant="ghost" onApplied={onTagsChanged} />
              <Button size="sm" variant="ghost" leadingIcon={<Star size={14} />} onClick={() => { void starSel(selected.map((m) => m.artifact_id)); }}
                title="Mark the selected messages as key evidence" data-testid="record-star-button">Star</Button>
              <span className="xa-selbar__bm">
                <BookmarkButton
                  caseId={cid}
                  target={{ kind: 'excerpt', item_id: sourceItemId, excerpt: { type: 'chat', artifact_ids: selected.map((m) => m.artifact_id) } }}
                  defaultTitle={`${title}: ${selected.length} ${selected.length === 1 ? 'message' : 'messages'} (${fmtRange(selected[0].ts, selected[selected.length - 1].ts)})`}
                />
              </span>
              <IconButton label="Clear selection (Esc)" icon={<X size={15} />} size="sm" variant="ghost" onClick={clearSel} />
            </div>
          )}
        </div>
      </ContextMenu>

      {tagDlg && <ArtifactTagDialog cid={cid} ids={tagDlg.ids} query={tagDlg.query} current={tagDlg.current} onClose={() => setTagDlg(null)} onApplied={onTagsChanged} />}
      <footer className="xa-chat__prov ui-small" aria-label="Provenance">
        <FileText size={13} aria-hidden="true" />
        <span className="xa-chat__prov-src ui-ellipsis" title={conv?.vpath || sourceName}>
          <span className="ui-muted">Source </span>{sourceName || `item #${sourceItemId}`}
          <span className="ui-muted"> · item #{sourceItemId}</span>
          {conv?.vpath && !compact && <span className="ui-mono ui-muted"> · {conv.vpath}</span>}
        </span>
        {focused && (
          <Badge tone="neutral" variant="outline" size="sm" caps={false} className="ui-mono" title="Locator of the focused message inside the source item">
            {focused.locator ?? `artifact ${focused.artifact_id}`}
          </Badge>
        )}
        <span className="xa-chat__prov-tz ui-muted">{tzSuffix()}</span>
        <Button size="sm" variant="ghost" onClick={openSource}>Open source item</Button>
      </footer>
    </section>
  );
}
