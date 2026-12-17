// Chart primitives shared by Examiner / Processor screens, drawn with the v2 design tokens (web/src/ui/tokens.css).
// Exports kept stable for existing callers: useTip, BarList, Columns, StackBar (+ BarDatum).
import { useState, type ReactNode } from 'react';
import { fmtNum } from '../lib/format';
import { toCss, viewportCss } from '../lib/zoom';
import { GROUP_OF } from '../lib/palette';
import './charts.css';

/* ------------------------------------------------------------------ colours */

/**
 * Category group → design-system series token (fixed order, so a group keeps its colour on every screen).
 * Communication = lavender, Documents = cyan, Media = orange, Web & Data = lime, Containers = charcoal, Other = grey.
 */
export const GROUP_SERIES: Record<string, string> = {
  Communication: 'var(--series-1)',
  Documents: 'var(--series-2)',
  Media: 'var(--series-3)',
  'Web & Data': 'var(--series-4)',
  Containers: 'var(--series-5)',
  Other: 'var(--series-8)',
};
export const groupSeries = (group: string) => GROUP_SERIES[group] ?? 'var(--series-8)';
export const categorySeries = (category: string) => groupSeries(GROUP_OF[category] ?? 'Other');

/** Heat level 0–5 (tokens --heat-0…5) for a value relative to `max`; 0 only for zero. */
export function heatLevel(v: number, max: number): number {
  if (!v || max <= 0) return 0;
  return Math.max(1, Math.min(5, Math.ceil((v / max) * 5)));
}

/** "Nice" axis maximum and ticks (1-2-5 steps). */
export function niceTicks(max: number, count = 4): number[] {
  if (max <= 0) return [0];
  const raw = max / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const top = Math.ceil(max / step) * step;
  const out: number[] = [];
  for (let v = 0; v <= top + step / 2; v += step) out.push(Math.round(v * 1000) / 1000);
  return out;
}

/* ------------------------------------------------------------------ tooltip */

/** Floating tooltip helper used by all charts (zoom-aware, flips away from the viewport edges). */
export function useTip() {
  const [tip, setTip] = useState<{ x: number; y: number; content: ReactNode } | null>(null);
  let node: ReactNode = null;
  if (tip) {
    const vp = viewportCss();
    const right = tip.x > vp.w - 280;
    const below = tip.y < vp.h - 160;
    node = (
      <div className="xs-tip" role="tooltip"
        style={{
          left: right ? undefined : tip.x + 14,
          right: right ? vp.w - tip.x + 14 : undefined,
          top: below ? tip.y + 14 : undefined,
          bottom: below ? undefined : vp.h - tip.y + 14,
        }}>
        {tip.content}
      </div>
    );
  }
  return {
    node,
    show: (e: React.MouseEvent, content: ReactNode) => setTip({ x: toCss(e.clientX), y: toCss(e.clientY), content }),
    hide: () => setTip(null),
  };
}

/** Row inside a tooltip: coloured dot · label · right-aligned value. */
export function TipRow({ color, label, value }: { color?: string; label: ReactNode; value: ReactNode }) {
  return (
    <div className="xs-tip__row">
      {color && <span className="xs-tip__dot" style={{ background: color }} />}
      <span className="xs-tip__label">{label}</span>
      <span className="xs-tip__value ui-tnum">{value}</span>
    </div>
  );
}

/* ------------------------------------------------------------------ BarList */

export interface BarDatum { key: string; label: ReactNode; value: number; color?: string; title?: string; extra?: ReactNode }

/** Horizontal bar list — magnitude in a single hue unless an identity colour is given. */
export function BarList({ data, onClick, max, valueFmt = fmtNum, labelWidth }: {
  data: BarDatum[]; onClick?: (d: BarDatum) => void; max?: number; valueFmt?: (n: number) => string; labelWidth?: number;
}) {
  const m = max ?? Math.max(1, ...data.map((d) => d.value));
  const { node, show, hide } = useTip();
  return (
    <div className="xs-barlist">
      {data.map((d) => {
        const body = (
          <>
            <span className="xs-barlist__label">{d.label}</span>
            <span className="xs-barlist__track"><span className="xs-barlist__fill" style={{ width: `${(d.value / m) * 100}%`, background: d.color ?? 'var(--series-1)' }} /></span>
            <span className="xs-barlist__value ui-tnum">{valueFmt(d.value)}</span>
          </>
        );
        const common = {
          'data-key': d.key,
          style: labelWidth ? { gridTemplateColumns: `${labelWidth}px minmax(40px, 1fr) auto` } : undefined,
          onMouseMove: (e: React.MouseEvent) => show(e, <><b>{d.title ?? d.key}</b> · {valueFmt(d.value)}{d.extra ? <div className="xs-tip__sub">{d.extra}</div> : null}</>),
          onMouseLeave: hide,
        };
        return onClick
          ? <button type="button" key={d.key} className="xs-barlist__row is-click" {...common} onClick={() => onClick(d)}>{body}</button>
          : <div key={d.key} className="xs-barlist__row" {...common}>{body}</div>;
      })}
      {node}
    </div>
  );
}

/* ------------------------------------------------------------------ Columns */

/** Vertical column chart (e.g. items per year): rounded pill columns on a dotted baseline. */
export function Columns({ data, height = 150, onClick, color = 'var(--series-1)' }: {
  data: { key: string; label: string; value: number }[]; height?: number; onClick?: (k: string) => void; color?: string;
}) {
  const { node, show, hide } = useTip();
  const m = Math.max(1, ...data.map((d) => d.value));
  const every = Math.max(1, Math.ceil(data.length / 12));
  return (
    <div className="xs-columns" role="img" aria-label={`Column chart: ${data.map((d) => `${d.label} ${d.value}`).join(', ')}`}>
      <div className="xs-columns__plot" style={{ height }}>
        {data.map((d) => (
          <div key={d.key} className={`xs-columns__col${onClick ? ' is-click' : ''}`} onClick={onClick ? () => onClick(d.key) : undefined}
            onMouseMove={(e) => show(e, <><b>{d.label}</b> · {fmtNum(d.value)} items</>)} onMouseLeave={hide}>
            {d.value > 0
              ? <span className="xs-columns__bar" style={{ height: `${Math.max(3, (d.value / m) * 100)}%`, background: color }} />
              : <span className="xs-columns__zero" />}
          </div>
        ))}
      </div>
      <div className="xs-columns__labels">
        {data.map((d, i) => <span key={d.key} style={{ visibility: i % every === 0 ? 'visible' : 'hidden' }}>{d.label}</span>)}
      </div>
      {node}
    </div>
  );
}

/* ------------------------------------------------------------------ StackBar */

/** Proportion bar (stacked 100%) with legend — used for status / custodians. */
export function StackBar({ data, onClick }: { data: { key: string; label: string; value: number; color: string }[]; onClick?: (k: string) => void }) {
  const total = data.reduce((s, d) => s + d.value, 0) || 1;
  const { node, show, hide } = useTip();
  return (
    <div className="xs-stackbar">
      <div className="xs-stackbar__track">
        {data.filter((d) => d.value > 0).map((d) => (
          <span key={d.key} className={`xs-stackbar__seg${onClick ? ' is-click' : ''}`} style={{ flexGrow: d.value, background: d.color }}
            onClick={onClick ? () => onClick(d.key) : undefined}
            onMouseMove={(e) => show(e, <><b>{d.label}</b> · {fmtNum(d.value)} ({((d.value / total) * 100).toFixed(1)}%)</>)} onMouseLeave={hide} />
        ))}
      </div>
      <div className="xs-stackbar__legend">
        {data.map((d) => {
          const inner = <><span className="xs-stackbar__dot" style={{ background: d.color }} />{d.label} <b className="ui-tnum">{fmtNum(d.value)}</b></>;
          return onClick
            ? <button type="button" key={d.key} className="xs-stackbar__item is-click" onClick={() => onClick(d.key)}>{inner}</button>
            : <span key={d.key} className="xs-stackbar__item">{inner}</span>;
        })}
      </div>
      {node}
    </div>
  );
}
