// Presentations: slides re-drawn from their shapes (positions as fractions of the slide; font sizes in container
// units so the same markup scales for thumbnails and full cards), speaker notes, thumbnail strip.
import { useRef, useState, type CSSProperties } from 'react';
import { BarChart3, EyeOff, StickyNote } from 'lucide-react';
import { Badge, cx, useMeasure } from '../../ui';
import { ViewerBar, type ViewerCtx } from './ViewerBar';
import { Notices } from './DocView';
import type { Slide, SlideShape, SlidesPayload } from './types';

const ROLE_PT: Record<string, number> = { title: 40, subtitle: 24, body: 20 };

function Shape({ s, width }: { s: SlideShape; width: number }) {
  const box: CSSProperties = {
    left: `${s.x * 100}%`, top: `${s.y * 100}%`, width: `${s.w * 100}%`, height: `${s.h * 100}%`,
    transform: s.rot ? `rotate(${s.rot}deg)` : undefined, background: s.fill || undefined,
    border: s.line ? `1px solid ${s.line}` : undefined,
  };
  if (s.type === 'picture') {
    return s.src?.startsWith('data:')
      ? <img className="nv-shape nv-shape--pic" style={box} src={s.src} alt={s.label || ''} draggable={false} />
      : <div className="nv-shape nv-shape--ph" style={box}><span>Picture ({s.src?.replace('ca-unsupported:', '') || 'unknown'}) not displayable</span></div>;
  }
  if (s.type === 'chart') {
    return <div className="nv-shape nv-shape--ph" style={box}><BarChart3 aria-hidden /><span>Chart{s.label ? `: ${s.label}` : ''}{s.series?.length ? ` (${s.series.join(', ')})` : ''} — not drawn</span></div>;
  }
  if (s.type === 'table') {
    return (
      <div className="nv-shape nv-shape--table" style={{ ...box, height: 'auto', minHeight: box.height, fontSize: `${(12 * 12700 / width) * 100}cqw` }}>
        <table><tbody>{(s.rows || []).map((r, i) => <tr key={i} className={i === 0 && s.first_row ? 'is-head' : undefined}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody></table>
      </div>
    );
  }
  const defPt = ROLE_PT[s.role || ''] ?? 18;
  const defSz = (defPt * 12700) / width;
  return (
    <div className={cx('nv-shape nv-shape--text', s.role && `is-${s.role}`, s.valign && `va-${s.valign}`)} style={{ ...box, fontSize: `${defSz * 100}cqw` }}>
      <div className="nv-shape__tf">
        {(s.paras || []).map((p, i) => {
          const text = p.runs.map((r) => r.t).join('');
          const first = p.runs[0];
          return (
            <p key={i} className={cx((p.bullet ?? s.role === 'body') && text.trim() && 'is-bullet')} style={{
              textAlign: (p.align as CSSProperties['textAlign']) || undefined, marginLeft: p.level ? `${p.level * 4}cqw` : undefined,
              fontSize: first?.sz ? `${first.sz * 100}cqw` : p.dsz ? `${p.dsz * 100}cqw` : undefined,
            }}>
              {p.runs.length === 0 ? '\u00a0' : p.runs.map((r, j) => (
                <span key={j} style={{
                  fontWeight: r.b ? 700 : undefined, fontStyle: r.i ? 'italic' : undefined, textDecoration: r.u ? 'underline' : undefined,
                  color: r.c || undefined, fontSize: r.sz && j > 0 && r.sz !== first?.sz ? `${r.sz * 100}cqw` : undefined,
                }}>{r.t}</span>
              ))}
            </p>
          );
        })}
      </div>
    </div>
  );
}

export function SlideCanvas({ slide, w, h, className }: { slide: Slide; w: number; h: number; className?: string }) {
  return (
    <div className={cx('nv-slide', className)} style={{ aspectRatio: `${w} / ${h}`, background: slide.bg || undefined }}>
      {slide.shapes.map((s, i) => <Shape key={i} s={s} width={w} />)}
    </div>
  );
}

export function SlidesView({ p, ctx }: { p: SlidesPayload; ctx: ViewerCtx }) {
  const [cur, setCur] = useState(1);
  const refs = useRef(new Map<number, HTMLElement>());
  const go = (i: number) => { setCur(i); refs.current.get(i)?.scrollIntoView({ block: 'start', behavior: 'smooth' }); };
  const [measure, box] = useMeasure<HTMLDivElement>();
  const ratio = p.width / p.height;
  // fit = whole slide visible (header + slide inside the scroll area)
  const fitW = Math.max(240, Math.min((box.width || 800) - 28, ((box.height || 600) - 52) * ratio));
  const width = Math.round(ctx.zoom === 'fit' ? fitW : 880 * ctx.zoom);
  return (
    <div className="nv-col">
      <ViewerBar ctx={ctx} fit={fitW / 880}>
        <span className="ui-small ui-muted ui-tnum nv-bar__meta">PPTX · {p.slides.length} slide{p.slides.length === 1 ? '' : 's'}</span>
      </ViewerBar>
      <Notices items={p.notices} />
      <div className="nv-slides">
        <nav className="nv-thumbs" aria-label="Slides">
          {p.slides.map((s) => (
            <button key={s.index} type="button" className={cx('nv-thumb', cur === s.index && 'is-cur')} onClick={() => go(s.index)} aria-current={cur === s.index} title={s.title || `Slide ${s.index}`}>
              <span className="nv-thumb__n ui-tnum">{s.index}</span>
              <SlideCanvas slide={s} w={p.width} h={p.height} className={s.hidden ? 'is-hidden' : undefined} />
            </button>
          ))}
        </nav>
        <div className="nv-slides__main" ref={measure} onScroll={(e) => {
          const top = (e.currentTarget as HTMLElement).getBoundingClientRect().top;
          let best = cur; let bd = Infinity;
          refs.current.forEach((el, i) => { const d = Math.abs(el.getBoundingClientRect().top - top - 8); if (d < bd) { bd = d; best = i; } });
          if (best !== cur) setCur(best);
        }}>
          {p.slides.map((s) => (
            <article key={s.index} className="nv-slidecard" style={{ width }} ref={(el) => { if (el) refs.current.set(s.index, el); else refs.current.delete(s.index); }}>
              <header>
                <span className="ui-tnum">Slide {s.index}</span>
                {s.title && <b className="ui-ellipsis">{s.title}</b>}
                <span className="nv-push" />
                {s.hidden && <Badge tone="warn" variant="soft" size="sm" icon={<EyeOff size={11} />}>Hidden</Badge>}
                <span className="ui-small ui-muted">{s.layout}</span>
              </header>
              <SlideCanvas slide={s} w={p.width} h={p.height} />
              {s.notes && <div className="nv-notes"><StickyNote size={13} aria-hidden /><div><b className="ui-micro">Speaker notes</b><p>{s.notes}</p></div></div>}
            </article>
          ))}
        </div>
      </div>
    </div>
  );
}
