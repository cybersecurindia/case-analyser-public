// Item detail as a floating ref3 card: header (tile, name, breadcrumb, ⋯ / pop-out / close), facts + markers,
// actions (Bookmark first), pill tabs. Text selections and hex ranges can be bookmarked as excerpts.
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  AppWindow, Copy, CornerUpLeft, Download, FileSearch, Folder, FolderOpen, FolderTree, Lock, Paperclip, Save, Users, X,
  MessagesSquare, GitBranch, Mail,
} from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { api } from '../api/client';
import type { ItemDetail, ItemSummary, SearchFilters } from '../api/types';
import { displayPath, fmtBytes, fmtDate, fmtNum, useTzDisplay } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import {
  Badge, Button, Chip, EmptyState, IconButton, MenuButton, PillTabs, Skeleton, SkeletonGroup, cx,
} from '../ui';
import type { MenuEntry, PillTab } from '../ui';
import { BookmarkButton, ConversationPanel, FindSimilarButton, FindingBadge, HashBadge, ItemFindingsPanel, ThreadPanel } from '../features';
import type { BookmarkTarget } from '../features';
import { CategoryIcon, CategoryTile } from './CategoryIcon';
import TagPicker from './TagPicker';
import { ShortcutStrip } from '../features/tagkeys';
import { statusBadge, type HashHit } from './ResultsTable';
import { DeepItemBadge } from '../features/speed';
import { useToast } from './ui';
import { copyText } from '../lib/clipboard';
import { useDesktop } from '../lib/desktop';
import { saveNativeAs } from '../lib/files';
import { copyItem, openItemWindow, useEntityMenu, useItemMenu } from '../examine/itemMenu';
import { useContextMenu } from './Menu';
import { NativeViewer } from '../features/viewer';
import { FileSystemTab, SignatureValue, useEvidenceImage, useItemFs } from '../features/images';
import { TimeBasisMark } from '../features/tz';
import { TranslationPanel, TranslateTabIcon } from '../features/translate';
import { TranscriptPanel, mediaKind } from '../features/transcripts';
import { HexRowBytes, HexTemplatePanel, type HexHighlight } from '../features/hextemplates';
import { StarButton } from '../features/keyevidence';
import { AppFinderItemNote, looksSqlite } from '../features/appfinder/widgets';
import { ThreatItemSection } from '../features/threat/ItemSection';
import './DetailPane.css';

type Tab = 'preview' | 'text' | 'hex' | 'meta' | 'fs' | 'family' | 'entities' | 'hits' | 'findings' | 'thread' | 'conversation' | 'translation' | 'transcript';
type Detail = ItemDetail & { finding_count?: number; hash_hits?: HashHit[] };

export interface DetailPaneProps {
  itemId: number | null;
  q?: string;
  onSelect: (id: number) => void;                 // select another item (keeps context)
  onOpenContainer: (id: number) => void;         // browse children of container/folder
  onFilter?: (f: SearchFilters, q?: string) => void;  // apply a filter in Analyse
  popout?: boolean;                               // rendered in its own window
  onClose?: () => void;                           // clear the selection (shows the close button)
}

const isImage = (d: ItemDetail) => d.category === 'Picture' || (d.mime || '').startsWith('image/');

function ErrorNote({ error }: { error: unknown }) {
  return <EmptyState size="sm" icon={<X />} title="Could not load" description={(error as Error)?.message || String(error)} />;
}
function Loading({ n = 10 }: { n?: number }) {
  return <SkeletonGroup className="ax-dp__loading">{Array.from({ length: n }, (_, i) => <Skeleton key={i} width={`${55 + ((i * 23) % 40)}%`} />)}</SkeletonGroup>;
}

// ---------------- text with highlights + selection → excerpt bookmark ----------------
/** Map a DOM point inside the text view back to a UTF-16 offset in the original text (each part carries data-o). */
function toOffset(pre: HTMLElement, node: Node, offset: number, total: number): number | null {
  if (node === pre) {
    const kids = pre.childNodes;
    if (offset >= kids.length) return total;
    const el = kids[offset] as HTMLElement;
    return el?.dataset?.o != null ? Number(el.dataset.o) : null;
  }
  const host = node.nodeType === Node.TEXT_NODE ? node.parentElement : (node as HTMLElement);
  const el = host?.closest<HTMLElement>('[data-o]');
  if (!el || !pre.contains(el)) return null;
  const base = Number(el.dataset.o);
  if (node.nodeType === Node.TEXT_NODE) return base + offset;
  return offset === 0 ? base : base + (el.textContent?.length ?? 0);
}

interface TextSel { start: number; end: number; x: number; y: number; below: boolean }

function HighlightedText({ cid, id, q, bookmarkable = true }: { cid: string; id: number; q?: string; bookmarkable?: boolean }) {
  const { data, isLoading, error } = useQuery({ queryKey: qk.sub(cid, 'item', id, 'text', q || ''), queryFn: () => api.text(cid, id, q || undefined) });
  const rootRef = useRef<HTMLDivElement>(null);
  const preRef = useRef<HTMLPreElement>(null);
  const [cur, setCur] = useState(0);
  const [sel, setSel] = useState<TextSel | null>(null);
  const parts = useMemo(() => {
    if (!data) return [];
    const out: { s: string; m: boolean; o: number }[] = [];
    let pos = 0;
    for (const [a, b] of data.highlights || []) {
      if (a < pos || b <= a) continue;
      if (a > pos) out.push({ s: data.text.slice(pos, a), m: false, o: pos });
      out.push({ s: data.text.slice(a, b), m: true, o: a });
      pos = b;
    }
    if (pos < data.text.length) out.push({ s: data.text.slice(pos), m: false, o: pos });
    return out;
  }, [data]);
  const nHits = parts.filter((p) => p.m).length;
  useEffect(() => { setCur(0); setSel(null); }, [data]);
  useEffect(() => {
    const marks = preRef.current?.querySelectorAll('mark');
    if (!marks?.length) return;
    marks.forEach((m, i) => m.classList.toggle('is-current', i === cur));
    marks[cur]?.scrollIntoView({ block: 'center' });
  }, [cur, parts]);

  const capture = () => {
    const pre = preRef.current; const root = rootRef.current;
    const s = window.getSelection();
    if (!pre || !root || !data || !s || s.rangeCount === 0 || s.isCollapsed) { setSel(null); return; }
    const r = s.getRangeAt(0);
    if (!pre.contains(r.startContainer) || !pre.contains(r.endContainer)) { setSel(null); return; }
    const a = toOffset(pre, r.startContainer, r.startOffset, data.text.length);
    const b = toOffset(pre, r.endContainer, r.endOffset, data.text.length);
    if (a == null || b == null || b <= a) { setSel(null); return; }
    const rect = r.getBoundingClientRect(); const rr = root.getBoundingClientRect();
    const top = rect.top - rr.top;
    setSel({ start: a, end: b, x: Math.max(8, Math.min(rr.width - 8, rect.left - rr.left + rect.width / 2)), y: top < 70 ? rect.bottom - rr.top + 8 : top - 8, below: top < 70 });
  };
  const target = useMemo<BookmarkTarget | null>(() => (sel ? { kind: 'excerpt', item_id: id, excerpt: { type: 'text', start: sel.start, end: sel.end } } : null), [sel?.start, sel?.end, id]); // eslint-disable-line react-hooks/exhaustive-deps
  const toast = useToast();

  if (isLoading) return <Loading n={12} />;
  if (error) return <ErrorNote error={error} />;
  if (!data?.text) return <EmptyState size="sm" icon={<FileSearch />} title="No extracted text" description="This item has no searchable text. Try the Hex or Metadata tabs." />;
  const excerpt = sel ? data.text.slice(sel.start, sel.end) : '';
  return (
    <div className="ax-text" ref={rootRef}>
      <div className="ax-dp__toolbar">
        {nHits > 0 ? (
          <>
            <span className="ui-tnum"><b>{fmtNum(nHits)}</b> hit{nHits === 1 ? '' : 's'}</span>
            <IconButton glyph="prev" size="sm" variant="ghost" label="Previous hit" onClick={() => setCur((c) => (c - 1 + nHits) % nHits)} />
            <span className="ax-muted ui-tnum">{cur + 1} / {nHits}</span>
            <IconButton glyph="next" size="sm" variant="ghost" label="Next hit" onClick={() => setCur((c) => (c + 1) % nHits)} />
          </>
        ) : <span className="ax-muted">{bookmarkable ? 'Select text to bookmark an excerpt' : 'Extracted text'}</span>}
        <span className="ax-muted ax-push ui-tnum">{fmtNum(data.length)} chars{data.truncated ? ' · truncated at 2 MB' : ''}</span>
      </div>
      <pre ref={preRef} className="ax-textview" onMouseDown={() => setSel(null)} onMouseUp={bookmarkable ? capture : undefined}
        onKeyUp={bookmarkable ? (e) => { if (e.shiftKey) capture(); } : undefined}>
        {parts.map((p) => (p.m ? <mark key={p.o} data-o={p.o}>{p.s}</mark> : <span key={p.o} data-o={p.o}>{p.s}</span>))}
      </pre>
      {sel && target && (
        <div className={cx('ax-selpop', sel.below && 'is-below')} style={{ left: sel.x, top: sel.y }} role="toolbar" aria-label="Selected text"
          onMouseDown={(e) => e.preventDefault()}>
          <span className="ax-selpop__info ui-tnum">{fmtNum(sel.end - sel.start)} chars · {sel.start}–{sel.end}</span>
          <BookmarkButton caseId={cid} target={target} defaultTitle={excerpt.replace(/\s+/g, ' ').trim().slice(0, 80)} compact />
          <IconButton size="sm" variant="ghost" label="Copy selection" icon={<Copy size={15} />} onClick={async () => { if (await copyText(excerpt)) toast('info', 'Selection copied'); }} />
          <IconButton size="sm" variant="ghost" glyph="close" label="Dismiss" onClick={() => { setSel(null); window.getSelection()?.removeAllRanges(); }} />
        </div>
      )}
    </div>
  );
}

// ---------------- hex (select rows → hex excerpt bookmark) ----------------
const MAX_HEX_EXCERPT = 1024 * 1024;
function HexView({ cid, id }: { cid: string; id: number }) {
  const [offset, setOffset] = useState(0);
  const LEN = 4096;
  const { data, isLoading, error } = useQuery({ queryKey: qk.sub(cid, 'item', id, 'hex', offset), queryFn: () => api.hex(cid, id, offset, LEN), placeholderData: (p) => p });
  const [range, setRange] = useState<{ a: number; b: number } | null>(null); // global row indexes (16 bytes each)
  const drag = useRef<number | null>(null);
  const [tplOpen, setTplOpen] = useState(false); // data-structure template panel (features/hextemplates)
  const [tplHl, setTplHl] = useState<HexHighlight | null>(null);
  useEffect(() => { setRange(null); setOffset(0); setTplHl(null); }, [id]);
  useEffect(() => { if (tplHl && (tplHl.start < offset || tplHl.start >= offset + LEN)) setOffset(Math.floor(tplHl.start / LEN) * LEN); }, [tplHl]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const up = () => { drag.current = null; }; window.addEventListener('mouseup', up); return () => window.removeEventListener('mouseup', up); }, []);
  const rows = useMemo(() => {
    if (!data) return [];
    const bin = atob(data.data_b64 || '');
    const out: { row: number; off: string; hex: string; asc: string; bytes: number[] }[] = [];
    for (let i = 0; i < bin.length; i += 16) {
      const chunk = bin.slice(i, i + 16);
      const hex = Array.from(chunk, (c) => c.charCodeAt(0).toString(16).padStart(2, '0'));
      out.push({
        row: (data.offset + i) / 16,
        off: (data.offset + i).toString(16).padStart(8, '0'),
        hex: (hex.slice(0, 8).join(' ') + '  ' + hex.slice(8).join(' ')).padEnd(49, ' '),
        asc: Array.from(chunk, (c) => { const n = c.charCodeAt(0); return n >= 32 && n < 127 ? c : '.'; }).join(''),
        bytes: Array.from(chunk, (c) => c.charCodeAt(0)),
      });
    }
    return out;
  }, [data]);
  if (isLoading && !data) return <Loading n={16} />;
  if (error) return <ErrorNote error={error} />;
  if (!data) return null;
  const pages = Math.max(1, Math.ceil(data.total / LEN));
  const page = Math.floor(offset / LEN) + 1;
  const lo = range ? Math.min(range.a, range.b) : 0;
  const hi = range ? Math.max(range.a, range.b) : 0;
  const selStart = lo * 16;
  const selLen = range ? Math.min(MAX_HEX_EXCERPT, Math.min(data.total, (hi + 1) * 16) - selStart) : 0;
  const hexTarget: BookmarkTarget | null = range && selLen > 0 ? { kind: 'excerpt', item_id: id, excerpt: { type: 'hex', offset: selStart, length: selLen } } : null;
  const pick = (row: number, shift: boolean) => setRange((r) => (shift && r ? { a: r.a, b: row } : { a: row, b: row }));
  return (
    <div className="ax-hex">
      <div className="ax-dp__toolbar">
        <Button size="sm" variant="ghost" disabled={offset === 0} onClick={() => setOffset(0)}>First</Button>
        <IconButton glyph="prev" size="sm" variant="ghost" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LEN))} label="Previous page" />
        <span className="ui-tnum">Page {page} / {pages}</span>
        <IconButton glyph="next" size="sm" variant="ghost" disabled={page >= pages} onClick={() => setOffset(offset + LEN)} label="Next page" />
        <span className="ax-muted ax-push ui-tnum">{fmtNum(data.total)} bytes</span>
        <Button size="sm" variant={tplOpen ? 'secondary' : 'ghost'} aria-pressed={tplOpen} onClick={() => { setTplOpen(!tplOpen); setTplHl(null); }}>Templates</Button>
      </div>
      {tplOpen && <HexTemplatePanel cid={cid} itemId={id} defaultOffset={range ? selStart : offset} onHighlight={setTplHl} onClose={() => setTplOpen(false)} />}
      {range && hexTarget ? (
        <div className="ax-hexsel" role="status">
          <span className="ui-tnum"><b>0x{selStart.toString(16).padStart(8, '0')}</b> – 0x{(selStart + selLen - 1).toString(16).padStart(8, '0')} · {fmtNum(selLen)} bytes{selLen >= MAX_HEX_EXCERPT ? ' (1 MiB max)' : ''}</span>
          <span className="ax-push" />
          <BookmarkButton caseId={cid} target={hexTarget} defaultTitle={`Bytes 0x${selStart.toString(16)}–0x${(selStart + selLen - 1).toString(16)}`} compact />
          <IconButton size="sm" variant="ghost" glyph="close" label="Clear byte selection" onClick={() => setRange(null)} />
        </div>
      ) : data.total > 0 && <div className="ax-hexhint">Click a row to select bytes · Shift+click or drag to extend · bookmark the range as an excerpt</div>}
      {data.total === 0 ? <div className="ax-muted ax-pad">Empty file.</div> : (
        <div className="ax-hexview" role="grid" aria-label="Hex dump" aria-multiselectable="true">
          {rows.map((r) => (
            <div key={r.off} role="row" aria-selected={!!range && r.row >= lo && r.row <= hi} className={cx('ax-hexrow', range && r.row >= lo && r.row <= hi && 'is-sel')}
              onMouseDown={(e) => { if (e.button !== 0) return; e.preventDefault(); drag.current = e.shiftKey && range ? range.a : r.row; pick(r.row, e.shiftKey); }}
              onMouseEnter={() => { if (drag.current != null) setRange({ a: drag.current, b: r.row }); }}>
              <span className="ax-hexrow__off">{r.off}</span>
              {tplHl && tplHl.start < r.row * 16 + 16 && tplHl.start + tplHl.len > r.row * 16
                ? <HexRowBytes bytes={r.bytes} base={r.row * 16} hl={tplHl} />
                : <><span>{r.hex}</span><span className="ax-hexrow__asc">{r.asc}</span></>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ---------------- preview (native viewer: src/features/viewer) ----------------
function Preview({ cid, d, q, onSelect }: { cid: string; d: ItemDetail; q?: string; onSelect: (id: number) => void }) {
  if (d.is_dir) return <EmptyState size="sm" icon={<Folder />} title="Folder" description={`${fmtNum(d.child_count)} children. Use “Open” to browse its contents.`} />;
  if (d.status === 'encrypted' && !d.is_container) {
    return <EmptyState variant="card" size="sm" icon={<Lock />} title="Encrypted — preview unavailable"
      description={`${d.status_detail || 'This item is encrypted and could not be opened.'} Add the password to the evidence options in Case Processor and re-ingest to expand it.`} />;
  }
  return <NativeViewer key={d.id} caseId={cid} item={d} q={q} onOpenItem={onSelect} />;
}

// ---------------- metadata ----------------
function flatten(obj: unknown, prefix = '', out: [string, string][] = []): [string, string][] {
  if (obj === null || obj === undefined) return out;
  if (typeof obj !== 'object') { out.push([prefix, String(obj)]); return out; }
  if (Array.isArray(obj)) {
    if (obj.every((x) => typeof x !== 'object')) out.push([prefix, obj.join(', ')]);
    else obj.forEach((v, i) => flatten(v, `${prefix}[${i}]`, out));
    return out;
  }
  for (const [k, v] of Object.entries(obj as Record<string, unknown>)) flatten(v, prefix ? `${prefix}.${k}` : k, out);
  return out;
}
function Hash({ v, label = 'Hash' }: { v: string | null; label?: string }) {
  const toast = useToast();
  const ctx = useContextMenu();
  if (!v) return <span className="ax-muted">—</span>;
  return (
    <button type="button" className="ax-hash" title="Click to copy" onContextMenu={(e) => ctx(e, [copyItem(`Copy ${label}`, () => v)])}
      onClick={async () => { if (await copyText(v)) toast('info', `${label} copied`); }}>
      <span>{v}</span><Copy size={12} aria-hidden />
    </button>
  );
}
function KV({ rows, mono }: { rows: [ReactNode, ReactNode][]; mono?: boolean }) {
  return <dl className={cx('ax-kv', mono && 'is-mono')}>{rows.map(([k, v], i) => <div key={i}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>;
}
function Section({ title, extra, children }: { title: ReactNode; extra?: ReactNode; children: ReactNode }) {
  return (
    <section className="ax-sect">
      <header className="ax-sect__h"><span className="ui-micro">{title}</span>{extra}</header>
      {children}
    </section>
  );
}
function Metadata({ d, cid }: { d: Detail; cid?: string }) {
  useTzDisplay();
  const rows: [ReactNode, ReactNode][] = [
    ['Item ID', <span className="ui-tnum">{d.id}</span>], ['Name', d.name], ['Virtual path', <span className="ui-mono ax-break">{d.vpath}</span>], ['Category', d.category], ['MIME', d.mime || '—'],
    ['Extension', <>{d.ext || '—'}{d.ext_mismatch && <> <Badge tone="warn" variant="soft" size="sm">extension mismatch</Badge></>}</>],
    ...(!d.is_dir && cid ? [['Signature', <SignatureValue key="sig" cid={cid} itemId={d.id} />] as [string, JSX.Element]] : []),
    ['Size', d.size != null ? `${fmtBytes(d.size)} (${fmtNum(d.size)} bytes)` : '—'],
    ['Document date', <>{fmtDate(d.doc_time)}{d.doc_time && <TimeBasisMark info={d.meta} />}</>], ['Modified', fmtDate(d.mtime)], ['Created', fmtDate(d.ctime)], ['Accessed', fmtDate(d.atime)],
    ['Custodian', d.custodian || '—'], ['Evidence', `#${d.evidence_id}`],
    ['Status', <span className="ax-inline">{statusBadge(d.status) ?? <Badge tone="success" variant="soft" size="sm">OK</Badge>}{d.status_detail && <span className="ax-muted"> {d.status_detail}</span>}</span>],
    ['Archive depth', d.archive_depth], ['Duplicate', d.is_duplicate ? 'Yes (another copy exists)' : 'No'], ['Stored in case', d.stored ? 'Yes (self-contained)' : 'No (index only)'],
    ['Language', d.lang || '—'], ['Text length', fmtNum(d.text_len)], ['Artifacts', fmtNum(d.artifact_count)],
    ['MD5', <Hash v={d.md5} label="MD5" />], ['SHA-1', <Hash v={d.sha1} label="SHA-1" />], ['SHA-256', <Hash v={d.sha256} label="SHA-256" />],
  ];
  if (d.hash_hits?.length) rows.push(['Hash sets', <span className="ax-inline"><HashBadge hits={d.hash_hits} />{d.hash_hits.map((h) => `${h.set_name} (${h.category.replace('_', ' ')})`).join(', ')}</span>]);
  const m = (d.meta || {}) as Record<string, unknown>;
  const ocr = m.ocr as { engine?: string; engine_version?: string; langs?: string; pages_ocr?: number; avg_confidence?: number; secs?: number; source?: string; timeouts?: number; pages_skipped?: number } | undefined;
  if (ocr) {
    rows.push(['OCR', <span className="ax-inline ax-wrap">
      <Badge tone="info" variant="soft" size="sm">OCR</Badge> {ocr.pages_ocr ?? 0} page{ocr.pages_ocr === 1 ? '' : 's'} via {ocr.engine} {ocr.engine_version}
      {ocr.langs && <span className="ax-muted"> · {ocr.langs}</span>}
      {ocr.avg_confidence != null && <span className="ax-muted"> · confidence {ocr.avg_confidence}%</span>}
      {ocr.secs != null && <span className="ax-muted"> · {ocr.secs}s</span>}
      {!!ocr.timeouts && <Badge tone="warn" variant="soft" size="sm">{ocr.timeouts} page timeout(s)</Badge>}
      {!!ocr.pages_skipped && <Badge tone="warn" variant="soft" size="sm">{ocr.pages_skipped} page(s) over limit</Badge>}
    </span>]);
  } else if (m.ocr_unavailable) {
    rows.push(['OCR', <Badge tone="warn" variant="soft" size="sm" caps={false}>Scanned — no OCR engine installed, text not searchable</Badge>]);
  } else if (m.ocr_skipped) {
    rows.push(['OCR', <Badge tone="neutral" variant="soft" size="sm" caps={false}>Scanned — OCR was disabled for this ingest (or is pending in phase 2 of two-phase processing)</Badge>]);
  }
  const meta = flatten(Object.fromEntries(Object.entries(m).filter(([k]) => k !== 'ocr')));
  return (
    <div className="ax-pad">
      <Section title="Item"><KV rows={rows} /></Section>
      {cid && !d.is_dir && <ThreatItemSection cid={cid} itemId={d.id} />}
      {d.email && <Section title="Email headers"><KV mono rows={flatten(d.email).map(([k, v]) => [k, <span className="ui-mono ax-break">{v}</span>])} /></Section>}
      <Section title="Extracted metadata">
        {meta.length ? <KV rows={meta.map(([k, v]) => [<span className="ui-mono">{k}</span>, <span className="ax-break">{v}</span>])} /> : <div className="ax-muted ax-note">No embedded metadata.</div>}
      </Section>
    </div>
  );
}

// ---------------- family / path ----------------
function MiniList({ items, cur, onSelect, empty }: { items: ItemSummary[]; cur?: number; onSelect: (id: number) => void; empty: string }) {
  const menu = useItemMenu({ onOpen: onSelect });
  if (!items.length) return <div className="ax-muted ax-note">{empty}</div>;
  return (
    <div className="ax-mini" role="list">
      {items.map((it) => (
        <button type="button" role="listitem" key={it.id} className={cx('ax-mini__row', it.id === cur && 'is-current')} onClick={() => onSelect(it.id)} onContextMenu={(e) => menu(e, it)} title={displayPath(it.vpath)}>
          <CategoryIcon category={it.category} size={13} />
          <span className="ax-mini__text"><span className="ax-mini__name">{it.email?.subject || it.name}</span><span className="ax-mini__path">{displayPath(it.vpath)}</span></span>
          {statusBadge(it.status)}
          <span className="ax-mini__size ui-tnum">{fmtBytes(it.size)}</span>
        </button>
      ))}
    </div>
  );
}
function Family({ d, onSelect, onOpenContainer, onFilter }: { d: ItemDetail; onSelect: (id: number) => void; onOpenContainer: (id: number) => void; onFilter?: DetailPaneProps['onFilter'] }) {
  return (
    <div className="ax-pad">
      <Section title="Location">
        <ol className="ax-loc">
          {d.ancestors.map((a, i) => (
            <li key={a.id} style={{ ['--d' as string]: i }}>
              <button type="button" className="ax-loc__btn" onClick={() => onOpenContainer(a.id)} title="Browse this folder / container">
                {a.is_container ? <Paperclip size={13} aria-hidden /> : <Folder size={13} aria-hidden />}<span>{a.name}</span>
              </button>
            </li>
          ))}
          <li style={{ ['--d' as string]: d.ancestors.length }} className="is-self"><CategoryIcon category={d.category} size={12} /><span>{d.name}</span></li>
        </ol>
      </Section>
      <Section title={<>Family <span className="ax-sect__sub">· email + attachments</span></>}
        extra={d.family_id && onFilter ? <Button size="sm" variant="ghost" onClick={() => onFilter({ family_id: d.family_id! })}>Show family</Button> : undefined}>
        <MiniList items={d.family} cur={d.id} onSelect={onSelect} empty="No other family members." />
        {d.email?.thread_id != null && (
          <div className="ax-note"><Button size="sm" variant="secondary" leadingIcon={<MessagesSquare size={14} />} onClick={() => onFilter?.({ thread_id: d.email!.thread_id! })}>Show conversation thread ({fmtNum(d.email.thread_count)} messages)</Button></div>
        )}
      </Section>
      <Section title={<>Exact duplicates <span className="ax-sect__sub">· same SHA-256</span></>}><MiniList items={d.duplicates} onSelect={onSelect} empty="No exact duplicates." /></Section>
      <Section title={<>Near-duplicates <span className="ax-sect__sub">· similar text</span></>}><MiniList items={d.near_duplicates} onSelect={onSelect} empty="No near-duplicates." /></Section>
    </div>
  );
}

const ENTITY_ORDER = ['person', 'email', 'phone', 'url', 'domain', 'ip', 'iban', 'card', 'btc', 'eth'];
const ENTITY_TITLE: Record<string, string> = { person: 'People', email: 'Email addresses', phone: 'Phone numbers', url: 'URLs', domain: 'Domains', ip: 'IP addresses', iban: 'IBANs', card: 'Card numbers', btc: 'Bitcoin', eth: 'Ethereum' };
function EntitiesTab({ d, onFilter }: { d: ItemDetail; onFilter?: DetailPaneProps['onFilter'] }) {
  const emenu = useEntityMenu();
  if (!d.entities.length) return <EmptyState size="sm" title="No entities" description="No emails, phone numbers, accounts or other identifiers were extracted from this item." />;
  const groups = [...new Set(d.entities.map((e) => e.type))].sort((a, b) => (ENTITY_ORDER.indexOf(a) + 99) % 99 - (ENTITY_ORDER.indexOf(b) + 99) % 99);
  return (
    <div className="ax-pad">
      {groups.map((g) => {
        const ents = d.entities.filter((e) => e.type === g);
        return (
          <Section key={g} title={<>{ENTITY_TITLE[g] ?? g} <span className="ax-sect__sub">· {ents.length}</span></>}>
            <div className="ax-chipwrap">
              {ents.map((e) => (
                <Chip key={e.id} tone="neutral" size="sm" className="ax-entchip" title={`${e.display} — show all items containing this`} onClick={() => onFilter?.({ entity: [e.id] })}
                  onContextMenu={(ev: React.MouseEvent) => emenu(ev, e, onFilter ? (f) => onFilter(f) : undefined)}>
                  <span className="ax-entchip__v">{e.display}</span><span className="ax-entchip__n ui-tnum">×{e.count}</span>
                </Chip>
              ))}
            </div>
          </Section>
        );
      })}
    </div>
  );
}
function Hits({ d, onFilter }: { d: ItemDetail; onFilter?: DetailPaneProps['onFilter'] }) {
  if (!d.keyword_hits.length) return <EmptyState size="sm" title="No keyword hits" description="This item did not match any keyword list term." />;
  return (
    <div className="ax-pad">
      <div className="ax-mini" role="list">
        {d.keyword_hits.map((h) => (
          <button type="button" role="listitem" key={h.keyword_id} className="ax-mini__row ax-hit" onClick={() => onFilter?.({ keyword: [h.keyword_id] })} title="Show all items hit by this term">
            <span className="ax-mini__text">
              <span className="ax-hit__top"><Chip size="sm">{h.term}</Chip><Badge tone="neutral" variant="soft" size="sm" caps={false}>{h.list_name}</Badge><span className="ax-push ax-muted ui-tnum">{h.count} hit{h.count === 1 ? '' : 's'}</span></span>
              {h.snippet && <span className="ax-hit__snip">{h.snippet}</span>}
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}

/** Wrapper for feature widgets (stubs may render null — the :empty fallback keeps the tab meaningful). */
function FeatureSlot({ empty, children }: { empty: string; children: ReactNode }) {
  return <div className="ax-feature" data-empty={empty}>{children}</div>;
}

// ---------------- pane ----------------
export default function DetailPane({ itemId, q, onSelect, onOpenContainer, onFilter, popout, onClose }: DetailPaneProps) {
  const cid = useCaseId();
  const qc = useQueryClient();
  const nav = useNavigate();
  const { api: desk } = useDesktop();
  const ctx = useContextMenu();
  const toast = useToast();
  const copy = async (label: string, v: string) => { if (await copyText(v)) toast('info', `${label} copied`, v.length > 90 ? `${v.slice(0, 90)}…` : v); else toast('error', 'Clipboard unavailable'); };
  const [tab, setTab] = useState<Tab>('preview');
  const [trAuto, setTrAuto] = useState(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const { data: raw, isLoading, error } = useQuery({ queryKey: qk.sub(cid, 'item', itemId), queryFn: () => api.item(cid, itemId!), enabled: itemId != null });
  const d = raw as Detail | undefined;
  // disk-image items: "File system" tab when the evidence is an image and the item has fs metadata
  const evImg = useEvidenceImage(cid, d?.evidence_id, !!d);
  const fsMeta = useItemFs(cid, itemId, !!evImg.data);
  const untag = useMutation({
    mutationFn: (tagId: number) => api.untagItems(cid, { tag_id: tagId, item_ids: [itemId!] }),
    onSuccess: () => qc.invalidateQueries({ predicate: (qq) => qq.queryKey[0] === 'case' && qq.queryKey[1] === cid && ['item', 'search', 'tags', 'children'].includes(String(qq.queryKey[2])) }),
  });
  useLayoutEffect(() => { bodyRef.current?.scrollTo?.({ top: 0 }); }, [itemId, tab]);

  if (itemId == null) {
    return (
      <div className={cx('ax-dp is-empty', popout && 'is-popout')}>
        <EmptyState icon={<FileSearch />} title="Nothing selected"
          description={<>Select an item to preview it and inspect metadata, hex, family and keyword hits. Bookmark what matters as a finding.<span className="ax-keys"><kbd>↑</kbd> <kbd>↓</kbd> move · <kbd>Enter</kbd> open · <kbd>Space</kbd> check · <kbd>/</kbd> search</span></>} />
      </div>
    );
  }
  if (error) return <div className={cx('ax-dp is-empty', popout && 'is-popout')}><ErrorNote error={error} /></div>;
  if (isLoading || !d) {
    return (
      <div className={cx('ax-dp', popout && 'is-popout')} aria-busy="true">
        <div className="ax-dp__head"><div className="ax-dp__top"><Skeleton variant="rect" width={46} height={46} style={{ borderRadius: 14 }} /><div className="ax-dp__titles"><Skeleton width="70%" height={18} /><Skeleton width="45%" /></div></div></div>
        <Loading n={12} />
      </div>
    );
  }

  const isChat = d.category === 'Chat';
  const hasThread = !!d.email && d.email.thread_id != null;
  const tabs: PillTab[] = [
    { id: 'preview', label: 'Preview' }, { id: 'text', label: 'Text' }, { id: 'hex', label: 'Hex' }, { id: 'meta', label: 'Metadata' },
    ...(fsMeta.data ? [{ id: 'fs', label: 'File system' }] : []),
    { id: 'family', label: 'Family & Path', count: (d.family.length + d.duplicates.length + d.near_duplicates.length) || undefined },
    { id: 'entities', label: 'Entities', count: d.entities.length || undefined }, { id: 'hits', label: 'Hits', count: d.keyword_hits.length || undefined },
    { id: 'findings', label: 'Findings', count: d.finding_count || undefined },
    ...(hasThread ? [{ id: 'thread', label: 'Thread', count: d.email!.thread_count || undefined }] : []),
    ...(isChat ? [{ id: 'conversation', label: 'Conversation' }] : []),
    ...(isChat || (!!d.lang && d.lang !== 'en') || tab === 'translation' ? [{ id: 'translation', label: 'Translation' }] : []),
    ...(mediaKind(d) ? [{ id: 'transcript', label: 'Transcript' }] : []),
  ];
  const active: Tab = tabs.some((t) => t.id === tab) ? tab : 'preview';
  const parent = d.ancestors[d.ancestors.length - 1];
  const container = d.is_container || d.is_dir;
  const title = d.email?.subject || d.name;
  const menuItems: MenuEntry[] = [
    ...(container ? [{ id: 'browse', label: `Browse contents (${fmtNum(d.child_count)})`, icon: <FolderOpen size={15} />, onSelect: () => onOpenContainer(d.id) }] : []),
    ...(parent ? [{ id: 'parent', label: 'Select parent', icon: <CornerUpLeft size={15} />, onSelect: () => onSelect(parent.id) }] : []),
    ...(d.family_id && onFilter ? [{ id: 'family', label: 'Show family', icon: <Users size={15} />, onSelect: () => onFilter({ family_id: d.family_id! }) }] : []),
    ...(hasThread && onFilter ? [{ id: 'thread', label: 'Show thread in results', icon: <Mail size={15} />, onSelect: () => onFilter({ thread_id: d.email!.thread_id! }) }] : []),
    { id: 'tree', label: 'Show in File Tree', icon: <FolderTree size={15} />, onSelect: () => nav(`/cases/${encodeURIComponent(cid)}/tree?node=${d.parent_id ?? d.id}&item=${d.id}`) },
    { id: 'graph', label: 'Show connections', icon: <GitBranch size={15} />, onSelect: () => nav(`/cases/${encodeURIComponent(cid)}/connections?item=${d.id}`) },
    ...(!d.is_dir ? [{ id: 'provenance', label: 'File provenance (how it got here)', icon: <GitBranch size={15} />, onSelect: () => nav(`/cases/${encodeURIComponent(cid)}/provenance?item=${d.id}`) }] : []),
    ...(!d.is_dir ? [{ id: 'translate', label: 'Translate (machine)', icon: <TranslateTabIcon />, onSelect: () => { setTab('translation'); setTrAuto(true); } }] : []),
    { type: 'separator' },
    { id: 'c-name', label: 'Copy name', icon: <Copy size={15} />, onSelect: () => { copy('Name', d.name); } },
    { id: 'c-path', label: 'Copy path', onSelect: () => { copy('Path', displayPath(d.vpath)); } },
    ...(d.md5 ? [{ id: 'c-md5', label: 'Copy MD5', onSelect: () => { copy('MD5', d.md5!); } }] : []),
    ...(d.sha256 ? [{ id: 'c-sha', label: 'Copy SHA-256', onSelect: () => { copy('SHA-256', d.sha256!); } }] : []),
    { id: 'c-id', label: 'Copy item ID', onSelect: () => { copy('Item ID', String(d.id)); } },
    ...(!d.is_dir ? [{ type: 'separator' as const }, { id: 'save', label: desk ? 'Save native as…' : 'Download native', icon: desk ? <Save size={15} /> : <Download size={15} />, shortcut: 'Ctrl+S', onSelect: () => { saveNativeAs(cid, d); } }] : []),
  ];
  const itemTarget: BookmarkTarget = { kind: 'item', item_id: d.id };

  return (
    <div className={cx('ax-dp', popout && 'is-popout')}>
      <header className="dp-h ax-dp__head">
        <div className="ax-dp__top">
          <CategoryTile category={d.category} size="lg" title={d.category} />
          <div className="ax-dp__titles">
            <h2 title={title}>{title}</h2>
            <nav className="ax-crumbs" aria-label="Location" title={displayPath(d.vpath)}
              onContextMenu={(e) => ctx(e, [copyItem('Copy path', () => displayPath(d.vpath)), copyItem('Copy name', () => d.name)])}>
              {d.ancestors.length ? d.ancestors.map((a, i) => (
                <span key={a.id} className="ax-crumbs__seg">
                  {i > 0 && <span className="ax-crumbs__sep" aria-hidden>›</span>}
                  <button type="button" className="ax-crumbs__btn" onClick={() => onOpenContainer(a.id)}>{a.name}</button>
                </span>
              )) : <span className="ax-muted">{displayPath(d.vpath)}</span>}
            </nav>
          </div>
          <div className="ax-dp__icons">
            <MenuButton items={menuItems} label="Item actions" variant="soft" size="sm" />
            {!popout && <IconButton label="Open in new window" icon={<AppWindow size={16} />} variant="soft" size="sm" onClick={() => openItemWindow(cid, d.id, d.name)} title="Open in new window (Ctrl+Shift+N)" />}
            {onClose && <IconButton glyph="close" label="Close detail" variant="soft" size="sm" onClick={onClose} />}
          </div>
        </div>
        <div className="ax-dp__facts">
          <Badge tone="neutral" variant="soft" size="sm">{d.category}</Badge>
          {statusBadge(d.status)}
          {d.ext_mismatch && <Badge tone="warn" variant="soft" size="sm">Ext mismatch</Badge>}
          {d.is_duplicate && <Badge tone="neutral" variant="outline" size="sm">Duplicate</Badge>}
          {!!d.finding_count && <FindingBadge count={d.finding_count} />}
          <DeepItemBadge cid={cid} iid={d.id} />
          {!!d.hash_hits?.length && <HashBadge hits={d.hash_hits} />}
          <span className="ax-dp__fact ui-tnum">{fmtBytes(d.size)}</span>
          <span className="ax-dp__fact ui-tnum">{fmtDate(d.email?.sent_at ?? d.doc_time ?? d.mtime)}</span>
          {d.custodian && <span className="ax-dp__fact">{d.custodian}</span>}
        </div>
        {d.tags.length > 0 && (
          <div className="ax-dp__tags">
            {d.tags.map((t) => (
              <Chip key={t.id} tone="neutral" size="sm" onRemove={() => untag.mutate(t.id)} removeLabel={`Remove tag ${t.name}`}
                icon={<i className="ax-tagchip-dot" style={{ background: t.color || 'var(--ink-3)' }} />}>{t.name}</Chip>
            ))}
          </div>
        )}
        <AppFinderItemNote cid={cid} itemId={d.id} enabled={!d.is_dir && looksSqlite(d)} />
        {!popout && <ShortcutStrip cid={cid} item={d} />}
        <div className="dp-actions ax-dp__actions">
          <span className="ax-bookmark"><BookmarkButton caseId={cid} target={itemTarget} defaultTitle={title} /></span>
          <TagPicker itemIds={[d.id]} />
          <StarButton cid={cid} kind="item" id={d.id} size="md" name={title} />
          {isImage(d) && <FindSimilarButton caseId={cid} itemId={d.id} compact />}
          {container && <Button size="sm" variant="secondary" leadingIcon={<FolderOpen size={14} />} onClick={() => onOpenContainer(d.id)}>Open ({fmtNum(d.child_count)})</Button>}
          {parent && <Button size="sm" variant="ghost" leadingIcon={<CornerUpLeft size={14} />} onClick={() => onSelect(parent.id)} title="Select parent">Parent</Button>}
          {d.family_id && onFilter && d.family.length > 0 && <Button size="sm" variant="ghost" leadingIcon={<Users size={14} />} onClick={() => onFilter({ family_id: d.family_id! })}>Family</Button>}
          {!d.is_dir && <Button size="sm" variant="ghost" leadingIcon={desk ? <Save size={14} /> : <Download size={14} />} onClick={() => saveNativeAs(cid, d)} title={desk ? 'Save native as… (Ctrl+S, audited)' : 'Download native (audited)'}>{desk ? 'Save native…' : 'Native'}</Button>}
        </div>
        <div className="ax-dp__tabs">
          <PillTabs aria-label="Item detail" size="sm" items={tabs} value={active} onChange={(t) => setTab(t as Tab)} idPrefix={`dp-${d.id}`} panelId={() => `dp-panel-${d.id}`} />
        </div>
      </header>
      <div ref={bodyRef} className={cx('dp-body ax-dp__body', `is-${active}`)} role="tabpanel" id={`dp-panel-${d.id}`} aria-labelledby={`dp-${d.id}-${active}`}>
        {active === 'preview' && <Preview cid={cid} d={d} q={q} onSelect={onSelect} />}
        {active === 'text' && <HighlightedText cid={cid} id={d.id} q={q} />}
        {active === 'hex' && (d.is_dir ? <EmptyState size="sm" title="Folders have no content" /> : <HexView cid={cid} id={d.id} />)}
        {active === 'meta' && <Metadata d={d} cid={cid} />}
        {active === 'fs' && <FileSystemTab cid={cid} itemId={d.id} item={d} onSelect={onSelect} />}
        {active === 'family' && <Family d={d} onSelect={onSelect} onOpenContainer={onOpenContainer} onFilter={onFilter} />}
        {active === 'entities' && <EntitiesTab d={d} onFilter={onFilter} />}
        {active === 'hits' && <Hits d={d} onFilter={onFilter} />}
        {active === 'findings' && <FeatureSlot empty="No findings include this item yet. Use Bookmark to add it to the case findings."><ItemFindingsPanel caseId={cid} itemId={d.id} /></FeatureSlot>}
        {active === 'thread' && <FeatureSlot empty="Thread view is not available."><ThreadPanel caseId={cid} itemId={d.id} /></FeatureSlot>}
        {active === 'conversation' && <FeatureSlot empty="Conversation view is not available."><ConversationPanel caseId={cid} itemId={d.id} /></FeatureSlot>}
        {active === 'translation' && <TranslationPanel caseId={cid} itemId={d.id} autoStart={trAuto} onAutoStarted={() => setTrAuto(false)} />}
        {active === 'transcript' && <TranscriptPanel caseId={cid} itemId={d.id} q={q} media={mediaKind(d)} name={d.name} />}
      </div>
    </div>
  );
}
