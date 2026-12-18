// SVG charts for a pivot (bar / stacked / line / heat matrix) drawn with the design-system tokens
// (--series-1…8 categorical order, --heat-0…5 sequential ramp, text in --ink inks). Kept as plain SVG so the
// examiner can export exactly what is on screen as PNG (see svgToPng).
import { forwardRef, useState } from 'react';
import { heatLevel, niceTicks } from '../../components/charts';
import { fmtBytes, fmtCompact, fmtNum } from '../../lib/format';
import type { ChartKind, Pivot } from './api';

const MAX_SERIES = 7;                 // + "Other" = 8 categorical slots, never cycled
const TIME = new Set(['year', 'month', 'week', 'day']);
export const seriesColor = (i: number) => `var(--series-${Math.min(i, 7) + 1})`;

export interface Series { key: string; label: string; color: string; values: number[]; other?: boolean }

/** Column series in fixed order (by column total), folding the tail into "Other". */
export function seriesOf(p: Pivot): Series[] {
  if (!p.col_dim) return [{ key: '__all', label: p.measure_label, color: seriesColor(0), values: p.values.map((r) => r[0] ?? 0) }];
  const order = p.cols.map((c, i) => ({ c, i }));
  const head = order.slice(0, MAX_SERIES);
  const tail = order.slice(MAX_SERIES);
  const out: Series[] = head.map(({ c, i }, n) => ({ key: c.key, label: c.label, color: seriesColor(n), values: p.values.map((r) => r[i] ?? 0) }));
  if (tail.length) out.push({ key: '__other', label: `Other (${tail.length})`, color: 'var(--series-8)', other: true, values: p.values.map((r) => tail.reduce((s, { i }) => s + (r[i] ?? 0), 0)) });
  return out;
}

export interface PivotChartProps { pivot: Pivot; kind: ChartKind; width: number; onCell?: (row: string, col: string | null) => void }

export const PivotChart = forwardRef<SVGSVGElement, PivotChartProps>(function PivotChart({ pivot: p, kind, width, onCell }, ref) {
  const [hover, setHover] = useState<string | null>(null);
  const fmt = (v: number) => (p.measure === 'bytes' ? fmtBytes(v) : fmtNum(v));
  const fmtAxis = (v: number) => (p.measure === 'bytes' ? fmtBytes(v) : fmtCompact(v));
  const series = seriesOf(p);
  const rows = p.rows;
  const W = Math.max(320, width);
  if (!rows.length) return <svg ref={ref} width={W} height={60} className="db-svg" role="img" aria-label="No data"><text x={12} y={34} className="db-axis">No data</text></svg>;

  if (kind === 'heat' && p.col_dim) {
    const cols = p.cols;
    const labelW = Math.min(220, Math.max(90, ...rows.map((r) => r.label.length * 6.6)));
    const topH = 74;
    const cw = Math.max(26, Math.min(120, (W - labelW - 16) / cols.length));
    const HW = Math.min(W, labelW + cols.length * cw + 70);
    const ch = 24;
    const max = Math.max(1, ...p.values.flat());
    const H = topH + rows.length * ch + 10;
    return (
      <svg ref={ref} width={HW} height={H} className="db-svg" role="img" aria-label={`${p.measure_label} by ${p.row_label} and ${p.col_label} (heat matrix)`}>
        {cols.map((c, j) => (
          <text key={c.key} className="db-axis" transform={`translate(${labelW + j * cw + cw / 2},${topH - 6}) rotate(-45)`} textAnchor="start">{c.label.length > 16 ? `${c.label.slice(0, 15)}…` : c.label}</text>
        ))}
        {rows.map((r, i) => (
          <g key={r.key}>
            <text x={labelW - 8} y={topH + i * ch + ch / 2 + 4} textAnchor="end" className="db-axis">{r.label.length > 30 ? `${r.label.slice(0, 29)}…` : r.label}</text>
            {cols.map((c, j) => {
              const v = p.values[i][j] ?? 0;
              const lvl = heatLevel(v, max);
              return (
                <g key={c.key} className="db-hit" onClick={() => v && onCell?.(r.key, c.key)}>
                  <rect x={labelW + j * cw + 1} y={topH + i * ch + 1} width={cw - 2} height={ch - 2} rx={4} style={{ fill: `var(--heat-${lvl})` }} />
                  {v > 0 && cw >= 34 && <text x={labelW + j * cw + cw / 2} y={topH + i * ch + ch / 2 + 4} textAnchor="middle" className={`db-cellval ${lvl >= 3 ? 'is-dark' : ''}`}>{fmtAxis(v)}</text>}
                  <title>{`${r.label} · ${c.label}: ${fmt(v)}`}</title>
                </g>
              );
            })}
          </g>
        ))}
      </svg>
    );
  }

  const stacked = kind === 'stacked' && series.length > 1;
  const totals = rows.map((r, i) => (stacked ? series.reduce((s, x) => s + x.values[i], 0) : r.total));
  const vertical = kind === 'line' || TIME.has(p.row_dim ?? '') || rows.length > 40;

  if (kind === 'line' || vertical) {
    const left = 56, right = 12, top = 14, bottom = 46;
    const H = 320;
    const plotW = W - left - right, plotH = H - top - bottom;
    const lineSeries = kind === 'line' ? series : stacked ? series : [{ key: '__t', label: p.measure_label, color: seriesColor(0), values: totals }];
    const max = Math.max(1, ...(kind === 'line' ? lineSeries.flatMap((s) => s.values) : totals));
    const ticks = niceTicks(max, 4);
    const top_ = ticks[ticks.length - 1] || 1;
    const y = (v: number) => top + plotH - (v / top_) * plotH;
    const step = plotW / rows.length;
    const bw = Math.max(2, Math.min(36, step - 2));
    const every = Math.max(1, Math.ceil(rows.length / Math.floor(plotW / 64)));
    return (
      <svg ref={ref} width={W} height={H} className="db-svg" role="img" aria-label={`${p.measure_label} by ${p.row_label}${p.col_dim ? ` and ${p.col_label}` : ''}`}>
        {ticks.map((t) => (
          <g key={t}><line x1={left} x2={W - right} y1={y(t)} y2={y(t)} className="db-grid" /><text x={left - 6} y={y(t) + 4} textAnchor="end" className="db-axis">{fmtAxis(t)}</text></g>
        ))}
        {rows.map((r, i) => (i % every === 0 ? <text key={r.key} x={left + i * step + step / 2} y={H - bottom + 16} textAnchor="middle" className="db-axis">{r.label.length > 12 ? `${r.label.slice(0, 11)}…` : r.label}</text> : null))}
        {kind === 'line' ? lineSeries.map((s) => {
          const pts = s.values.map((v, i) => `${left + i * step + step / 2},${y(v)}`).join(' ');
          return (
            <g key={s.key} opacity={hover && hover !== s.key ? 0.25 : 1}>
              <polyline points={pts} style={{ stroke: s.color }} className="db-line" />
              {s.values.map((v, i) => (
                <circle key={i} cx={left + i * step + step / 2} cy={y(v)} r={rows.length > 60 ? 0 : 4} style={{ fill: s.color }} className="db-dot">
                  <title>{`${rows[i].label} · ${s.label}: ${fmt(v)}`}</title>
                </circle>
              ))}
              {s.values.map((v, i) => <rect key={`h${i}`} x={left + i * step} y={top} width={step} height={plotH} className="db-hitzone" onClick={() => onCell?.(rows[i].key, s.other || s.key === '__all' ? null : s.key)}><title>{`${rows[i].label} · ${s.label}: ${fmt(v)}`}</title></rect>)}
            </g>
          );
        }) : rows.map((r, i) => {
          let acc = 0;
          return (
            <g key={r.key}>
              {lineSeries.map((s) => {
                const v = s.values[i];
                if (!v) return null;
                const y0 = y(acc), y1 = y(acc + v);
                acc += v;
                return (
                  <rect key={s.key} className="db-hit" x={left + i * step + (step - bw) / 2} y={y1} width={bw} height={Math.max(1, y0 - y1 - (stacked ? 2 : 0))} rx={Math.min(4, bw / 2)}
                    style={{ fill: s.color }} opacity={hover && hover !== s.key ? 0.25 : 1} onClick={() => onCell?.(r.key, stacked && !('other' in s && s.other) ? s.key : null)}>
                    <title>{`${r.label}${stacked ? ` · ${s.label}` : ''}: ${fmt(v)}`}</title>
                  </rect>
                );
              })}
            </g>
          );
        })}
        <line x1={left} x2={W - right} y1={y(0)} y2={y(0)} className="db-base" />
        {(stacked || (kind === 'line' && series.length > 1)) && <Legend series={series} x={left} y={H - 12} width={plotW} onHover={setHover} />}
      </svg>
    );
  }

  // horizontal bars (categorical rows)
  const labelW = Math.min(240, Math.max(90, ...rows.map((r) => Math.min(34, r.label.length) * 6.6)));
  const valW = 70, bh = 16, gap = 8, top = 6;
  const legendH = stacked ? 26 : 0;
  const H = top + rows.length * (bh + gap) + legendH + 4;
  const plotW = W - labelW - valW - 12;
  const max = Math.max(1, ...totals);
  return (
    <svg ref={ref} width={W} height={H} className="db-svg" role="img" aria-label={`${p.measure_label} by ${p.row_label}`}>
      {rows.map((r, i) => {
        const yy = top + i * (bh + gap);
        let acc = 0;
        const parts = stacked ? series.map((s) => ({ s, v: s.values[i] })) : [{ s: series[0], v: totals[i] }];
        return (
          <g key={r.key}>
            <text x={labelW - 8} y={yy + bh / 2 + 4} textAnchor="end" className="db-axis db-axis--row">{r.label.length > 34 ? `${r.label.slice(0, 33)}…` : r.label}</text>
            {parts.map(({ s, v }) => {
              if (!v) return null;
              const x0 = labelW + (acc / max) * plotW;
              const w = (v / max) * plotW;
              acc += v;
              return (
                <rect key={s.key} className="db-hit" x={x0} y={yy} width={Math.max(1, w - (stacked ? 2 : 0))} height={bh} rx={4} style={{ fill: stacked ? s.color : seriesColor(0) }}
                  opacity={hover && hover !== s.key ? 0.25 : 1} onClick={() => onCell?.(r.key, stacked && !s.other ? s.key : null)}>
                  <title>{`${r.label}${stacked ? ` · ${s.label}` : ''}: ${fmt(v)}`}</title>
                </rect>
              );
            })}
            <text x={labelW + (totals[i] / max) * plotW + 6} y={yy + bh / 2 + 4} className="db-val">{fmt(totals[i])}</text>
          </g>
        );
      })}
      {stacked && <Legend series={series} x={labelW} y={H - 10} width={plotW + valW} onHover={setHover} />}
    </svg>
  );
});

function Legend({ series, x, y, width, onHover }: { series: Series[]; x: number; y: number; width: number; onHover: (k: string | null) => void }) {
  let cx = x;
  let cy = y;
  return (
    <g className="db-legend">
      {series.map((s) => {
        const w = Math.min(150, 18 + s.label.length * 6.4);
        if (cx + w > x + width) { cx = x; cy += 16; }
        const g = (
          <g key={s.key} transform={`translate(${cx},${cy})`} onMouseEnter={() => onHover(s.key)} onMouseLeave={() => onHover(null)}>
            <rect x={0} y={-8} width={10} height={10} rx={3} style={{ fill: s.color }} />
            <text x={14} y={1} className="db-axis">{s.label.length > 20 ? `${s.label.slice(0, 19)}…` : s.label}</text>
          </g>
        );
        cx += w;
        return g;
      })}
    </g>
  );
}

/** Rasterise an on-screen SVG to PNG (computed token colours and fonts inlined), as base64 data URL. */
export async function svgToPng(svg: SVGSVGElement, scale = 2): Promise<string> {
  const clone = svg.cloneNode(true) as SVGSVGElement;
  const src = svg.querySelectorAll('*');
  const dst = clone.querySelectorAll('*');
  src.forEach((el, i) => {
    const cs = getComputedStyle(el);
    const d = dst[i] as SVGElement;
    for (const prop of ['fill', 'stroke', 'stroke-width', 'stroke-dasharray', 'opacity', 'font-family', 'font-size', 'font-weight']) {
      const v = cs.getPropertyValue(prop);
      if (v) d.style.setProperty(prop, v);
    }
  });
  const W = svg.width.baseVal.value, H = svg.height.baseVal.value;
  clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
  const bg = getComputedStyle(svg.closest('.ui-card') ?? document.body).backgroundColor || '#ffffff';
  const xml = new XMLSerializer().serializeToString(clone);
  const img = new Image();
  const url = URL.createObjectURL(new Blob([xml], { type: 'image/svg+xml;charset=utf-8' }));
  try {
    await new Promise<void>((res, rej) => { img.onload = () => res(); img.onerror = () => rej(new Error('Chart could not be rendered')); img.src = url; });
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(W * scale);
    canvas.height = Math.round(H * scale);
    const ctx = canvas.getContext('2d')!;
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.scale(scale, scale);
    ctx.drawImage(img, 0, 0, W, H);
    return canvas.toDataURL('image/png');
  } finally { URL.revokeObjectURL(url); }
}
