// PDF pages rendered server-side by PDFium (no PDF plugin, no JavaScript): lazy page images, zoom/fit, page
// navigation, find-in-document with highlight rectangles from the text layer.
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Lock, Search } from 'lucide-react';
import { EmptyState, IconButton, useMeasure } from '../../ui';
import { fmtNum } from '../../lib/format';
import { Banner, ViewerBar, type ViewerCtx } from './ViewerBar';
import { viewerApi } from './api';
import type { PdfFind, PdfPayload } from './types';

const GAP = 12;
const dpr = () => Math.min(2, window.devicePixelRatio || 1);

function PdfPage({ cid, id, n, wPt, hPt, width, hits, active, observe }: {
  cid: string; id: number; n: number; wPt: number; hPt: number; width: number; hits: PdfFind['hits']; active: number | null;
  observe: (el: Element | null, n: number) => void;
}) {
  const height = Math.round((width * hPt) / wPt);
  const [visible, setVisible] = useState(n <= 2);
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || visible) return;
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { setVisible(true); io.disconnect(); } }, { rootMargin: '600px 0px' });
    io.observe(el);
    return () => io.disconnect();
  }, [visible]);
  // dpi needed for crisp output, quantised so zooming re-uses cached renders
  const dpi = Math.max(48, Math.min(300, Math.ceil(((width / wPt) * 72 * dpr()) / 24) * 24));
  return (
    <div className="nv-pdfpage" data-page={n} style={{ width, height }} ref={(el) => { ref.current = el; observe(el, n); }}>
      {visible && <img src={viewerApi.pageUrl(cid, id, n, dpi)} alt={`Page ${n}`} draggable={false} loading="lazy" />}
      {hits.map((h, hi) => h.rects.map((r, ri) => (
        <span key={`${hi}-${ri}`} className={`nv-pdfhit${active === hi ? ' is-cur' : ''}`}
          style={{ left: `${r[0] * 100}%`, top: `${r[1] * 100}%`, width: `${(r[2] - r[0]) * 100}%`, height: `${(r[3] - r[1]) * 100}%` }} />
      )))}
      <span className="nv-pdfpage__n ui-tnum">{n}</span>
    </div>
  );
}

export function PdfView({ p, ctx, cid, q }: { p: PdfPayload; ctx: ViewerCtx; cid: string; q?: string }) {
  const [measureRef, size] = useMeasure<HTMLDivElement>();
  const scroller = useRef<HTMLDivElement | null>(null);
  const [page, setPage] = useState(1);
  const [term, setTerm] = useState(() => (q || '').replace(/["()]/g, '').split(/\s+/).filter((w) => w.length > 2 && !/^(AND|OR|NOT)$/.test(w) && !w.includes(':'))[0] || '');
  const [query, setQuery] = useState(term);
  const [hitIdx, setHitIdx] = useState(0);
  const visible = useRef(new Map<number, number>());
  const io = useMemo(() => new IntersectionObserver((es) => {
    for (const e of es) visible.current.set(Number((e.target as HTMLElement).dataset.page), e.intersectionRatio);
    let best = 1; let br = -1;
    visible.current.forEach((r, n) => { if (r > br) { br = r; best = n; } });
    setPage(best);
  }, { threshold: [0, 0.25, 0.5, 0.75, 1] }), []);
  useEffect(() => () => io.disconnect(), [io]);
  const observe = (el: Element | null) => { if (el) io.observe(el); };

  const find = useQuery({ queryKey: ['case', cid, 'item', p.item_id, 'render', 'find', query], queryFn: () => viewerApi.find(cid, p.item_id, query), enabled: query.trim().length > 0 });
  const hits = find.data?.hits || [];

  if (p.error) {
    return (
      <div className="nv-col">
        <ViewerBar ctx={ctx} zoomable={false} />
        <EmptyState size="sm" icon={<Lock />} title={p.error === 'encrypted' ? 'Password-protected PDF' : 'PDF could not be opened'}
          description={`${p.detail || ''} The Text and Hex tabs still show what was extracted.`} />
      </div>
    );
  }
  const avail = Math.max(200, (size.width || 600) - 2 * GAP - 4);
  const widthOf = (wPt: number) => (ctx.zoom === 'fit' ? avail : Math.round(wPt * (96 / 72) * ctx.zoom));
  const goPage = (n: number) => {
    const el = scroller.current?.querySelector(`[data-page="${n}"]`);
    el?.scrollIntoView({ block: 'start' });
  };
  const goHit = (i: number) => {
    if (!hits.length) return;
    const k = (i + hits.length) % hits.length;
    setHitIdx(k);
    const el = scroller.current?.querySelector(`[data-page="${hits[k].page}"]`) as HTMLElement | null;
    if (el && scroller.current) {
      const r = hits[k].rects[0];
      scroller.current.scrollTo({ top: el.offsetTop + (r ? r[1] * el.offsetHeight : 0) - 80, behavior: 'smooth' });
    }
  };
  const submit = (e: FormEvent) => { e.preventDefault(); setQuery(term.trim()); setHitIdx(0); };
  useEffect(() => { if (hits.length) goHit(0); }, [find.data]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="nv-col">
      <ViewerBar ctx={ctx} fit={p.sizes.length ? avail / (p.sizes[0][0] * 96 / 72) : 1}>
        <span className="nv-pager">
          <IconButton size="sm" variant="ghost" glyph="prev" label="Previous page" disabled={page <= 1} onClick={() => goPage(page - 1)} />
          <span className="ui-tnum">Page {page} / {fmtNum(p.pages)}</span>
          <IconButton size="sm" variant="ghost" glyph="next" label="Next page" disabled={page >= p.pages} onClick={() => goPage(page + 1)} />
        </span>
      </ViewerBar>
      <form className="nv-subbar nv-find" onSubmit={submit} role="search">
        <Search size={14} aria-hidden />
        <input value={term} onChange={(e) => setTerm(e.target.value)} placeholder="Find in document" aria-label="Find in document" />
        {query && find.data && <span className="ui-small ui-muted ui-tnum">{hits.length ? `${hitIdx + 1} of ${hits.length}${find.data.capped ? '+' : ''}` : 'No matches in the text layer'}</span>}
        {find.isFetching && <span className="ui-small ui-muted">Searching…</span>}
        <IconButton size="sm" variant="ghost" glyph="up" label="Previous match" disabled={!hits.length} onClick={() => goHit(hitIdx - 1)} />
        <IconButton size="sm" variant="ghost" glyph="down" label="Next match" disabled={!hits.length} onClick={() => goHit(hitIdx + 1)} />
      </form>
      {p.pages === 0 && <Banner tone="warn">This PDF has no pages.</Banner>}
      <div className="nv-pdf" ref={(el) => { scroller.current = el; measureRef(el); }}>
        {p.sizes.map(([w, h], i) => (
          <PdfPage key={i} cid={cid} id={p.item_id} n={i + 1} wPt={w} hPt={h} width={widthOf(w)} observe={observe}
            hits={hits.filter((x) => x.page === i + 1)} active={hits[hitIdx]?.page === i + 1 ? hits.filter((x) => x.page === i + 1).indexOf(hits[hitIdx]) : null} />
        ))}
      </div>
    </div>
  );
}
