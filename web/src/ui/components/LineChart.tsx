import { useMemo, useState } from 'react';
import type { KeyboardEvent, PointerEvent, ReactNode } from 'react';
import { cx } from '../lib/cx';
import { useControllable, useMeasure } from '../lib/hooks';
import type { Tone } from '../lib/tones';
import { toneStroke } from '../lib/tones';
import './LineChart.css';

export interface LineSeries {
  id: string;
  label: string;
  tone?: Tone;
  data: number[];
  /** Legend chip text (defaults to label), e.g. "26h active time". */
  legend?: ReactNode;
}

export interface LineChartProps {
  series: LineSeries[];
  /** X labels (pill selectors). Data may have more points than labels for a smoother wave. */
  labels: string[];
  /** Plot height in px (default 200). */
  height?: number;
  curve?: 'smooth' | 'linear';
  /** Dots on every data point (ref1 weight chart). */
  markers?: boolean;
  min?: number;
  max?: number;
  /** Number of dashed horizontal grid lines (default 3). */
  yGrid?: number;
  /** pills = selectable pill per label (ref2); text = plain labels; none. */
  xAxis?: 'pills' | 'text' | 'none';
  selectedIndex?: number;
  defaultSelectedIndex?: number;
  onSelect?: (labelIndex: number) => void;
  /** Dotted target line ("Goal 68 kg"). */
  goal?: { value: number; label?: ReactNode };
  /** Chip pinned to the last point of the first series (ref1 "70.4 kg"). */
  endLabel?: ReactNode;
  /** Legend chips above the plot (default: when more than one series). Clicking toggles a series. */
  legend?: boolean;
  formatValue?: (v: number, s: LineSeries) => string;
  /** Inner grey panel behind the plot (ref2). */
  framed?: boolean;
  'aria-label'?: string;
  className?: string;
}

const DEFAULT_TONES: Tone[] = ['lavender', 'orange', 'cyan', 'lime'];

type Pt = [number, number];

/** Monotone cubic (Fritsch–Carlson) path: smooth without overshooting the data. */
function smoothPath(pts: Pt[]): string {
  const n = pts.length;
  if (n === 0) return '';
  if (n === 1) return `M${pts[0][0]},${pts[0][1]}`;
  if (n === 2) return `M${pts[0][0]},${pts[0][1]}L${pts[1][0]},${pts[1][1]}`;
  const dx: number[] = [];
  const ms: number[] = [];
  for (let i = 0; i < n - 1; i++) {
    dx[i] = pts[i + 1][0] - pts[i][0];
    ms[i] = (pts[i + 1][1] - pts[i][1]) / (dx[i] || 1);
  }
  const t: number[] = new Array(n);
  t[0] = ms[0];
  t[n - 1] = ms[n - 2];
  for (let i = 1; i < n - 1; i++) t[i] = ms[i - 1] * ms[i] <= 0 ? 0 : (ms[i - 1] + ms[i]) / 2;
  for (let i = 0; i < n - 1; i++) {
    if (ms[i] === 0) {
      t[i] = 0;
      t[i + 1] = 0;
      continue;
    }
    const a = t[i] / ms[i];
    const b = t[i + 1] / ms[i];
    const s = a * a + b * b;
    if (s > 9) {
      const tau = 3 / Math.sqrt(s);
      t[i] = tau * a * ms[i];
      t[i + 1] = tau * b * ms[i];
    }
  }
  let d = `M${pts[0][0].toFixed(2)},${pts[0][1].toFixed(2)}`;
  for (let i = 0; i < n - 1; i++) {
    const h = dx[i] / 3;
    d += `C${(pts[i][0] + h).toFixed(2)},${(pts[i][1] + t[i] * h).toFixed(2)} ${(pts[i + 1][0] - h).toFixed(2)},${(pts[i + 1][1] - t[i + 1] * h).toFixed(2)} ${pts[i + 1][0].toFixed(2)},${pts[i + 1][1].toFixed(2)}`;
  }
  return d;
}

function linearPath(pts: Pt[]): string {
  return pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(2)},${p[1].toFixed(2)}`).join('');
}

export function LineChart({
  series,
  labels,
  height = 200,
  curve = 'smooth',
  markers = false,
  min,
  max,
  yGrid = 3,
  xAxis = 'pills',
  selectedIndex,
  defaultSelectedIndex,
  onSelect,
  goal,
  endLabel,
  legend,
  formatValue = (v) => String(Math.round(v * 10) / 10),
  framed = false,
  className,
  ...aria
}: LineChartProps) {
  const [plotRef, { width }] = useMeasure<HTMLDivElement>();
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const [hover, setHover] = useState<number | null>(null);
  const [focused, setFocused] = useState(false);
  const [sel, setSel] = useControllable<number>(selectedIndex, defaultSelectedIndex ?? -1, onSelect);

  const toned = series.map((s, i) => ({ ...s, tone: s.tone ?? DEFAULT_TONES[i % DEFAULT_TONES.length] }));
  const visible = toned.filter((s) => !hidden.has(s.id));
  const m = Math.max(0, ...series.map((s) => s.data.length));
  const n = Math.max(1, labels.length);
  const aligned = m === labels.length;
  const W = Math.max(0, width);
  const H = height;
  const padTop = endLabel != null || goal ? 26 : 14;
  const padBottom = 12;

  const domain = useMemo(() => {
    const vals = visible.flatMap((s) => s.data).concat(goal ? [goal.value] : []);
    let lo = min ?? (vals.length ? Math.min(...vals) : 0);
    let hi = max ?? (vals.length ? Math.max(...vals) : 1);
    if (hi === lo) hi = lo + 1;
    const pad = (hi - lo) * 0.15;
    if (min == null) lo -= pad;
    if (max == null) hi += pad;
    return [lo, hi] as const;
  }, [visible, goal, min, max]);

  const padX = aligned ? W / (2 * n) : markers ? 8 : 0;
  const xOf = (j: number) => (m <= 1 ? W / 2 : padX + (j * (W - 2 * padX)) / (m - 1));
  const yOf = (v: number) => padTop + (1 - (v - domain[0]) / (domain[1] - domain[0])) * (H - padTop - padBottom);
  const dataIndexForLabel = (i: number) => (aligned ? i : Math.round(((i + 0.5) / n) * (m - 1)));
  const labelIndexForData = (j: number) => (aligned ? j : Math.min(n - 1, Math.max(0, Math.floor((xOf(j) / (W || 1)) * n))));

  const active = hover ?? (sel >= 0 && sel < n ? dataIndexForLabel(sel) : null);

  const onMove = (e: PointerEvent<SVGRectElement>) => {
    if (m === 0 || W === 0) return;
    const rect = (e.currentTarget as SVGRectElement).getBoundingClientRect();
    const x = e.clientX - rect.left;
    const j = m <= 1 ? 0 : Math.round(((x - padX) / Math.max(1, W - 2 * padX)) * (m - 1));
    setHover(Math.max(0, Math.min(m - 1, j)));
  };

  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const cur = sel >= 0 ? sel : -1;
    let next: number | null = null;
    if (e.key === 'ArrowRight') next = Math.min(n - 1, cur + 1);
    else if (e.key === 'ArrowLeft') next = Math.max(0, cur < 0 ? n - 1 : cur - 1);
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = n - 1;
    if (next != null) {
      e.preventDefault();
      setSel(next);
    }
  };

  const showLegend = legend ?? series.length > 1;
  const gridYs = Array.from({ length: yGrid }, (_, i) => padTop + ((i + 1) * (H - padTop - padBottom)) / (yGrid + 1));

  const tooltip =
    active != null && (hover != null || focused) && W > 0 && visible.length > 0 ? (
      <div
        className="ui-linechart__tip"
        role="status"
        style={{
          left: Math.min(Math.max(xOf(active), 70), W - 70),
          top: Math.min(...visible.map((s) => yOf(s.data[active] ?? domain[0]))) - 14,
        }}
      >
        <div className="ui-linechart__tip-title">{labels[labelIndexForData(active)]}</div>
        {visible.map((s) => (
          <div key={s.id} className="ui-linechart__tip-row">
            <span className="ui-linechart__swatch" style={{ background: toneStroke(s.tone) }} />
            <span className="ui-linechart__tip-label">{s.label}</span>
            <b className="ui-tnum">{s.data[active] != null ? formatValue(s.data[active], s) : '–'}</b>
          </div>
        ))}
      </div>
    ) : null;

  const first = visible[0];
  const lastIdx = first ? first.data.length - 1 : -1;

  return (
    <div className={cx('ui-linechart', framed && 'ui-linechart--framed', className)}>
      {showLegend && (
        <div className="ui-linechart__legend">
          {toned.map((s, i) => {
            const on = !hidden.has(s.id);
            return (
              <button
                key={s.id}
                type="button"
                className={cx('ui-linechart__legend-item', i === 0 ? 'is-primary' : 'is-secondary', !on && 'is-off')}
                aria-pressed={on}
                onClick={() => {
                  const next = new Set(hidden);
                  if (on) next.add(s.id);
                  else next.delete(s.id);
                  if (next.size < series.length) setHidden(next);
                }}
              >
                <span className="ui-linechart__swatch" style={{ background: toneStroke(s.tone) }} aria-hidden="true" />
                {s.legend ?? s.label}
              </button>
            );
          })}
        </div>
      )}
      <div
        ref={plotRef}
        className="ui-linechart__plot"
        style={{ height: H }}
        tabIndex={0}
        role="group"
        aria-label={aria['aria-label'] ?? `Line chart: ${series.map((s) => s.label).join(', ')}`}
        onKeyDown={onKey}
        onFocus={(e) => e.currentTarget.matches(':focus-visible') && setFocused(true)}
        onBlur={() => setFocused(false)}
      >
        {W > 0 && (
          <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
            {gridYs.map((y, i) => (
              <line key={i} x1={0} x2={W} y1={y} y2={y} className="ui-linechart__grid" />
            ))}
            {goal && (
              <line x1={0} x2={W} y1={yOf(goal.value)} y2={yOf(goal.value)} className="ui-linechart__goal" />
            )}
            {active != null && (
              <line x1={xOf(active)} x2={xOf(active)} y1={4} y2={H} className="ui-linechart__cursor" />
            )}
            {visible.map((s) => {
              const pts: Pt[] = s.data.map((v, j) => [xOf(j), yOf(v)]);
              return (
                <path
                  key={s.id}
                  d={curve === 'smooth' ? smoothPath(pts) : linearPath(pts)}
                  fill="none"
                  stroke={toneStroke(s.tone)}
                  strokeWidth={curve === 'smooth' ? 2.25 : 1.75}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                />
              );
            })}
            {markers &&
              visible.map((s) =>
                s.data.map((v, j) => (
                  <circle
                    key={`${s.id}-${j}`}
                    cx={xOf(j)}
                    cy={yOf(v)}
                    r={j === s.data.length - 1 && endLabel != null ? 4.5 : 3.6}
                    fill={j === s.data.length - 1 && endLabel != null ? 'var(--lavender-strong)' : toneStroke(s.tone)}
                  />
                )),
              )}
            {active != null &&
              visible.map((s) =>
                s.data[active] != null ? (
                  <circle
                    key={`a-${s.id}`}
                    cx={xOf(active)}
                    cy={yOf(s.data[active])}
                    r={5.5}
                    fill={toneStroke(s.tone)}
                    className="ui-linechart__dot"
                  />
                ) : null,
              )}
            <rect
              x={0}
              y={0}
              width={W}
              height={H}
              fill="transparent"
              onPointerMove={onMove}
              onPointerLeave={() => setHover(null)}
              onClick={() => hover != null && setSel(labelIndexForData(hover))}
            />
          </svg>
        )}
        {goal?.label != null && W > 0 && (
          <span className="ui-linechart__goal-label" style={{ top: yOf(goal.value) - 22 }}>
            {goal.label}
          </span>
        )}
        {endLabel != null && first && lastIdx >= 0 && W > 0 && (
          <span
            className="ui-linechart__end ui-tnum"
            style={{ left: xOf(lastIdx) - 4, top: yOf(first.data[lastIdx]) - 34 }}
          >
            {endLabel}
          </span>
        )}
        {tooltip}
        <div className="ui-sr-only">
        <table>
          <caption>{aria['aria-label'] ?? 'Chart data'}</caption>
          <thead>
            <tr>
              <th scope="col">Point</th>
              {series.map((s) => (
                <th key={s.id} scope="col">{s.label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Array.from({ length: m }, (_, j) => (
              <tr key={j}>
                <th scope="row">{labels[labelIndexForData(j)] ?? j + 1}</th>
                {series.map((s) => (
                  <td key={s.id}>{s.data[j] != null ? formatValue(s.data[j], s) : ''}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        </div>
      </div>
      {xAxis !== 'none' && (
        <div className={cx('ui-linechart__x', `ui-linechart__x--${xAxis}`)} style={{ gridTemplateColumns: `repeat(${n}, 1fr)` }}>
          {labels.map((l, i) =>
            xAxis === 'pills' ? (
              <button
                key={`${l}-${i}`}
                type="button"
                className={cx('ui-linechart__xpill', sel === i && 'is-selected')}
                aria-pressed={sel === i}
                onClick={() => setSel(sel === i ? -1 : i)}
              >
                {l}
              </button>
            ) : (
              <span key={`${l}-${i}`} className="ui-linechart__xlabel">
                {l}
              </span>
            ),
          )}
        </div>
      )}
    </div>
  );
}
