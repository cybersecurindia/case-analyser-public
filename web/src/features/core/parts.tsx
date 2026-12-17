// Shared presentational pieces for findings: significance badge, hash values, target tiles, excerpt blocks,
// provenance table. Everything traces back to item_id + vpath + SHA-256 (forensic rule, docs/FEATURES_B1.md).
import { useMemo, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Binary, Bookmark, Copy, Fingerprint, MessageSquare, Quote, UserRound, type LucideIcon } from 'lucide-react';
import { Badge, IconButton, Skeleton, Tooltip, cx } from '../../ui';
import { api } from '../../api/client';
import { iconFor } from '../../components/CategoryIcon';
import { GROUP_OF, GROUP_SLOT } from '../../lib/palette';
import { copyText } from '../../lib/clipboard';
import { displayPath, fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { SIGNIFICANCE_LABEL, shortHash, type Finding, type Provenance, type Significance, type StoredExcerpt } from './api';
import { useNotify } from './notify';

// ---------------------------------------------------------------- significance

export function SignificanceBadge({ value, size = 'sm' }: { value: Significance | string; size?: 'sm' | 'md' }) {
  const s = (value in SIGNIFICANCE_LABEL ? value : 'supporting') as Significance;
  if (s === 'key') return <Badge tone="success" variant="solid" size={size} dot>Key evidence</Badge>;
  if (s === 'supporting') return <Badge tone="lavender" variant="solid" size={size}>Supporting</Badge>;
  return <Badge tone="neutral" variant="outline" size={size}>For review</Badge>;
}

// ---------------------------------------------------------------- hashes

/** Short hash with a copy button; the full value is in the tooltip and is what gets copied. */
export function HashValue({ label, value, n = 8 }: { label: string; value?: string | null; n?: number }) {
  const notify = useNotify();
  if (!value) return <span className="fx-hash fx-hash--none"><span className="fx-hash__k">{label}</span><span className="ui-faint">—</span></span>;
  return (
    <span className="fx-hash">
      <span className="fx-hash__k">{label}</span>
      <Tooltip content={<span className="ui-mono fx-break">{value}</span>}>
        <span className="fx-hash__v ui-mono" tabIndex={0}>{shortHash(value, n)}</span>
      </Tooltip>
      <IconButton
        size="sm" variant="ghost" label={`Copy ${label}`} className="fx-hash__copy"
        icon={<Copy size={13} strokeWidth={1.9} aria-hidden="true" />}
        onClick={async (e) => {
          e.stopPropagation();
          const ok = await copyText(value);
          notify({ title: ok ? `${label} copied` : 'Copy failed', description: ok ? value : undefined, tone: ok ? 'success' : 'alert' });
        }}
      />
    </span>
  );
}

// ---------------------------------------------------------------- target tile

export function categoryVar(category?: string | null): string {
  const slot = GROUP_SLOT[GROUP_OF[category || ''] ?? 'Other'] ?? 7;
  return `var(--series-${(slot % 8) + 1})`;
}

export function TargetGlyph({ finding, category, kind: k, size = 36 }: { finding?: Finding; category?: string | null; kind?: 'entity' | 'person' | 'artifact'; size?: number }) {
  let Icon: LucideIcon = Bookmark;
  let color = 'var(--lavender-strong)';
  const kind = k ?? finding?.target_kind;
  const ex = finding?.excerpt?.type;
  if (kind === 'entity') { Icon = Fingerprint; color = 'var(--ink)'; }
  else if (kind === 'person') { Icon = UserRound; color = 'var(--ink-2)'; }
  else if (kind === 'artifact' && !category) { Icon = Bookmark; color = 'var(--lavender-strong)'; }
  else if (kind === 'excerpt' && ex === 'chat') { Icon = MessageSquare; color = categoryVar('Chat'); }
  else if (kind === 'excerpt' && ex === 'hex') { Icon = Binary; color = 'var(--ink-2)'; }
  else if (kind === 'excerpt') { Icon = Quote; color = categoryVar(category ?? finding?.provenance?.category); }
  else {
    const cat = category ?? finding?.item?.category ?? finding?.provenance?.category ?? 'Unknown';
    Icon = iconFor(cat);
    color = categoryVar(cat);
  }
  return (
    <span className="fx-glyph" style={{ width: size, height: size, ['--_c' as string]: color }} aria-hidden="true">
      <Icon size={Math.round(size * 0.47)} strokeWidth={1.9} />
    </span>
  );
}

const KIND_LABEL: Record<string, string> = { item: 'Item', artifact: 'Artifact', entity: 'Entity', excerpt: 'Excerpt' };
export function targetKindLabel(f: Finding): string {
  if (f.target_kind === 'excerpt') {
    const t = f.excerpt?.type;
    return t === 'chat' ? 'Chat excerpt' : t === 'hex' ? 'Hex excerpt' : 'Text excerpt';
  }
  if (f.target_kind === 'artifact') return f.artifact?.type ? `Artifact · ${f.artifact.type}` : 'Artifact';
  if (f.target_kind === 'entity') return `Entity · ${(f.entity?.type || f.provenance?.entity?.type || '').toUpperCase()}`;
  return f.item?.category || f.provenance?.category || KIND_LABEL[f.target_kind] || 'Item';
}

/** Name of the source (item name or entity display). */
export function targetName(f: Finding): string {
  if (f.target_kind === 'entity') return f.entity?.display || f.entity?.value || f.provenance?.entity?.display || `Entity ${f.entity_id}`;
  return f.provenance?.name || f.item?.name || (f.item_id ? `Item ${f.item_id}` : '—');
}

// ---------------------------------------------------------------- excerpts

interface ChatLine { ts: string | null; sender: string; text: string }
const CHAT_RE = /^\[([^\]]*)\]\s+([^:]+?):\s?([\s\S]*)$/;

/** Server stores chat excerpts as "[ts] sender: text" lines (and optionally structured messages). */
export function chatLines(ex: StoredExcerpt): ChatLine[] | null {
  if (Array.isArray(ex.messages) && ex.messages.length) {
    return ex.messages.map((m) => ({ ts: m.ts ?? null, sender: m.sender || 'unknown sender', text: m.text || '' }));
  }
  const raw = typeof ex.text === 'string' ? ex.text : '';
  if (!raw) return null;
  const out: ChatLine[] = [];
  for (const line of raw.split('\n')) {
    const m = CHAT_RE.exec(line);
    if (m) out.push({ ts: m[1] === 'no timestamp' ? null : m[1], sender: m[2], text: m[3] });
    else if (out.length) out[out.length - 1].text += `\n${line}`;
    else return null;
  }
  return out;
}

export function ChatBubbles({ lines, max, owner }: { lines: ChatLine[]; max?: number; owner?: string | null }) {
  const shown = max ? lines.slice(0, max) : lines;
  const senders = useMemo(() => [...new Set(lines.map((l) => l.sender))], [lines]);
  // The first sender sits on the left; if the custodian/owner is known, their messages go right.
  const right = (s: string) => (owner ? s === owner : senders.length > 1 && s === senders[1]);
  return (
    <div className="fx-chat">
      {shown.map((l, i) => (
        <div key={i} className={cx('fx-bubble', right(l.sender) && 'is-out')}>
          <div className="fx-bubble__meta"><b>{l.sender}</b><span className="ui-tnum">{l.ts ? fmtDate(l.ts, { seconds: false }) : 'no timestamp'}</span></div>
          <div className="fx-bubble__text">{l.text}</div>
        </div>
      ))}
      {max && lines.length > max && <div className="fx-more ui-small ui-muted">+ {lines.length - max} more message{lines.length - max === 1 ? '' : 's'}</div>}
    </div>
  );
}

function hexRows(b64: string, base: number, maxRows = 64, rawHex?: string) {
  const bin = rawHex != null
    ? String.fromCharCode(...(rawHex.match(/../g) || []).map((h) => parseInt(h, 16)))
    : atob(b64 || '');
  const out: { off: string; hex: string; asc: string }[] = [];
  for (let i = 0; i < bin.length && out.length < maxRows; i += 16) {
    const chunk = bin.slice(i, i + 16);
    const hex = Array.from(chunk, (ch) => ch.charCodeAt(0).toString(16).padStart(2, '0'));
    out.push({
      off: (base + i).toString(16).padStart(8, '0'),
      hex: (hex.slice(0, 8).join(' ') + '  ' + hex.slice(8).join(' ')).padEnd(49, ' '),
      asc: Array.from(chunk, (ch) => { const n = ch.charCodeAt(0); return n >= 32 && n < 127 ? ch : '.'; }).join(''),
    });
  }
  return { rows: out, bytes: bin.length };
}

export function HexBlock({ cid, itemId, offset, length, maxRows = 8, previewHex }: { cid: string; itemId: number; offset: number; length: number; maxRows?: number; previewHex?: string | null }) {
  const len = Math.max(1, Math.min(length, maxRows * 16));
  // a saved hex excerpt carries the first bytes captured at bookmark time — show exactly those
  const stored = previewHex && previewHex.length >= Math.min(len, length) * 2;
  const { data, isLoading, error } = useQuery({
    queryKey: ['case', cid, 'item', itemId, 'hex-excerpt', offset, len],
    queryFn: () => api.hex(cid, itemId, offset, len),
    enabled: !stored,
    meta: { silent: true },
  });
  if (stored) {
    const { rows } = hexRows('', offset, maxRows, previewHex!.slice(0, len * 2));
    return (
      <div className="fx-hex ui-mono" aria-label={`Bytes ${offset} to ${offset + length - 1}`}>
        {rows.map((r) => <div key={r.off} className="fx-hex__row"><span className="fx-hex__off">{r.off}</span><span>{r.hex}</span><span className="fx-hex__asc">{r.asc}</span></div>)}
        {length > len && <div className="fx-more ui-small ui-muted">… {fmtNum(length - len)} more bytes</div>}
      </div>
    );
  }
  if (isLoading) return <Skeleton variant="rect" height={64} />;
  if (error || !data) return <div className="ui-small ui-muted">Hex preview unavailable{error ? `: ${(error as Error).message}` : ''}.</div>;
  const { rows } = hexRows(data.data_b64, data.offset, maxRows);
  return (
    <div className="fx-hex ui-mono" aria-label={`Bytes ${offset} to ${offset + length - 1}`}>
      {rows.map((r) => <div key={r.off} className="fx-hex__row"><span className="fx-hex__off">{r.off}</span><span>{r.hex}</span><span className="fx-hex__asc">{r.asc}</span></div>)}
      {length > len && <div className="fx-more ui-small ui-muted">… {fmtNum(length - len)} more bytes</div>}
    </div>
  );
}

/** Excerpt of a saved finding (resolved text / chat lines / hex bytes) with its locator + SHA-256. */
export function ExcerptBlock({ cid, finding, compact }: { cid: string; finding: Finding; compact?: boolean }) {
  const ex = finding.excerpt;
  if (!ex) return null;
  const hash = (ex.sha256 as string | undefined) || finding.provenance?.excerpt_sha256 || null;
  let body: ReactNode;
  let locator: string;
  if (ex.type === 'chat') {
    const lines = chatLines(ex);
    locator = `${ex.artifact_ids?.length ?? lines?.length ?? 0} message${(ex.artifact_ids?.length ?? 0) === 1 ? '' : 's'}`;
    body = lines ? <ChatBubbles lines={lines} max={compact ? 3 : undefined} /> : <pre className="fx-quote__text">{ex.text || ''}</pre>;
  } else if (ex.type === 'hex') {
    locator = `bytes ${fmtNum(ex.offset)}–${fmtNum(ex.offset + ex.length - 1)} (${fmtBytes(ex.length)})`;
    body = finding.item_id ? <HexBlock cid={cid} itemId={finding.item_id} offset={ex.offset} length={ex.length} maxRows={compact ? 4 : 16} previewHex={ex.preview_hex as string | undefined} /> : null;
  } else {
    locator = `characters ${fmtNum(ex.start)}–${fmtNum(ex.end)}`;
    const text = (ex.text as string | undefined) ?? '';
    body = <blockquote className={cx('fx-quote__text', compact && 'is-clamped')}>{text || <span className="ui-faint">(empty)</span>}</blockquote>;
  }
  return (
    <div className={cx('fx-quote', `fx-quote--${ex.type}`)}>
      {body}
      <div className="fx-quote__foot">
        <span className="ui-micro ui-muted">{locator}</span>
        <HashValue label="Excerpt SHA-256" value={hash} n={6} />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- provenance

const TIME_LABEL: Record<string, string> = { mtime: 'Modified', ctime: 'Created', atime: 'Accessed', doc_time: 'Document date', sent_at: 'Sent' };

export function ProvenanceTable({ p }: { p: Provenance }) {
  const rows: [string, ReactNode][] = [];
  if (p.vpath) rows.push(['Path', <span className="fx-break">{displayPath(p.vpath)}</span>]);
  if (p.name) rows.push(['Name', p.name]);
  if (p.item_id != null) rows.push(['Item ID', <span className="ui-tnum">{p.item_id}</span>]);
  if (p.size != null) rows.push(['Size', <span className="ui-tnum">{fmtBytes(p.size)} ({fmtNum(p.size)} bytes)</span>]);
  if (p.category || p.mime) rows.push(['Type', [p.category, p.mime].filter(Boolean).join(' · ')]);
  for (const k of ['md5', 'sha1', 'sha256'] as const) {
    if (p[k]) rows.push([k === 'sha1' ? 'SHA-1' : k.toUpperCase().replace('SHA256', 'SHA-256'), <span className="ui-mono fx-break">{p[k]}</span>]);
  }
  for (const [k, v] of Object.entries(p.times || {})) if (v) rows.push([TIME_LABEL[k] ?? k, <span className="ui-tnum">{fmtDate(v)}</span>]);
  if (p.artifact) rows.push(['Artifact', [p.artifact.type, p.artifact.ts ? fmtDate(p.artifact.ts) : null].filter(Boolean).join(' · ')]);
  if (p.locator || p.artifact?.locator) rows.push(['Locator', <span className="ui-mono fx-break">{p.locator || p.artifact?.locator}</span>]);
  if (p.excerpt_sha256) rows.push(['Excerpt SHA-256', <span className="ui-mono fx-break">{p.excerpt_sha256}</span>]);
  if (p.evidence) {
    rows.push(['Evidence', [p.evidence.label, p.evidence.source_root].filter(Boolean).join(' — ')]);
    if (p.evidence.manifest_sha256) rows.push(['Manifest SHA-256', <span className="ui-mono fx-break">{p.evidence.manifest_sha256}</span>]);
  }
  if (p.custodian) rows.push(['Custodian', p.custodian]);
  if (p.captured_at) rows.push(['Captured', <span className="ui-tnum">{fmtDate(p.captured_at)}</span>]);
  if (p.tool_version) rows.push(['Tool', p.tool_version]);
  return (
    <dl className="fx-kv">
      {rows.map(([k, v]) => (
        <div key={k} className="fx-kv__row"><dt>{k}</dt><dd>{v}</dd></div>
      ))}
    </dl>
  );
}
