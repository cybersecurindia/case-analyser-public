// Redaction: draw rectangles on rendered pages, or search the text layer and accept the proposed boxes.
// Boxes are stored as data; the burn-in (server side) rasterises every redacted page, so nothing under a box survives.
import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Eye, FileDown, Search, Trash2 } from 'lucide-react';
import { Button, Checkbox, EmptyState, PillSelect, Skeleton, Toggle, useToast } from '../../ui';
import { qk } from '../../lib/hooks';
import { REASONS, errText, rapi } from './api';
import type { Box, FindResult, Redaction, RedactionReason, ReviewItem } from './api';

const WIDTH = 1100;

export function Redactor({ cid, item, onChanged }: { cid: string; item: ReviewItem; onChanged: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const key = qk.sub(cid, 'review', 'rendition', item.id);
  const q = useQuery({ queryKey: key, queryFn: () => rapi.rendition(cid, item.id) });
  const [reason, setReason] = useState<RedactionReason>('Privileged');
  const [note, setNote] = useState('');
  const [term, setTerm] = useState('');
  const [regex, setRegex] = useState(false);
  const [found, setFound] = useState<FindResult | null>(null);
  const [preview, setPreview] = useState(false);
  const [sel, setSel] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [ver, setVer] = useState(0);
  useEffect(() => { setFound(null); setSel(null); setPreview(false); setTerm(''); }, [item.id]);
  const boxes = q.data?.redactions || [];
  const apply = (list: Redaction[]) => { qc.setQueryData(key, (d: typeof q.data) => (d ? { ...d, redactions: list } : d)); setVer((v) => v + 1); onChanged(); };
  const fail = (title: string) => (e: unknown) => toast.show({ title, description: errText(e), tone: 'alert' });
  const add = async (bx: Box[], origin: 'manual' | 'search') => {
    if (reason === 'Other' && !note.trim()) { toast.show({ title: 'Add a note for the reason “Other”', tone: 'warn' }); return; }
    setBusy(true);
    try { apply(await rapi.addRedactions(cid, item.id, { boxes: bx, reason, note: note.trim() || undefined, origin, term: origin === 'search' ? term : undefined })); if (origin === 'search') setFound(null); }
    catch (e) { fail('Redaction was not saved')(e); } finally { setBusy(false); }
  };
  const remove = async (id: number) => { try { apply(await rapi.deleteRedaction(cid, id)); setSel(null); } catch (e) { fail('Could not remove the redaction')(e); } };
  const find = async () => {
    if (!term.trim()) return;
    setBusy(true);
    try {
      const r = await rapi.findRedactions(cid, item.id, { term, regex });
      setFound(r);
      if (!r.matches) toast.show({ title: r.has_text_layer ? 'No matches on the pages' : 'This document has no text layer', description: r.has_text_layer ? undefined : 'Scanned pages and pictures can only be redacted by drawing boxes.', tone: 'info' });
    } catch (e) { fail('Search failed')(e); } finally { setBusy(false); }
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if ((e.key === 'Delete' || e.key === 'Backspace') && sel != null && !(e.target as HTMLElement).closest('input,textarea')) { e.preventDefault(); void remove(sel); } };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });
  if (q.isError) return <EmptyState title="This document cannot be rendered for redaction" description={errText(q.error)} />;
  if (!q.data) return <div className="rv-pad"><Skeleton variant="rect" height={600} /></div>;
  const selected = boxes.find((b) => b.id === sel);
  return (
    <div className="rv-redact">
      <div className="rv-redact__tools">
        <PillSelect label="Redaction reason" size="sm" value={reason} onChange={setReason} options={REASONS.map((r) => ({ value: r, label: r }))} />
        <input className="rv-input rv-input--sm" style={{ width: 170 }} value={note} onChange={(e) => setNote(e.target.value)} placeholder={reason === 'Other' ? 'Note (required)' : 'Note (optional)'} aria-label="Redaction note" />
        <span className="rv-sep" />
        <form className="rv-row" onSubmit={(e) => { e.preventDefault(); void find(); }}>
          <input className="rv-input rv-input--sm" style={{ width: 190 }} value={term} onChange={(e) => setTerm(e.target.value)} placeholder={regex ? 'Regular expression…' : 'Find text to redact…'} aria-label="Find text to redact" />
          <Checkbox checked={regex} onChange={setRegex} label="Regex" />
          <Button size="sm" type="submit" loading={busy} disabled={!term.trim()} leadingIcon={<Search size={13} aria-hidden="true" />}>Find</Button>
        </form>
        {found && found.matches > 0 && <><Button size="sm" variant="primary" onClick={() => add(found.boxes.map(({ page, x0, y0, x1, y1 }) => ({ page, x0, y0, x1, y1 })), 'search')}>Redact {found.matches} match{found.matches === 1 ? '' : 'es'}</Button><Button size="sm" variant="ghost" onClick={() => setFound(null)}>Dismiss</Button></>}
        <span style={{ flex: 1 }} />
        {selected && <Button size="sm" variant="danger" leadingIcon={<Trash2 size={13} aria-hidden="true" />} onClick={() => remove(selected.id)}>Remove box</Button>}
        <Toggle size="sm" checked={preview} onChange={setPreview} label={<><Eye size={13} aria-hidden="true" /> Burned-in preview</>} />
        <a className="ui-btn ui-btn--secondary ui-btn--sm" href={rapi.pdfUrl(cid, item.id, true)} target="_blank" rel="noreferrer"><FileDown size={13} aria-hidden="true" /><span className="ui-btn__label">Redacted PDF</span></a>
      </div>
      <div className="rv-note rv-small">
        {q.data.derived ? <><strong>Derived copy.</strong> {q.data.note} </> : 'Pages of the original PDF. '}
        Drag on a page to draw a box. The original is never changed; redacted pages are replaced by images in the redacted copy. {boxes.length} box{boxes.length === 1 ? '' : 'es'} on this document.
      </div>
      <div className="rv-pages ui-scroll">
        {q.data.pages.map((p, i) => (
          <Page key={`${item.id}-${i}`} n={i + 1} ratio={p.w / p.h} src={rapi.pageUrl(cid, item.id, i + 1, WIDTH, preview, ver)} preview={preview}
            boxes={boxes.filter((b) => b.page === i + 1)} proposals={(found?.boxes || []).filter((b) => b.page === i + 1)} selected={sel} onSelect={setSel}
            onDraw={(b) => add([{ page: i + 1, ...b }], 'manual')} />
        ))}
      </div>
    </div>
  );
}

type Rect = { x0: number; y0: number; x1: number; y1: number };
const style = (b: Rect) => ({ left: `${b.x0 * 100}%`, top: `${b.y0 * 100}%`, width: `${(b.x1 - b.x0) * 100}%`, height: `${(b.y1 - b.y0) * 100}%` });

function Page({ n, ratio, src, preview, boxes, proposals, selected, onSelect, onDraw }: {
  n: number; ratio: number; src: string; preview: boolean; boxes: Redaction[]; proposals: Rect[]; selected: number | null;
  onSelect: (id: number | null) => void; onDraw: (b: Rect) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<Rect | null>(null);
  const pos = (e: React.PointerEvent) => { const r = (ref.current as HTMLDivElement).getBoundingClientRect(); return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) }; };
  return (
    <div className="rv-page-wrap">
      <div ref={ref} className={`rv-pagebox${preview ? '' : ' is-draw'}`} style={{ aspectRatio: String(ratio) }}
        onPointerDown={(e) => { if (preview || e.button !== 0 || (e.target as HTMLElement).dataset.box) return; const p = pos(e); (e.currentTarget as HTMLDivElement).setPointerCapture(e.pointerId); onSelect(null); setDrag({ x0: p.x, y0: p.y, x1: p.x, y1: p.y }); }}
        onPointerMove={(e) => { if (drag) { const p = pos(e); setDrag({ ...drag, x1: p.x, y1: p.y }); } }}
        onPointerUp={() => { if (!drag) return; const b = { x0: Math.min(drag.x0, drag.x1), y0: Math.min(drag.y0, drag.y1), x1: Math.max(drag.x0, drag.x1), y1: Math.max(drag.y0, drag.y1) }; setDrag(null); if (b.x1 - b.x0 > 0.006 && b.y1 - b.y0 > 0.004) onDraw(b); }}>
        <img src={src} alt={`Page ${n}`} loading="lazy" draggable={false} />
        {!preview && boxes.map((b) => <button key={b.id} type="button" data-box="1" className={`rv-box${selected === b.id ? ' is-sel' : ''}`} style={style(b)} title={`${b.reason}${b.note ? ` — ${b.note}` : ''}${b.created_by ? ` (${b.created_by})` : ''}`} aria-label={`Redaction: ${b.reason}`} onClick={() => onSelect(b.id)}><span data-box="1">{b.reason}</span></button>)}
        {!preview && proposals.map((b, i) => <div key={i} className="rv-box rv-box--prop" style={style(b)} />)}
        {drag && <div className="rv-box rv-box--drag" style={style({ x0: Math.min(drag.x0, drag.x1), y0: Math.min(drag.y0, drag.y1), x1: Math.max(drag.x0, drag.x1), y1: Math.max(drag.y0, drag.y1) })} />}
      </div>
      <div className="rv-muted rv-small">Page {n}</div>
    </div>
  );
}
