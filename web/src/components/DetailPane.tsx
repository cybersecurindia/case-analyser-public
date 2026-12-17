import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  AppWindow, ChevronLeft, ChevronRight, CornerUpLeft, Download, FileSearch, Folder, Paperclip, Save, Users, X, Copy,
} from 'lucide-react';
import { api } from '../api/client';
import type { ItemDetail, ItemSummary, SearchFilters } from '../api/types';
import { displayPath, fmtBytes, fmtDate, fmtNum } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { CategoryIcon } from './CategoryIcon';
import TagPicker from './TagPicker';
import { Empty, ErrorBox, SkeletonRows, StatusBadge, TagChip, useToast } from './ui';
import { copyText } from '../lib/clipboard';
import { useDesktop } from '../lib/desktop';
import { saveNativeAs } from '../lib/files';
import { copyItem, openItemWindow, useEntityMenu, useItemMenu } from '../examine/itemMenu';
import { useContextMenu } from './Menu';

type Tab = 'preview' | 'text' | 'hex' | 'meta' | 'family' | 'entities' | 'hits';

export interface DetailPaneProps {
  itemId: number | null;
  q?: string;
  onSelect: (id: number) => void;                 // select another item (keeps context)
  onOpenContainer: (id: number) => void;         // browse children of container/folder
  onFilter?: (f: SearchFilters, q?: string) => void;  // apply a filter in Analyse
  popout?: boolean;                               // rendered in its own window
}

const isImage = (d: ItemDetail) => d.category === 'Picture' || (d.mime || '').startsWith('image/');
const isPdf = (d: ItemDetail) => d.category === 'PDF' || d.mime === 'application/pdf';
const isHtml = (d: ItemDetail) => d.category === 'Web Page' || d.mime === 'text/html' || ['html', 'htm'].includes(d.ext);

// ---------------- text with highlights ----------------
function HighlightedText({ cid, id, q }: { cid: string; id: number; q?: string }) {
  const { data, isLoading, error } = useQuery({ queryKey: qk.sub(cid, 'item', id, 'text', q || ''), queryFn: () => api.text(cid, id, q || undefined) });
  const ref = useRef<HTMLPreElement>(null);
  const [cur, setCur] = useState(0);
  const parts = useMemo(() => {
    if (!data) return [];
    const out: { s: string; m: boolean }[] = [];
    let pos = 0;
    for (const [a, b] of data.highlights || []) {
      if (a < pos) continue;
      if (a > pos) out.push({ s: data.text.slice(pos, a), m: false });
      out.push({ s: data.text.slice(a, b), m: true });
      pos = b;
    }
    out.push({ s: data.text.slice(pos), m: false });
    return out;
  }, [data]);
  const nHits = data?.highlights?.length || 0;
  useEffect(() => { setCur(0); }, [data]);
  useEffect(() => {
    const marks = ref.current?.querySelectorAll('mark');
    if (!marks?.length) return;
    marks.forEach((m, i) => (m.style.outline = i === cur ? '2px solid var(--accent)' : ''));
    marks[cur]?.scrollIntoView({ block: 'center' });
  }, [cur, parts]);
  if (isLoading) return <SkeletonRows n={12} h={12} />;
  if (error) return <ErrorBox error={error} />;
  if (!data?.text) return <Empty icon={<FileSearch size={20} />} title="No extracted text">This item has no searchable text. Try the Hex or Metadata tabs.</Empty>;
  return (
    <div>
      {(nHits > 0 || data.truncated) && (
        <div className="row small" style={{ padding: '8px 14px', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, background: 'var(--panel)', zIndex: 1 }}>
          {nHits > 0 && <><b>{fmtNum(nHits)}</b> hit{nHits === 1 ? '' : 's'}
            <button className="btn sm icon" aria-label="Previous hit" onClick={() => setCur((c) => (c - 1 + nHits) % nHits)}><ChevronLeft size={14} /></button>
            <span className="faint">{cur + 1} / {nHits}</span>
            <button className="btn sm icon" aria-label="Next hit" onClick={() => setCur((c) => (c + 1) % nHits)}><ChevronRight size={14} /></button></>}
          <span className="faint" style={{ marginLeft: 'auto' }}>{fmtNum(data.length)} chars{data.truncated ? ' · truncated at 2 MB' : ''}</span>
        </div>
      )}
      <pre ref={ref} className="textview">{parts.map((p, i) => (p.m ? <mark key={i}>{p.s}</mark> : <span key={i}>{p.s}</span>))}</pre>
    </div>
  );
}

// ---------------- hex ----------------
function HexView({ cid, id }: { cid: string; id: number }) {
  const [offset, setOffset] = useState(0);
  const LEN = 4096;
  const { data, isLoading, error } = useQuery({ queryKey: qk.sub(cid, 'item', id, 'hex', offset), queryFn: () => api.hex(cid, id, offset, LEN), placeholderData: (p) => p });
  const rows = useMemo(() => {
    if (!data) return [];
    const bin = atob(data.data_b64 || '');
    const out: { off: string; hex: string; asc: string }[] = [];
    for (let i = 0; i < bin.length; i += 16) {
      const chunk = bin.slice(i, i + 16);
      const hex = Array.from(chunk, (c) => c.charCodeAt(0).toString(16).padStart(2, '0'));
      out.push({
        off: (data.offset + i).toString(16).padStart(8, '0'),
        hex: (hex.slice(0, 8).join(' ') + '  ' + hex.slice(8).join(' ')).padEnd(49, ' '),
        asc: Array.from(chunk, (c) => { const n = c.charCodeAt(0); return n >= 32 && n < 127 ? c : '.'; }).join(''),
      });
    }
    return out;
  }, [data]);
  if (isLoading && !data) return <SkeletonRows n={16} h={12} />;
  if (error) return <ErrorBox error={error} />;
  if (!data) return null;
  const pages = Math.max(1, Math.ceil(data.total / LEN));
  const page = Math.floor(offset / LEN) + 1;
  return (
    <div>
      <div className="row small" style={{ padding: '8px 14px', borderBottom: '1px solid var(--border)', position: 'sticky', top: 0, background: 'var(--panel)' }}>
        <button className="btn sm" disabled={offset === 0} onClick={() => setOffset(0)}>First</button>
        <button className="btn sm icon" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LEN))} aria-label="Previous page"><ChevronLeft size={14} /></button>
        <span>Page {page} / {pages}</span>
        <button className="btn sm icon" disabled={page >= pages} onClick={() => setOffset(offset + LEN)} aria-label="Next page"><ChevronRight size={14} /></button>
        <span className="faint" style={{ marginLeft: 'auto' }}>{fmtNum(data.total)} bytes</span>
      </div>
      {data.total === 0 ? <div className="faint" style={{ padding: 14 }}>Empty file.</div> : (
        <div className="hexview">
          {rows.map((r) => <div key={r.off} className="hr"><span className="off">{r.off}</span><span>{r.hex}</span><span className="asc">{r.asc}</span></div>)}
        </div>
      )}
    </div>
  );
}

// ---------------- preview ----------------
function HtmlPreview({ cid, d }: { cid: string; d: ItemDetail }) {
  const { data, error } = useQuery({
    queryKey: qk.sub(cid, 'item', d.id, 'html'),
    queryFn: async () => { const r = await fetch(api.contentUrl(cid, d.id)); if (!r.ok) throw new Error(`${r.status}`); return r.text(); },
    retry: false,
  });
  const text = useQuery({ queryKey: qk.sub(cid, 'item', d.id, 'text', ''), queryFn: () => api.text(cid, d.id), enabled: !!error });
  if (error) return text.data ? <pre className="textview">{text.data.text}</pre> : <SkeletonRows />;
  if (data === undefined) return <SkeletonRows />;
  return <iframe className="frame" title="HTML preview (scripts disabled)" sandbox="" srcDoc={data} />;
}

function Preview({ cid, d, q, onSelect }: { cid: string; d: ItemDetail; q?: string; onSelect: (id: number) => void }) {
  const [imgErr, setImgErr] = useState(false);
  useEffect(() => setImgErr(false), [d.id]);
  if (d.is_dir) return <Empty icon={<Folder size={20} />} title="Folder">{fmtNum(d.child_count)} children. Use “Open” to browse its contents.</Empty>;
  if (d.status === 'encrypted') return <Empty title="🔒 Encrypted">{d.status_detail || 'This item is encrypted and could not be opened.'} Add the password to the evidence options and re-ingest to expand it.</Empty>;
  if (d.email) {
    const e = d.email;
    const atts = d.family.filter((f) => f.parent_id === d.id);
    return (
      <div>
        <div className="email-head">
          <div className="email-subject">{e.subject || '(no subject)'}</div>
          <span className="k">From</span><span>{e.from_name ? <><b>{e.from_name}</b> &lt;{e.from}&gt;</> : e.from || '—'}</span>
          <span className="k">To</span><span>{e.to.join(', ') || '—'}</span>
          {e.cc?.length > 0 && <><span className="k">Cc</span><span>{e.cc.join(', ')}</span></>}
          {e.bcc?.length > 0 && <><span className="k">Bcc</span><span>{e.bcc.join(', ')}</span></>}
          <span className="k">Sent</span><span>{fmtDate(e.sent_at)}</span>
          {atts.length > 0 && <><span className="k">Attach.</span><span className="row" style={{ flexWrap: 'wrap', gap: 6 }}>{atts.map((a) => (
            <button key={a.id} className="btn sm" onClick={() => onSelect(a.id)}><Paperclip size={12} />{a.name} <span className="faint">{fmtBytes(a.size)}</span></button>
          ))}</span></>}
        </div>
        <HighlightedText cid={cid} id={d.id} q={q} />
      </div>
    );
  }
  if (isImage(d) && !imgErr) return <div className="preview-img"><img src={api.contentUrl(cid, d.id)} alt={d.name} onError={() => setImgErr(true)} /></div>;
  if (isPdf(d) && d.status !== 'corrupt') return <iframe className="frame" title="PDF preview" src={api.contentUrl(cid, d.id)} style={{ height: '100%' }} />;
  if (isHtml(d)) return <HtmlPreview cid={cid} d={d} />;
  if (d.category === 'Video') return <div className="preview-img"><video src={api.contentUrl(cid, d.id)} controls style={{ maxWidth: '100%' }} /></div>;
  if (d.category === 'Audio') return <div style={{ padding: 20 }}><audio src={api.contentUrl(cid, d.id)} controls style={{ width: '100%' }} /></div>;
  if (d.text_len > 0) return <HighlightedText cid={cid} id={d.id} q={q} />;
  return <Empty icon={<FileSearch size={20} />} title="No preview available">{d.is_container ? 'This is a container — open it to browse the extracted members.' : 'Use the Hex tab to inspect the raw bytes.'}</Empty>;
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
  if (!v) return <span className="faint">—</span>;
  return <span className="mono selectable" style={{ cursor: 'copy' }} title="Click to copy" onContextMenu={(e) => ctx(e, [copyItem(`Copy ${label}`, () => v)])}
    onClick={async () => { if (await copyText(v)) toast('info', `${label} copied`); }}>{v} <Copy size={11} style={{ verticalAlign: -1, opacity: .5 }} /></span>;
}
function Metadata({ d }: { d: ItemDetail }) {
  const rows: [string, React.ReactNode][] = [
    ['Item ID', d.id], ['Name', d.name], ['Virtual path', <span className="mono">{d.vpath}</span>], ['Category', d.category], ['MIME', d.mime || '—'],
    ['Extension', <>{d.ext || '—'}{d.ext_mismatch && <span className="badge warn" style={{ marginLeft: 6 }}>extension mismatch</span>}</>],
    ['Size', d.size != null ? `${fmtBytes(d.size)} (${fmtNum(d.size)} bytes)` : '—'],
    ['Document date', fmtDate(d.doc_time)], ['Modified', fmtDate(d.mtime)], ['Created', fmtDate(d.ctime)], ['Accessed', fmtDate(d.atime)],
    ['Custodian', d.custodian || '—'], ['Evidence', `#${d.evidence_id}`], ['Status', <><StatusBadge status={d.status} /> {d.status_detail && <span className="muted small"> {d.status_detail}</span>}</>],
    ['Archive depth', d.archive_depth], ['Duplicate', d.is_duplicate ? 'Yes (another copy exists)' : 'No'], ['Stored in case', d.stored ? 'Yes (self-contained)' : 'No (index only)'],
    ['Language', d.lang || '—'], ['Text length', fmtNum(d.text_len)], ['Artifacts', fmtNum(d.artifact_count)],
    ['MD5', <Hash v={d.md5} label="MD5" />], ['SHA-1', <Hash v={d.sha1} label="SHA-1" />], ['SHA-256', <Hash v={d.sha256} label="SHA-256" />],
  ];
  const m = (d.meta || {}) as Record<string, unknown>;
  const ocr = m.ocr as { engine?: string; engine_version?: string; langs?: string; pages_ocr?: number; avg_confidence?: number; secs?: number; source?: string; timeouts?: number; pages_skipped?: number } | undefined;
  if (ocr) {
    rows.push(['OCR', <>
      <span className="badge info">OCR</span> {ocr.pages_ocr ?? 0} page{ocr.pages_ocr === 1 ? '' : 's'} via {ocr.engine} {ocr.engine_version}
      {ocr.langs && <span className="muted small"> · {ocr.langs}</span>}
      {ocr.avg_confidence != null && <span className="muted small"> · confidence {ocr.avg_confidence}%</span>}
      {ocr.secs != null && <span className="muted small"> · {ocr.secs}s</span>}
      {!!ocr.timeouts && <span className="badge warn" style={{ marginLeft: 6 }}>{ocr.timeouts} page timeout(s)</span>}
      {!!ocr.pages_skipped && <span className="badge warn" style={{ marginLeft: 6 }}>{ocr.pages_skipped} page(s) over limit</span>}
    </>]);
  } else if (m.ocr_unavailable) {
    rows.push(['OCR', <span className="badge warn">Scanned — no OCR engine installed, text not searchable</span>]);
  } else if (m.ocr_skipped) {
    rows.push(['OCR', <span className="badge">Scanned — OCR was disabled for this ingest</span>]);
  }
  const meta = flatten(Object.fromEntries(Object.entries(m).filter(([k]) => k !== 'ocr')));
  return (
    <div>
      <div className="kv-sec section-title">Item</div>
      <div className="kv">{rows.map(([k, v]) => [<div key={k + 'k'}>{k}</div>, <div key={k + 'v'}>{v}</div>])}</div>
      {d.email && <>
        <div className="kv-sec section-title">Email headers</div>
        <div className="kv">{flatten(d.email).map(([k, v]) => [<div key={k + 'k'}>{k}</div>, <div key={k + 'v'} className="mono">{v}</div>])}</div>
      </>}
      <div className="kv-sec section-title">Extracted metadata</div>
      {meta.length ? <div className="kv">{meta.map(([k, v]) => [<div key={k + 'k'} className="mono" style={{ fontSize: 11.5 }}>{k}</div>, <div key={k + 'v'}>{v}</div>])}</div>
        : <div className="faint" style={{ padding: '0 14px 14px' }}>No embedded metadata.</div>}
    </div>
  );
}

// ---------------- family / path ----------------
function MiniList({ items, cur, onSelect, empty }: { items: ItemSummary[]; cur?: number; onSelect: (id: number) => void; empty: string }) {
  const menu = useItemMenu({ onOpen: onSelect });
  if (!items.length) return <div className="faint small" style={{ padding: '4px 14px 10px' }}>{empty}</div>;
  return (
    <div className="mini-list">
      {items.map((it) => (
        <div key={it.id} className={`mini-item ${it.id === cur ? 'cur' : ''}`} onClick={() => onSelect(it.id)} onContextMenu={(e) => menu(e, it)} title={displayPath(it.vpath)}>
          <CategoryIcon category={it.category} size={12} />
          <div className="grow"><div className="ellipsis">{it.email?.subject || it.name}</div><div className="faint tiny ellipsis">{displayPath(it.vpath)}</div></div>
          <span className="faint tiny">{fmtBytes(it.size)}</span>
        </div>
      ))}
    </div>
  );
}
function Family({ d, onSelect, onOpenContainer, onFilter }: { d: ItemDetail; onSelect: (id: number) => void; onOpenContainer: (id: number) => void; onFilter?: DetailPaneProps['onFilter'] }) {
  return (
    <div>
      <div className="kv-sec section-title">Location</div>
      <div style={{ padding: '0 14px 10px' }}>
        {d.ancestors.map((a, i) => (
          <div key={a.id} className="row" style={{ paddingLeft: i * 14, height: 24 }}>
            <button className="linkbtn row" onClick={() => onOpenContainer(a.id)} style={{ gap: 6 }}>
              {a.is_container ? <Paperclip size={12} /> : <Folder size={12} />}{a.name}
            </button>
          </div>
        ))}
        <div className="row" style={{ paddingLeft: d.ancestors.length * 14, height: 24, fontWeight: 600 }}><CategoryIcon category={d.category} size={11} /> {d.name}</div>
      </div>
      <div className="kv-sec section-title row">Family <span className="faint" style={{ textTransform: 'none', letterSpacing: 0, fontWeight: 400 }}>· email + attachments</span>
        {d.family_id && onFilter && <button className="btn sm" style={{ marginLeft: 'auto' }} onClick={() => onFilter({ family_id: d.family_id! })}>Show family</button>}
      </div>
      <MiniList items={d.family} onSelect={onSelect} empty="No other family members." />
      {d.email?.thread_id != null && (
        <div style={{ padding: '6px 14px' }}>
          <button className="btn sm" onClick={() => onFilter?.({ thread_id: d.email!.thread_id! })}>Show conversation thread ({fmtNum(d.email.thread_count)} messages)</button>
        </div>
      )}
      <div className="kv-sec section-title">Exact duplicates <span className="faint" style={{ textTransform: 'none', letterSpacing: 0, fontWeight: 400 }}>· same SHA-256</span></div>
      <MiniList items={d.duplicates} onSelect={onSelect} empty="No exact duplicates." />
      <div className="kv-sec section-title">Near-duplicates <span className="faint" style={{ textTransform: 'none', letterSpacing: 0, fontWeight: 400 }}>· similar text</span></div>
      <MiniList items={d.near_duplicates} onSelect={onSelect} empty="No near-duplicates." />
    </div>
  );
}

const ENTITY_ORDER = ['person', 'email', 'phone', 'url', 'domain', 'ip', 'iban', 'card', 'btc', 'eth'];
function Entities({ d, onFilter }: { d: ItemDetail; onFilter?: DetailPaneProps['onFilter'] }) {
  const emenu = useEntityMenu();
  if (!d.entities.length) return <Empty title="No entities">No emails, phone numbers, accounts or other identifiers were extracted from this item.</Empty>;
  const groups = [...new Set(d.entities.map((e) => e.type))].sort((a, b) => ENTITY_ORDER.indexOf(a) - ENTITY_ORDER.indexOf(b));
  return (
    <div>
      {groups.map((g) => (
        <div key={g}>
          <div className="kv-sec section-title">{g}</div>
          <div className="mini-list">
            {d.entities.filter((e) => e.type === g).map((e) => (
              <div key={e.id} className="mini-item" title="Show all items containing this entity" onClick={() => onFilter?.({ entity: [e.id] })}
                onContextMenu={(ev) => emenu(ev, e, onFilter ? (f) => onFilter(f) : undefined)}>
                <span className="grow ellipsis mono">{e.display}</span><span className="faint tiny">×{e.count}</span>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
function Hits({ d, onFilter }: { d: ItemDetail; onFilter?: DetailPaneProps['onFilter'] }) {
  if (!d.keyword_hits.length) return <Empty title="No keyword hits">This item did not match any keyword list term.</Empty>;
  return (
    <div className="mini-list">
      {d.keyword_hits.map((h) => (
        <div key={h.keyword_id} className="mini-item" style={{ alignItems: 'flex-start' }} onClick={() => onFilter?.({ keyword: [h.keyword_id] })}>
          <div className="grow">
            <div className="row"><b className="mono">{h.term}</b><span className="badge">{h.list_name}</span><span className="faint tiny" style={{ marginLeft: 'auto' }}>{h.count} hit{h.count === 1 ? '' : 's'}</span></div>
            {h.snippet && <div className="small muted" style={{ marginTop: 3 }}>{h.snippet}</div>}
          </div>
        </div>
      ))}
    </div>
  );
}

// ---------------- pane ----------------
export default function DetailPane({ itemId, q, onSelect, onOpenContainer, onFilter, popout }: DetailPaneProps) {
  const cid = useCaseId();
  const qc = useQueryClient();
  const { api: desk } = useDesktop();
  const ctx = useContextMenu();
  const [tab, setTab] = useState<Tab>('preview');
  const { data: d, isLoading, error } = useQuery({ queryKey: qk.sub(cid, 'item', itemId), queryFn: () => api.item(cid, itemId!), enabled: itemId != null });
  const untag = useMutation({
    mutationFn: (tagId: number) => api.untagItems(cid, { tag_id: tagId, item_ids: [itemId!] }),
    onSuccess: () => qc.invalidateQueries({ predicate: (qq) => qq.queryKey[0] === 'case' && qq.queryKey[1] === cid && ['item', 'search', 'tags'].includes(String(qq.queryKey[2])) }),
  });

  if (itemId == null) return <Empty icon={<FileSearch size={22} />} title="Nothing selected">Select an item to preview it, inspect metadata, hex, family and keyword hits.<br /><span className="faint small">Keys: <span className="kbd">↑</span> <span className="kbd">↓</span> move · <span className="kbd">Enter</span> open · <span className="kbd">/</span> search</span></Empty>;
  if (error) return <ErrorBox error={error} />;
  if (isLoading || !d) return <div style={{ padding: 14 }}><SkeletonRows n={14} /></div>;

  const tabs: { k: Tab; l: string; n?: number }[] = [
    { k: 'preview', l: 'Preview' }, { k: 'text', l: 'Text' }, { k: 'hex', l: 'Hex' }, { k: 'meta', l: 'Metadata' },
    { k: 'family', l: 'Family & Path', n: d.family.length + d.duplicates.length + d.near_duplicates.length || undefined },
    { k: 'entities', l: 'Entities', n: d.entities.length || undefined }, { k: 'hits', l: 'Hits', n: d.keyword_hits.length || undefined },
  ];
  const parent = d.ancestors[d.ancestors.length - 1];
  return (
    <>
      <div className="dp-h">
        <div className="dp-title">
          <CategoryIcon category={d.category} size={15} />
          <div className="grow">
            <h2>{d.email?.subject || d.name}</h2>
            <div className="faint small row" style={{ gap: 6, marginTop: 2, flexWrap: 'wrap' }}>
              <span>{d.category}</span>·<span>{fmtBytes(d.size)}</span>·<span>{fmtDate(d.doc_time || d.mtime)}</span>
              {d.status !== 'ok' && <StatusBadge status={d.status} />}
              {d.is_duplicate && <span className="badge">duplicate</span>}
              {d.ext_mismatch && <span className="badge warn">ext mismatch</span>}
            </div>
          </div>
        </div>
        <div className="crumbs" title={displayPath(d.vpath)} onContextMenu={(e) => ctx(e, [copyItem('Copy path', () => displayPath(d.vpath)), copyItem('Copy name', () => d.name)])}>
          {d.ancestors.map((a, i) => (
            <span key={a.id} className="row" style={{ gap: 2 }}>
              {i > 0 && <span>›</span>}
              <button className="crumb" onClick={() => onOpenContainer(a.id)}>{a.name}</button>
            </span>
          ))}
        </div>
        {d.tags.length > 0 && (
          <div className="row" style={{ flexWrap: 'wrap', gap: 4, marginBottom: 6 }}>
            {d.tags.map((t) => <span key={t.id} className="row" style={{ gap: 0 }}><TagChip name={t.name} color={t.color} /><button className="btn ghost sm icon" style={{ width: 18, height: 18 }} aria-label={`Remove tag ${t.name}`} onClick={() => untag.mutate(t.id)}><X size={11} /></button></span>)}
          </div>
        )}
        <div className="dp-actions">
          <TagPicker itemIds={[d.id]} />
          {(d.is_container || d.is_dir) && <button className="btn sm" onClick={() => onOpenContainer(d.id)}><Folder size={13} /> Open ({fmtNum(d.child_count)})</button>}
          {parent && <button className="btn sm" onClick={() => onSelect(parent.id)} title="Select parent"><CornerUpLeft size={13} /> Parent</button>}
          {d.family_id && onFilter && d.family.length > 0 && <button className="btn sm" onClick={() => onFilter({ family_id: d.family_id! })}><Users size={13} /> Family</button>}
          {!d.is_dir && <button className="btn sm" onClick={() => saveNativeAs(cid, d)} title={desk ? 'Save native as… (Ctrl+S, audited)' : 'Download native (audited)'}>{desk ? <Save size={13} /> : <Download size={13} />} {desk ? 'Save native…' : 'Native'}</button>}
          {!popout && <button className="btn sm icon" onClick={() => openItemWindow(cid, d.id, d.name)} title="Open in new window (Ctrl+Shift+N)" aria-label="Open in new window"><AppWindow size={13} /></button>}
        </div>
        <div className="tabs" role="tablist">
          {tabs.map((t) => (
            <button key={t.k} role="tab" aria-selected={tab === t.k} className={`tab ${tab === t.k ? 'active' : ''}`} onClick={() => setTab(t.k)}>
              {t.l}{t.n ? <span className="n">{t.n}</span> : null}
            </button>
          ))}
        </div>
      </div>
      <div className="dp-body">
        {tab === 'preview' && <Preview cid={cid} d={d} q={q} onSelect={onSelect} />}
        {tab === 'text' && <HighlightedText cid={cid} id={d.id} q={q} />}
        {tab === 'hex' && (d.is_dir ? <Empty title="Folders have no content" /> : <HexView cid={cid} id={d.id} />)}
        {tab === 'meta' && <Metadata d={d} />}
        {tab === 'family' && <Family d={d} onSelect={onSelect} onOpenContainer={onOpenContainer} onFilter={onFilter} />}
        {tab === 'entities' && <Entities d={d} onFilter={onFilter} />}
        {tab === 'hits' && <Hits d={d} onFilter={onFilter} />}
      </div>
    </>
  );
}
