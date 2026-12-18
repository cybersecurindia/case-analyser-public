// Result lists in the ref3 language: virtualised ListRows (10k+ rows) and a thumbnail grid for pictures.
import { useEffect, useMemo, useRef, type ReactNode } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { Copy, ImageOff, Paperclip } from 'lucide-react';
import { Avatar, Badge, Checkbox, ListRow, Skeleton, cx } from '../ui';
import type { ListRowWarning } from '../ui';
import type { ItemSummary } from '../api/types';
import { displayPath, fmtBytes, fmtDate, fmtNum } from '../lib/format';
import { markOnly } from '../lib/html';
import { FindingBadge, HashBadge } from '../features';
import { SigMarker } from '../features/images/recovery';
import { CategoryTile } from './CategoryIcon';
import { api } from '../api/client';
import { StarButton } from '../features/keyevidence';
import { useCaseId } from '../lib/hooks';
import './ResultsTable.css';

/** Additive backend fields (feature bundle 1) not yet in api/types.ts. */
export type HashHit = { set_name: string; category: string };
export type ItemRow = ItemSummary & { finding_count?: number; hash_hits?: HashHit[] };

// ---------------------------------------------------------------- status helpers
const STATUS: Record<string, { label: string; tone: 'warn' | 'alert' | 'neutral'; strip: string }> = {
  encrypted: { label: 'Encrypted', tone: 'warn', strip: 'Encrypted' },
  corrupt: { label: 'Damaged', tone: 'alert', strip: 'Damaged' },
  error: { label: 'Error', tone: 'alert', strip: 'Processing error' },
  limit: { label: 'Limit', tone: 'warn', strip: 'Expansion limit reached' },
  unsupported: { label: 'Unsupported', tone: 'neutral', strip: 'Unsupported format' },
};

/** Status badge for a non-OK item (null when the item processed normally). */
export function statusBadge(status: string | null | undefined, size: 'sm' | 'md' = 'sm'): ReactNode {
  if (!status || status === 'ok') return null;
  const s = STATUS[status] ?? { label: status, tone: 'neutral' as const };
  return <Badge tone={s.tone} variant="solid" size={size}>{s.label}</Badge>;
}

/** Row badge: processing status when not OK, otherwise the category. */
export function rowBadge(it: { status: string; category: string }): ReactNode {
  return statusBadge(it.status) ?? <Badge tone="neutral" variant="soft" size="sm">{it.category}</Badge>;
}

/** ⚠ footer strip text for problem items (encrypted / extension mismatch / damaged / limit / unsupported). */
export function itemWarning(it: { status: string; ext_mismatch?: boolean }, trailing?: ReactNode): ListRowWarning | undefined {
  const parts: string[] = [];
  const s = it.status && it.status !== 'ok' ? STATUS[it.status] : undefined;
  if (s) parts.push(s.strip);
  else if (it.status && it.status !== 'ok') parts.push(it.status);
  if (it.ext_mismatch) parts.push('Extension mismatch');
  if (!parts.length) return undefined;
  return { text: parts.join(' · '), tone: s?.tone === 'alert' ? 'alert' : 'warn', trailing };
}

/** "Mailbox › Inbox › 2024" — keeps the last segments, full path in the tooltip. */
export function pathCrumbs(vpath: string, keep = 4): string {
  const p = displayPath(vpath);
  const segs = p.split(/\/| ▸ /).filter(Boolean);
  segs.pop(); // the item itself
  if (!segs.length) return '/';
  const shown = segs.length > keep ? ['…', ...segs.slice(-keep)] : segs;
  return shown.join(' › ');
}

const recipients = (to: string[]) => (to.length ? `${to[0]}${to.length > 1 ? ` +${to.length - 1}` : ''}` : '—');

/** Inline markers after the badge: findings, hash-set hits, duplicate, attachments. */
export function RowMarkers({ it }: { it: ItemRow }) {
  const att = it.email?.attachment_count ?? 0;
  return (
    <span className="ax-markers">
      {!!it.finding_count && <FindingBadge count={it.finding_count} />}
      {!!it.hash_hits?.length && <HashBadge hits={it.hash_hits} />}
      <SigMarker status={it.sig_status} />
      {it.is_duplicate && <span className="ax-marker" title="Exact duplicate (another copy with the same SHA-256 exists)"><Copy size={13} aria-label="Duplicate" /></span>}
      {att > 0 && <span className="ax-marker" title={`${att} attachment${att === 1 ? '' : 's'}`}><Paperclip size={13} aria-hidden />{att}</span>}
    </span>
  );
}

export function TagDots({ tags }: { tags: ItemSummary['tags'] }) {
  if (!tags.length) return null;
  return (
    <span className="ax-tagdots">
      {tags.slice(0, 3).map((t) => <span key={t.id} className="ax-tagdot"><i style={{ background: t.color || 'var(--ink-3)' }} />{t.name}</span>)}
      {tags.length > 3 && <span className="ax-tagdot">+{tags.length - 3}</span>}
    </span>
  );
}

export interface ItemListRowProps {
  it: ItemRow;
  selected?: boolean;
  checked?: boolean;
  /** Render the checkbox (multi-select lists). */
  onCheck?: (id: number, shift: boolean) => void;
  showSnippet?: boolean;
  /** Show the parent path breadcrumb (off for File Tree children, which share a folder). */
  showPath?: boolean;
  dense?: boolean;
}

/** One item as a ref3 ListRow (presentational; the caller wraps it for selection / events). */
export function ItemListRow({ it, selected, checked, onCheck, showSnippet, showPath = true, dense = true }: ItemListRowProps) {
  const cid = useCaseId();
  const email = it.email;
  const title = email?.subject || it.name;
  const hits = it.hit_count;
  const metrics: ReactNode[] = [];
  if (hits != null) metrics.push(<><span className="ax-hitdot" aria-hidden />{fmtNum(hits)} hit{hits === 1 ? '' : 's'}</>);
  if (!it.is_dir) metrics.push(fmtBytes(it.size));
  const date = <span className="ax-rowdate" title={email?.sent_at ? 'Sent' : it.doc_time ? 'Document date' : 'Modified'}>{fmtDate(email?.sent_at ?? it.doc_time ?? it.mtime, { seconds: false, zone: false })}</span>;
  const container = (it.is_dir || it.is_container) && it.child_count > 0;
  const where = email
    ? <span className="ax-email-line"><b>{email.from_name || email.from || '—'}</b><span className="ax-arrow" aria-label="to">→</span>{recipients(email.to)}</span>
    : showPath
      ? <span title={displayPath(it.vpath)}>{pathCrumbs(it.vpath)}</span>
      : <span>{it.category}{container ? ` · ${fmtNum(it.child_count)} item${it.child_count === 1 ? '' : 's'}` : ''}{it.ext ? ` · .${it.ext}` : ''}</span>;
  const snippet = showSnippet && it.snippet ? <div className="ax-snip" dangerouslySetInnerHTML={markOnly(it.snippet)} /> : null;
  return (
    <ListRow
      dense={dense}
      selected={selected}
      className={cx('ax-irow ke-reveal', checked && 'is-checked')}
      leading={
        <span className={cx('ax-lead', (checked || !onCheck) && 'is-on', !onCheck && 'no-check')}>
          <CategoryTile category={it.category} size="sm" />
          {onCheck && (
            <span className="ax-check" onClick={(e) => { e.preventDefault(); e.stopPropagation(); onCheck(it.id, e.shiftKey); }}
              onMouseDown={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
              <Checkbox checked={!!checked} aria-label={`Select ${title}`} onChange={() => { /* handled on click (shift = range) */ }} />
            </span>
          )}
        </span>
      }
      title={<span title={title}>{title}</span>}
      badge={rowBadge(it)}
      adornment={<RowMarkers it={it} />}
      metrics={metrics}
      secondary={<><div className="ax-sec">{where}</div>{snippet}</>}
      tertiary={it.custodian ? <span className="ax-cust"><Avatar name={it.custodian} size={18} aria-hidden="true" />{it.custodian}</span> : <span className="ax-faint">No custodian</span>}
      status={<><StarButton cid={cid} kind="item" id={it.id} name={title} />{it.tags.length > 0 && <TagDots tags={it.tags} />}{date}</>}
      warning={itemWarning(it)}
    />
  );
}

// ---------------------------------------------------------------- virtual list
export interface ResultsTableProps {
  items: (ItemSummary | undefined)[];
  total: number;
  selected: number | null;
  checked: Set<number>;
  onSelect: (id: number, index: number) => void;
  onOpen: (it: ItemSummary) => void;
  onCheck: (id: number, shift: boolean) => void;
  onNeedRange?: (start: number, end: number) => void;
  onContextMenu?: (e: React.MouseEvent, it: ItemSummary, index: number) => void;
  showSnippet?: boolean;
  showPath?: boolean;
  'aria-label'?: string;
}

/** Virtualised ListRow results (dynamic row heights, random-access paging via onNeedRange). */
export default function ResultsTable(p: ResultsTableProps) {
  const ref = useRef<HTMLDivElement>(null);
  const items = p.items;
  const virt = useVirtualizer({
    count: p.total,
    getScrollElement: () => ref.current,
    estimateSize: () => (p.showSnippet ? 112 : 92),
    overscan: 8,
    getItemKey: (i) => items[i]?.id ?? `slot-${i}`,
  });
  const vitems = virt.getVirtualItems();
  const first = vitems[0]?.index ?? 0;
  const last = vitems[vitems.length - 1]?.index ?? 0;
  const { onNeedRange } = p;
  useEffect(() => { if (p.total) onNeedRange?.(first, last); }, [first, last, p.total, onNeedRange]);

  // keep the selected row visible (keyboard navigation, deep links)
  const selIndex = useMemo(() => items.findIndex((i) => i?.id === p.selected), [items, p.selected]);
  useEffect(() => { if (selIndex >= 0) virt.scrollToIndex(selIndex, { align: 'auto' }); }, [selIndex, virt]);

  return (
    <div ref={ref} className={cx('ax-vlist', p.checked.size > 0 && 'has-checked')} role="listbox" aria-multiselectable="true"
      aria-label={p['aria-label'] ?? 'Results'} aria-activedescendant={p.selected != null && selIndex >= 0 ? `ax-opt-${p.selected}` : undefined} tabIndex={0}>
      <div className="ax-vlist__inner" style={{ height: virt.getTotalSize() }}>
        {vitems.map((v) => {
          const it = items[v.index] as ItemRow | undefined;
          if (!it) {
            return (
              <div key={v.key} data-index={v.index} ref={virt.measureElement} className="ax-vslot is-loading" style={{ transform: `translateY(${v.start}px)` }} aria-hidden="true">
                <div className="ax-skelrow">
                  <Skeleton variant="rect" width={30} height={30} style={{ borderRadius: 10 }} />
                  <div className="ax-skelrow__lines"><Skeleton width={`${38 + ((v.index * 17) % 40)}%`} /><Skeleton width={`${24 + ((v.index * 11) % 30)}%`} /></div>
                </div>
              </div>
            );
          }
          const sel = it.id === p.selected;
          const on = p.checked.has(it.id);
          return (
            <div key={v.key} data-index={v.index} ref={virt.measureElement} id={`ax-opt-${it.id}`} role="option" aria-selected={sel}
              aria-checked={on} className={cx('ax-vslot res-row', sel && 'is-selected', on && 'is-checked')} style={{ transform: `translateY(${v.start}px)` }}
              onMouseDown={() => { if (document.activeElement !== ref.current) ref.current?.focus({ preventScroll: true }); }}
              onClick={() => p.onSelect(it.id, v.index)} onDoubleClick={() => p.onOpen(it)}
              onContextMenu={p.onContextMenu ? (e) => { if (it.id !== p.selected) p.onSelect(it.id, v.index); p.onContextMenu!(e, it, v.index); } : undefined}>
              <ItemListRow it={it} selected={sel} checked={on} onCheck={p.onCheck} showSnippet={p.showSnippet} showPath={p.showPath} />
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- thumbnail grid
/** Thumbnail grid for pictures (cards with the image, name, size; selected card lifts). */
export function ThumbGrid({ cid, items, selected, onSelect, onOpen, onNeedMore, onContextMenu, checked, onCheck }: {
  cid: string; items: (ItemSummary | undefined)[]; selected: number | null; onSelect: (id: number, idx: number) => void; onOpen: (it: ItemSummary) => void; onNeedMore?: () => void;
  onContextMenu?: (e: React.MouseEvent, it: ItemSummary, index: number) => void;
  checked?: Set<number>; onCheck?: (id: number, shift: boolean) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const loaded = items.filter(Boolean).length;
  // keep loading while the grid does not fill the viewport yet
  useEffect(() => {
    const el = ref.current;
    if (el && el.scrollHeight <= el.clientHeight + 40 && loaded < items.length) onNeedMore?.();
  }, [loaded, items.length, onNeedMore]);
  useEffect(() => { ref.current?.querySelector('.ax-thumb.is-selected')?.scrollIntoView({ block: 'nearest' }); }, [selected]);
  return (
    <div className={cx('ax-vlist ax-thumbs-scroll', checked?.size && 'has-checked')} ref={ref} role="listbox" aria-label="Thumbnails" aria-multiselectable="true" tabIndex={0}
      onScroll={(e) => { const el = e.currentTarget; if (el.scrollTop + el.clientHeight > el.scrollHeight - 400) onNeedMore?.(); }}>
      <div className="ax-thumbs">
        {items.map((it, i) => {
          if (!it) return null;
          const r = it as ItemRow;
          const on = !!checked?.has(it.id);
          return (
            <div key={it.id} id={`ax-opt-${it.id}`} role="option" aria-selected={it.id === selected} aria-checked={on}
              className={cx('ax-thumb res-row', it.id === selected && 'is-selected', on && 'is-checked')}
              onMouseDown={() => { if (document.activeElement !== ref.current) ref.current?.focus({ preventScroll: true }); }}
              onClick={() => onSelect(it.id, i)} onDoubleClick={() => onOpen(it)}
              onContextMenu={onContextMenu ? (e) => { if (it.id !== selected) onSelect(it.id, i); onContextMenu(e, it, i); } : undefined}>
              <div className="ax-thumb__img">
                {it.has_thumb ? <img loading="lazy" draggable={false} src={api.thumbUrl(cid, it.id)} alt="" /> : <span className="ax-thumb__none"><ImageOff size={22} aria-hidden /></span>}
                {onCheck && (
                  <span className="ax-thumb__check" onClick={(e) => { e.preventDefault(); e.stopPropagation(); onCheck(it.id, e.shiftKey); }} onDoubleClick={(e) => e.stopPropagation()}>
                    <Checkbox checked={on} aria-label={`Select ${it.name}`} onChange={() => { /* click handler */ }} />
                  </span>
                )}
                <span className="ax-thumb__marks"><RowMarkers it={r} /></span>
                <span className="ke-thumbstar ke-reveal"><StarButton cid={cid} kind="item" id={it.id} name={it.name} /></span>
              </div>
              <div className="ax-thumb__cap">
                <span className="ax-thumb__name" title={it.name}>{it.name}</span>
                <span className="ax-thumb__meta ui-tnum">{fmtBytes(it.size)}{statusBadge(it.status)}</span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
