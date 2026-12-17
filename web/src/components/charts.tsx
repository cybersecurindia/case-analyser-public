import { useState, type ReactNode } from 'react';
import { fmtNum } from '../lib/format';

/** Floating tooltip helper used by all charts. */
export function useTip() {
  const [tip, setTip] = useState<{ x: number; y: number; content: ReactNode } | null>(null);
  const node = tip ? <div className="chart-tip" style={{ left: tip.x + 12, top: tip.y + 12 }}>{tip.content}</div> : null;
  return { node, show: (e: React.MouseEvent, content: ReactNode) => setTip({ x: e.clientX, y: e.clientY, content }), hide: () => setTip(null) };
}

export interface BarDatum { key: string; label: ReactNode; value: number; color?: string; title?: string; extra?: ReactNode }

/** Horizontal bar list — magnitude in a single hue unless an identity colour is given. */
export function BarList({ data, onClick, max, valueFmt = fmtNum, labelWidth }: {
  data: BarDatum[]; onClick?: (d: BarDatum) => void; max?: number; valueFmt?: (n: number) => string; labelWidth?: number;
}) {
  const m = max ?? Math.max(1, ...data.map((d) => d.value));
  const { node, show, hide } = useTip();
  return (
    <div className="barlist">
      {data.map((d) => (
        <div key={d.key} data-key={d.key} className={`br ${onClick ? 'click' : ''}`} onClick={onClick ? () => onClick(d) : undefined}
          style={labelWidth ? { gridTemplateColumns: `${labelWidth}px 1fr 56px` } : undefined}
          onMouseMove={(e) => show(e, <><b>{d.title ?? d.key}</b> · {valueFmt(d.value)}{d.extra ? <div className="muted">{d.extra}</div> : null}</>)} onMouseLeave={hide}>
          <div className="lbl">{d.label}</div>
          <div className="track"><div className="fill" style={{ width: `${(d.value / m) * 100}%`, background: d.color ?? 'var(--s1)' }} /></div>
          <div className="val">{valueFmt(d.value)}</div>
        </div>
      ))}
      {node}
    </div>
  );
}

/** Vertical column chart (e.g. items per year). */
export function Columns({ data, height = 150, onClick, color = 'var(--s1)' }: {
  data: { key: string; label: string; value: number }[]; height?: number; onClick?: (k: string) => void; color?: string;
}) {
  const { node, show, hide } = useTip();
  const W = 600; const H = height; const padB = 20; const padT = 14;
  const m = Math.max(1, ...data.map((d) => d.value));
  const bw = data.length ? W / data.length : W;
  const gap = Math.min(10, bw * 0.25);
  const every = Math.ceil(data.length / 12);
  return (
    <div style={{ position: 'relative' }}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} preserveAspectRatio="none" role="img" aria-label="Column chart">
        <line x1={0} x2={W} y1={H - padB + 0.5} y2={H - padB + 0.5} stroke="var(--border-2)" />
        {data.map((d, i) => {
          const h = ((H - padB - padT) * d.value) / m;
          const x = i * bw + gap / 2; const y = H - padB - h;
          const w = Math.max(1, bw - gap);
          const r = Math.min(4, w / 2, h);
          return (
            <g key={d.key} onClick={onClick ? () => onClick(d.key) : undefined} style={{ cursor: onClick ? 'pointer' : 'default' }}
              onMouseMove={(e) => show(e, <><b>{d.label}</b> · {fmtNum(d.value)} items</>)} onMouseLeave={hide}>
              <rect x={i * bw} y={0} width={bw} height={H} fill="transparent" />
              {h > 0 && <path d={`M${x},${H - padB} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${H - padB} Z`} fill={color} />}
            </g>
          );
        })}
      </svg>
      <div style={{ display: 'flex', fontSize: 11, color: 'var(--text-3)', marginTop: -16 }}>
        {data.map((d, i) => <div key={d.key} style={{ flex: 1, textAlign: 'center', visibility: i % every === 0 ? 'visible' : 'hidden' }}>{d.label}</div>)}
      </div>
      {node}
    </div>
  );
}

/** Proportion bar (stacked 100%) with legend — used for status / custodians. */
export function StackBar({ data, onClick }: { data: { key: string; label: string; value: number; color: string }[]; onClick?: (k: string) => void }) {
  const total = data.reduce((s, d) => s + d.value, 0) || 1;
  const { node, show, hide } = useTip();
  return (
    <div>
      <div style={{ display: 'flex', height: 14, gap: 2, borderRadius: 4, overflow: 'hidden' }}>
        {data.map((d) => (
          <div key={d.key} style={{ width: `${(d.value / total) * 100}%`, background: d.color, minWidth: d.value ? 3 : 0, cursor: onClick ? 'pointer' : 'default' }}
            onClick={onClick ? () => onClick(d.key) : undefined}
            onMouseMove={(e) => show(e, <><b>{d.label}</b> · {fmtNum(d.value)} ({((d.value / total) * 100).toFixed(1)}%)</>)} onMouseLeave={hide} />
        ))}
      </div>
      <div className="legend" style={{ marginTop: 10 }}>
        {data.map((d) => (
          <span key={d.key} className="li" onClick={onClick ? () => onClick(d.key) : undefined}>
            <span className="sw" style={{ background: d.color }} />{d.label} <b style={{ color: 'var(--text)' }}>{fmtNum(d.value)}</b>
          </span>
        ))}
      </div>
      {node}
    </div>
  );
}
