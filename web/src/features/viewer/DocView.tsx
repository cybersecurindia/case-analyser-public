// Documents (DOCX/ODT/RTF/legacy approximations), e-mails and web pages — all rendered from sanitised HTML.
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { AlertTriangle, Code2, FileText, Info, Paperclip, ShieldAlert } from 'lucide-react';
import { Badge, Chip } from '../../ui';
import { fmtBytes } from '../../lib/format';
import { Banner, ViewerBar, zoomNum, type ViewerCtx } from './ViewerBar';
import { SafeFrame, esc, hfBlock } from './SafeFrame';
import { LinesView } from './TextView';
import { viewerApi } from './api';
import type { DocumentPayload, EmailPayload, HtmlPayload } from './types';

const FIDELITY: Record<string, string> = {
  high: 'Native layout', structural: 'Structure view', medium: 'Converted', approximate: 'Text approximation',
};

export function Notices({ items }: { items: string[] }) {
  const [open, setOpen] = useState(false);
  if (!items.length) return null;
  return (
    <div className="nv-notices">
      <button type="button" className="nv-notices__toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Info size={13} aria-hidden /> {items.length === 1 && !open ? items[0] : `${items.length} rendering note${items.length > 1 ? 's' : ''}`}
      </button>
      {open && items.length > 0 && <ul>{items.map((n, i) => <li key={i}>{n}</li>)}</ul>}
    </div>
  );
}

export function DocumentView({ p, ctx }: { p: DocumentPayload; ctx: ViewerCtx }) {
  const zoom = zoomNum(ctx.zoom, 1);
  const metaHtml = useMemo(() => {
    if (!p.meta || !Object.keys(p.meta).length) return '';
    return `<table class="ca-approx" style="margin:0 0 14pt;border-collapse:collapse">${Object.entries(p.meta).map(([k, v]) =>
      `<tr><th style="text-align:left;border:0;padding:1pt 10pt 1pt 0;color:#6b7280;font-weight:500">${esc(k)}</th><td style="border:0;padding:1pt 0">${esc(String(v))}</td></tr>`).join('')}</table><hr style="border:0;border-top:1px solid #d0d5dc;margin:0 0 14pt">`;
  }, [p.meta]);
  const hasSide = p.comments.length > 0 || !!p.revisions?.deleted_text.length;
  return (
    <div className="nv-col">
      <ViewerBar ctx={{ ...ctx, canFit: false }}>
        <Badge tone={p.fidelity === 'approximate' ? 'warn' : 'neutral'} variant="soft" size="sm" caps={false} title={`Fidelity: ${p.fidelity}`}>
          {(p.format || '').toUpperCase()} · {FIDELITY[p.fidelity] || p.fidelity}
        </Badge>
      </ViewerBar>
      {p.banner && <Banner tone="warn"><AlertTriangle size={14} aria-hidden /> <span>{p.banner}</span></Banner>}
      <Notices items={p.notices} />
      <div className="nv-fill">
        <SafeFrame variant="document" zoom={zoom} title={`Rendered document: ${p.name}`}
          html={metaHtml + p.html} header={hfBlock(p.headers)} footer={hfBlock(p.footers, true)} />
      </div>
      {hasSide && (
        <div className="nv-side">
          {p.revisions && p.revisions.deleted_text.length > 0 && (
            <section>
              <h4 className="ui-micro">Deleted text (tracked changes) · {p.revisions.deletions}</h4>
              <ol>{p.revisions.deleted_text.map((t, i) => <li key={i}><del>{t}</del></li>)}</ol>
            </section>
          )}
          {p.comments.length > 0 && (
            <section>
              <h4 className="ui-micro">Comments · {p.comments.length}</h4>
              <ol>{p.comments.map((c, i) => <li key={i}><b>{c.author || 'Unknown'}</b>{c.date && <span className="ui-muted ui-tnum"> · {c.date}</span>}<div>{c.text}</div></li>)}</ol>
            </section>
          )}
        </div>
      )}
    </div>
  );
}

function BlockedNote({ count, list, removed }: { count: number; list: string[]; removed: string[] }) {
  const [open, setOpen] = useState(false);
  if (!count && !removed.length) return null;
  const parts = [];
  if (count) parts.push(`${count} remote resource${count > 1 ? 's' : ''} blocked`);
  if (removed.length) parts.push(`active content disabled (${removed.join(', ')})`);
  return (
    <div className="nv-notices nv-notices--warn">
      <button type="button" className="nv-notices__toggle" aria-expanded={open} onClick={() => setOpen(!open)} disabled={!list.length}>
        <ShieldAlert size={13} aria-hidden /> {parts.join(' · ')} — nothing was loaded from the network
      </button>
      {open && <ul className="nv-urls">{list.map((u, i) => <li key={i} className="ui-mono">{u}</li>)}</ul>}
    </div>
  );
}

export function EmailView({ p, ctx, onOpenItem }: { p: EmailPayload; ctx: ViewerCtx; onOpenItem?: (id: number) => void }) {
  const [mode, setMode] = useState<'html' | 'text'>('html');
  const zoom = zoomNum(ctx.zoom, 1);
  const hdr = (k: string) => p.headers.filter(([h]) => h === k).map(([, v]) => v);
  const rows: [string, string][] = (['From', 'To', 'Cc', 'Bcc', 'Reply-To', 'Date'] as const)
    .flatMap((k) => hdr(k).map((v) => [k, v] as [string, string]));
  const plain = p.body_type === 'text' || (mode === 'text' && p.has_text_alternative);
  const body = mode === 'text' && p.has_text_alternative ? `<pre class="ca-plain">${esc(p.text)}</pre>` : p.html;
  const atts = p.attachments.filter((a) => !a.shown_inline);
  const inline = p.attachments.filter((a) => a.shown_inline).length;
  return (
    <div className="nv-col">
      <ViewerBar ctx={{ ...ctx, canFit: false }}>
        {p.has_text_alternative && (
          <span className="nv-seg" role="group" aria-label="Body version">
            <button type="button" aria-pressed={mode === 'html'} onClick={() => setMode('html')}>HTML</button>
            <button type="button" aria-pressed={mode === 'text'} onClick={() => setMode('text')}>Plain text</button>
          </span>
        )}
      </ViewerBar>
      <div className="nv-mail">
        <div className="nv-mail__subject">{p.subject || '(no subject)'}</div>
        <dl className="nv-mail__grid">
          {rows.map(([k, v], i) => <div key={i} className="nv-mail__row"><dt>{k}</dt><dd className={k === 'Date' ? 'ui-tnum' : undefined}>{v}</dd></div>)}
        </dl>
        {atts.length > 0 && (
          <div className="nv-mail__atts">
            {atts.map((a, i) => (
              <Chip key={i} tone="outline" size="sm" icon={<Paperclip />} onClick={a.item_id && onOpenItem ? () => onOpenItem(a.item_id!) : undefined}
                title={a.item_id ? `Open attachment ${a.name}` : `${a.name} (not extracted as an item)`}>
                {a.name} <span className="ui-muted ui-tnum">{fmtBytes(a.size)}</span>
              </Chip>
            ))}
            {inline > 0 && <span className="ui-small ui-muted">+ {inline} inline image{inline > 1 ? 's' : ''} shown in the body</span>}
          </div>
        )}
      </div>
      <BlockedNote count={p.blocked_count} list={p.blocked} removed={p.removed} />
      <div className={plain ? 'nv-fill' : 'nv-fill nv-fill--paper'}>
        <SafeFrame variant={plain ? 'email-text' : 'email'} zoom={zoom} title={`E-mail body: ${p.subject}`} html={body} />
      </div>
    </div>
  );
}

export function HtmlView({ p, ctx, cid }: { p: HtmlPayload; ctx: ViewerCtx; cid: string }) {
  const [src, setSrc] = useState(false);
  const zoom = zoomNum(ctx.zoom, 1);
  return (
    <div className="nv-col">
      <ViewerBar ctx={{ ...ctx, canFit: false }} zoomable={!src}>
        <span className="nv-seg" role="group" aria-label="HTML view">
          <button type="button" aria-pressed={!src} onClick={() => setSrc(false)}><FileText size={13} aria-hidden /> Page</button>
          <button type="button" aria-pressed={src} onClick={() => setSrc(true)}><Code2 size={13} aria-hidden /> Source</button>
        </span>
      </ViewerBar>
      {!src && <BlockedNote count={p.blocked_count} list={p.blocked} removed={p.removed} />}
      {src ? <HtmlSource cid={cid} id={p.item_id} /> : (
        <div className="nv-fill nv-fill--paper">
          <SafeFrame variant="page" zoom={zoom} title={`Web page (scripts and remote content disabled): ${p.name}`} html={p.html} />
        </div>
      )}
    </div>
  );
}

function HtmlSource({ cid, id }: { cid: string; id: number }) {
  const [offset, setOffset] = useState(0);
  const { data, error } = useQuery({ queryKey: ['case', cid, 'item', id, 'render', 'source', offset], queryFn: () => viewerApi.source(cid, id, offset, 2000) });
  if (error) return <Banner tone="warn">{(error as Error).message}</Banner>;
  if (!data) return <div className="nv-loading" />;
  return <LinesView p={data} onPage={setOffset} wrap />;
}
