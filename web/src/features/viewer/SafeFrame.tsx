// Sandboxed iframe for sanitised, DERIVED HTML (documents, e-mail bodies, web pages).
// Defence in depth on top of the server-side allowlist sanitiser: `sandbox=""` (no scripts, no same-origin, no forms,
// no navigation, no pop-ups) + a CSP that forbids every network load (only data: images and inline styles).
import { useEffect, useMemo, useState } from 'react';

export type FrameVariant = 'document' | 'email' | 'email-text' | 'page';

const CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; form-action 'none'";

function tokens() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n: string, d: string) => cs.getPropertyValue(n).trim() || d;
  return { surround: v('--canvas-2', '#eef0f3'), font: v('--font-ui', 'system-ui, sans-serif'), mono: v('--font-mono', 'ui-monospace, monospace'),
    card: v('--card', '#fff'), ink: v('--ink', '#1f2328') };
}

/** Re-render when the app theme changes (the iframe cannot see the app's CSS variables). */
export function useThemeKey(): string {
  const [k, setK] = useState(() => document.documentElement.dataset.theme || 'light');
  useEffect(() => {
    const mo = new MutationObserver(() => setK(document.documentElement.dataset.theme || 'light'));
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-density'] });
    return () => mo.disconnect();
  }, []);
  return k;
}

// Paper colours inside the frame are the document's own (white page, dark text) in both themes — documented
// exception to the token rule, like --ax-paper in DetailPane.css.
function css(variant: FrameVariant, zoom: number, t: ReturnType<typeof tokens>): string {
  const common = `
    .ca-blocked{display:inline-block;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:middle;
      border:1px dashed #c2410c;background:#fff7ed;color:#9a3412;font:11px/1.5 ${t.font};padding:1px 6px;border-radius:4px;margin:1px 0}
    .ca-blocked code{font:10.5px ${t.mono};color:#7c2d12}
    a[data-href]{color:#3730a3;text-decoration:underline;cursor:help}
    img{max-width:100%;height:auto}
    pre.ca-plain{white-space:pre-wrap;word-wrap:break-word;font:13px/1.55 ${t.mono};margin:0}
    mark{background:#fde047;color:#111}
    .ca-ctl{display:inline-block;min-width:4em;min-height:1.2em;padding:1px 6px;margin:1px 2px;border:1px solid #9aa3ad;border-radius:3px;
      background:#f8f9fa;color:#333;font:13px/1.35 ${t.font};vertical-align:middle;cursor:not-allowed}
    .ca-ctl--button{background:#e9ecef;min-width:0}
    .ca-ctl--check{min-width:0;border:0;background:none;padding:0}
    .ca-ctl--option{border:0;margin:0;padding:0;background:none;min-width:0}
    .ca-ctl--select .ca-ctl--option:not(:first-child){display:none}
    .ca-ctl--select::after{content:' \\25BE';color:#666}
    .ca-ctl--textarea{display:block;white-space:pre-wrap;min-height:2.6em;max-width:100%}`;
  if (variant === 'document') {
    return `${common}
    html{background:${t.surround};}
    body{margin:0;padding:clamp(8px,3vw,28px) clamp(6px,2.5vw,28px);}
    .ca-page{zoom:${zoom};box-sizing:border-box;max-width:816px;margin:0 auto;background:#fff;color:#1f2328;
      padding:clamp(20px,7vw,72px) clamp(18px,8vw,84px);box-shadow:0 1px 3px rgba(0,0,0,.12),0 6px 24px rgba(0,0,0,.08);
      font:11pt/1.5 Calibri,Carlito,'Segoe UI',${t.font};min-height:400px;overflow-wrap:anywhere}
    .ca-page h1{font-size:16pt;margin:18pt 0 6pt;color:#1f3864;font-weight:600}
    .ca-page h1.doc-title{font-size:24pt;color:#111;border-bottom:1px solid #c9ced6;padding-bottom:4pt;margin-top:0}
    .ca-page h2{font-size:13pt;margin:14pt 0 4pt;color:#2f5496;font-weight:600}
    .ca-page h3,.ca-page h4,.ca-page h5,.ca-page h6{font-size:12pt;margin:12pt 0 4pt;color:#1f3864}
    .ca-page p{margin:0 0 8pt}
    .ca-page p.doc-subtitle{color:#5a5a5a;font-size:13pt}
    .ca-page table{border-collapse:collapse;margin:6pt 0 10pt;max-width:100%}
    .ca-page td,.ca-page th{border:1px solid #9aa3ad;padding:3pt 6pt;vertical-align:top}
    .ca-page td>p:last-child,.ca-page th>p:last-child,.ca-page li>p:last-child{margin-bottom:0}
    .ca-page blockquote{margin:8pt 18pt;color:#404040;font-style:italic;border-left:3px solid #c9ced6;padding-left:10pt}
    .ca-page sup{color:#3730a3;font-size:8pt}
    .ca-hf{font-size:9pt;color:#6b7280;border-bottom:1px dashed #d0d5dc;margin:-24pt 0 16pt;padding-bottom:4pt;white-space:pre-wrap}
    .ca-hf.ft{border-bottom:0;border-top:1px dashed #d0d5dc;margin:24pt 0 -24pt;padding:4pt 0 0}
    .ca-approx{font-family:${t.font};font-size:10.5pt}`;
  }
  if (variant === 'email' || variant === 'email-text') {
    // plain-text bodies carry no author styling, so they follow the app theme; HTML bodies keep their own paper
    const bg = variant === 'email-text' ? t.card : '#fff';
    const ink = variant === 'email-text' ? t.ink : '#1f2328';
    return `${common}
    html{background:${bg}}
    body{margin:0;padding:14px 18px;color:${ink};font:14px/1.5 ${t.font};zoom:${zoom};overflow-wrap:anywhere}
    pre.ca-plain{font:14px/1.55 ${t.font}}
    ${variant === 'email-text' ? 'a[data-href]{color:inherit}' : ''}`;
  }
  return `${common}
    html{background:#fff}
    body{margin:8px;color:#000;font:16px/1.35 'Times New Roman',serif;zoom:${zoom}}`;
}

export function buildSrcDoc(html: string, variant: FrameVariant, zoom: number, header = '', footer = ''): string {
  const t = tokens();
  const body = variant === 'document' ? `<div class="ca-page">${header}${html}${footer}</div>` : html;
  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${CSP}">`
    + `<meta name="referrer" content="no-referrer"><style>${css(variant, zoom, t)}</style></head><body>${body}</body></html>`;
}

export function SafeFrame({ html, variant, zoom, title, header, footer, className }: {
  html: string; variant: FrameVariant; zoom: number; title: string; header?: string; footer?: string; className?: string;
}) {
  const theme = useThemeKey();
  const doc = useMemo(() => buildSrcDoc(html, variant, zoom, header, footer), [html, variant, zoom, header, footer, theme]); // eslint-disable-line react-hooks/exhaustive-deps
  return <iframe className={className || 'nv-frame'} title={title} sandbox="" referrerPolicy="no-referrer" srcDoc={doc} />;
}

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!));
export const hfBlock = (texts: string[], footer = false) =>
  texts.length ? `<div class="ca-hf${footer ? ' ft' : ''}" title="${footer ? 'Footer' : 'Header'}">${texts.map(esc).join('<br>')}</div>` : '';
export { esc };
