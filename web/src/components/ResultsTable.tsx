import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { ArrowDown, ArrowUp, Copy, Lock, Paperclip, TriangleAlert } from 'lucide-react';
import type { ItemSummary, SortField } from '../api/types';
import { displayPath, fmtBytes, fmtDate, fmtNum, parentPath } from '../lib/format';
import { markOnly } from '../lib/html';
import { CategoryIcon } from './CategoryIcon';
import { TagChip } from './ui';
import { api } from '../api/client';

export interface Column {
  key: string;
  label: string;
  width: number;
  sort?: SortField;
  num?: boolean;
  render: (it: ItemSummary) => ReactNode;
}

function NameCell({ it, showSnippet }: { it: ItemSummary; showSnippet: boolean }) {
  return (
    <>
      <div className="namecell">
        <CategoryIcon category={it.category} size={12} />
        <span className="nm" title={it.name}>{it.name}</span>
        {it.status === 'encrypted' && <span className="flag" title="Encrypted"><Lock size={12} color="var(--warn)" /></span>}
        {(it.status === 'corrupt' || it.status === 'error') && <span className="flag" title={it.status}><TriangleAlert size={12} color="var(--bad)" /></span>}
        {it.ext_mismatch && <span className="badge warn" style={{ height: 16, fontSize: 10 }} title="Extension does not match content">ext≠</span>}
        {it.is_duplicate && <span className="flag" title="Duplicate"><Copy size={11} /></span>}
        {it.tags.map((t) => <TagChip key={t.id} name={t.name} color={t.color} />)}
      </div>
      {showSnippet && it.snippet && <div className="snip" dangerouslySetInnerHTML={markOnly(it.snippet)} />}
    </>
  );
}

const hits = (it: ItemSummary) => (it.hit_count != null ? fmtNum(it.hit_count) : '');
export function columnsFor(category: string | null, hasHits: boolean, hasQuery: boolean): Column[] {
  const name: Column = { key: 'name', label: 'Name', width: 320, sort: 'name', render: (it) => <NameCell it={it} showSnippet={hasQuery} /> };
  const hitCol: Column[] = hasHits ? [{ key: 'hits', label: 'Hits', width: 64, sort: 'hits', num: true, render: hits }] : [];
  if (category === 'Email') {
    return [
      { key: 'from', label: 'From', width: 190, render: (it) => <span className="ellipsis" title={it.email?.from || ''}>{it.email?.from_name || it.email?.from || '—'}</span> },
      { key: 'to', label: 'To', width: 190, render: (it) => <span className="ellipsis" title={it.email?.to.join(', ')}>{it.email?.to.join(', ') || '—'}</span> },
      { key: 'subject', label: 'Subject', width: 340, sort: 'name', render: (it) => (
        <>
          <div className="namecell"><span className="nm">{it.email?.subject || it.name}</span>{it.tags.map((t) => <TagChip key={t.id} name={t.name} color={t.color} />)}</div>
          {hasQuery && it.snippet && <div className="snip" dangerouslySetInnerHTML={markOnly(it.snippet)} />}
        </>
      ) },
      { key: 'sent', label: 'Sent (UTC)', width: 160, sort: 'doc_time', render: (it) => fmtDate(it.email?.sent_at ?? it.doc_time, { seconds: false, zone: false }) },
      { key: 'att', label: '📎', width: 48, num: true, render: (it) => (it.email?.attachment_count ? <span className="row" style={{ gap: 3 }}><Paperclip size={11} />{it.email.attachment_count}</span> : '') },
      ...hitCol,
      { key: 'size', label: 'Size', width: 80, sort: 'size', num: true, render: (it) => fmtBytes(it.size) },
    ];
  }
  return [
    name,
    { key: 'category', label: 'Category', width: 120, sort: 'category', render: (it) => it.category },
    { key: 'size', label: 'Size', width: 84, sort: 'size', num: true, render: (it) => fmtBytes(it.size) },
    { key: 'date', label: 'Date (UTC)', width: 150, sort: 'doc_time', render: (it) => <span title={it.doc_time ? 'Document date' : 'Modified'}>{fmtDate(it.doc_time || it.mtime, { seconds: false, zone: false })}</span> },
    ...hitCol,
    { key: 'custodian', label: 'Custodian', width: 120, render: (it) => it.custodian || '—' },
    { key: 'path', label: 'Path', width: 360, render: (it) => <span className="muted" title={displayPath(it.vpath)}>{parentPath(it.vpath)}</span> },
  ];
}

export interface ResultsTableProps {
  items: (ItemSummary | undefined)[];
  total: number;
  columns: Column[];
  columnsKey: string;
  selected: number | null;
  checked: Set<number>;
  onSelect: (id: number, index: number) => void;
  onOpen: (it: ItemSummary) => void;
  onCheck: (id: number, shift: boolean) => void;
  onCheckAll: (all: boolean) => void;
  sort?: { field: SortField; dir: 'asc' | 'desc' } | null;
  onSort?: (f: SortField) => void;
  onNeedRange?: (start: number, end: number) => void;
  onContextMenu?: (e: React.MouseEvent, it: ItemSummary, index: number) => void;
  rowHeight?: number;
}

export default function ResultsTable(p: ResultsTableProps) {
  const ref = useRef<HTMLDivElement>(null);
  const hasSnip = p.columns.some((c) => c.key === 'name' || c.key === 'subject') && p.items.some((i) => i?.snippet);
  const rowH = p.rowHeight ?? (hasSnip ? 50 : 32);
  const [widths, setWidths] = useState<Record<string, number>>(() => {
    try { return JSON.parse(localStorage.getItem(`ca.cols.${p.columnsKey}`) || '{}'); } catch { return {}; }
  });
  useEffect(() => { try { setWidths(JSON.parse(localStorage.getItem(`ca.cols.${p.columnsKey}`) || '{}')); } catch { setWidths({}); } }, [p.columnsKey]);
  const w = (c: Column) => widths[c.key] ?? c.width;

  const virt = useVirtualizer({ count: p.total, getScrollElement: () => ref.current, estimateSize: () => rowH, overscan: 12 });
  useEffect(() => { virt.measure(); }, [rowH, virt]);
  const vitems = virt.getVirtualItems();
  const first = vitems[0]?.index ?? 0;
  const last = vitems[vitems.length - 1]?.index ?? 0;
  const { onNeedRange } = p;
  useEffect(() => { if (p.total) onNeedRange?.(first, last); }, [first, last, p.total, onNeedRange]);

  // keep selected row visible
  const selIndex = useMemo(() => p.items.findIndex((i) => i?.id === p.selected), [p.items, p.selected]);
  useEffect(() => { if (selIndex >= 0) virt.scrollToIndex(selIndex, { align: 'auto' }); }, [selIndex, virt]);

  const startResize = (e: React.MouseEvent, c: Column) => {
    e.preventDefault(); e.stopPropagation();
    const x0 = e.clientX; const w0 = w(c);
    const move = (ev: MouseEvent) => setWidths((ws) => ({ ...ws, [c.key]: Math.max(48, w0 + ev.clientX - x0) }));
    const up = () => {
      window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up);
      setWidths((ws) => { localStorage.setItem(`ca.cols.${p.columnsKey}`, JSON.stringify(ws)); return ws; });
    };
    window.addEventListener('mousemove', move); window.addEventListener('mouseup', up);
  };
  const loaded = p.items.filter(Boolean) as ItemSummary[];
  const allChecked = loaded.length > 0 && loaded.every((i) => p.checked.has(i.id));
  const totalW = 36 + p.columns.reduce((s, c) => s + w(c), 0);

  return (
    <div className="vt" ref={ref} role="grid" aria-rowcount={p.total}>
      <div className="vt-head" style={{ width: totalW }}>
        <div className="vt-th" style={{ width: 36, justifyContent: 'center', cursor: 'default' }}>
          <input type="checkbox" aria-label="Select all loaded" checked={allChecked} onChange={(e) => p.onCheckAll(e.target.checked)} />
        </div>
        {p.columns.map((c) => {
          const sorted = p.sort && c.sort && p.sort.field === c.sort;
          return (
            <div key={c.key} className={`vt-th ${sorted ? 'sorted' : ''}`} style={{ width: w(c), justifyContent: c.num ? 'flex-end' : undefined }}
              onClick={() => c.sort && p.onSort?.(c.sort)} title={c.sort ? 'Sort' : undefined}>
              {c.label}{sorted && (p.sort!.dir === 'asc' ? <ArrowUp size={11} /> : <ArrowDown size={11} />)}
              <span className="rz" onMouseDown={(e) => startResize(e, c)} onClick={(e) => e.stopPropagation()} />
            </div>
          );
        })}
      </div>
      <div style={{ height: virt.getTotalSize(), position: 'relative', width: totalW }}>
        {vitems.map((v) => {
          const it = p.items[v.index];
          if (!it) {
            return <div key={v.key} className="vt-row" style={{ top: v.start, height: rowH, width: totalW }}><div className="vt-td" style={{ width: totalW, padding: '8px 12px' }}><div className="skeleton" style={{ height: 12, width: `${40 + ((v.index * 17) % 40)}%` }} /></div></div>;
          }
          const sel = it.id === p.selected;
          return (
            <div key={v.key} role="row" aria-selected={sel} className={`vt-row ${sel ? 'sel focus' : ''} ${p.checked.has(it.id) ? 'checked' : ''}`}
              style={{ top: v.start, height: rowH, width: totalW }}
              onClick={() => p.onSelect(it.id, v.index)} onDoubleClick={() => p.onOpen(it)}
              onContextMenu={p.onContextMenu ? (e) => { if (it.id !== p.selected) p.onSelect(it.id, v.index); p.onContextMenu!(e, it, v.index); } : undefined}>
              <div className="vt-td" style={{ width: 36, alignItems: 'center' }} onClick={(e) => e.stopPropagation()}>
                <input type="checkbox" aria-label={`Select ${it.name}`} checked={p.checked.has(it.id)} onChange={(e) => p.onCheck(it.id, (e.nativeEvent as MouseEvent).shiftKey)} />
              </div>
              {p.columns.map((c) => <div key={c.key} className={`vt-td ${c.num ? 'num' : ''}`} style={{ width: w(c) }}>{c.render(it)}</div>)}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** Thumbnail grid for pictures. */
export function ThumbGrid({ cid, items, selected, onSelect, onOpen, onNeedMore, onContextMenu }: {
  cid: string; items: (ItemSummary | undefined)[]; selected: number | null; onSelect: (id: number, idx: number) => void; onOpen: (it: ItemSummary) => void; onNeedMore?: () => void;
  onContextMenu?: (e: React.MouseEvent, it: ItemSummary, index: number) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  return (
    <div className="vt" ref={ref} onScroll={(e) => { const el = e.currentTarget; if (el.scrollTop + el.clientHeight > el.scrollHeight - 300) onNeedMore?.(); }}>
      <div className="grid-view">
        {items.map((it, i) => it && (
          <div key={it.id} className={`thumb-card ${it.id === selected ? 'sel' : ''}`} onClick={() => onSelect(it.id, i)} onDoubleClick={() => onOpen(it)}
            onContextMenu={onContextMenu ? (e) => { if (it.id !== selected) onSelect(it.id, i); onContextMenu(e, it, i); } : undefined}>
            <div className="im">{it.has_thumb ? <img loading="lazy" draggable={false} src={api.thumbUrl(cid, it.id)} alt="" /> : <CategoryIcon category={it.category} size={28} boxed={false} />}</div>
            <div className="cap"><span className="ellipsis grow" title={it.name}>{it.name}</span><span className="faint tiny">{fmtBytes(it.size)}</span></div>
          </div>
        ))}
      </div>
    </div>
  );
}
