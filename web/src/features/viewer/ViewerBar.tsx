// Thin viewer toolbar: "derived" label, view-specific controls, zoom, Open native.
import type { ReactNode } from 'react';
import { Eye, Maximize2, Save, Download, ZoomIn, ZoomOut } from 'lucide-react';
import { Button, IconButton, cx } from '../../ui';
import { useDesktop } from '../../lib/desktop';

export type Zoom = number | 'fit';
export interface ViewerCtx {
  notice: string;
  zoom: Zoom;
  setZoom: (z: Zoom) => void;
  onOpenNative?: () => void;
  canFit?: boolean;
}

export const ZOOMS = [0.5, 0.67, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];
export const zoomNum = (z: Zoom, fit = 1) => (z === 'fit' ? fit : z);

export function ViewerBar({ ctx, children, zoomable = true, fit, right, className }: {
  ctx: ViewerCtx; children?: ReactNode; zoomable?: boolean; fit?: number; right?: ReactNode; className?: string;
}) {
  const { desk } = useDeskOpt();
  const z = zoomNum(ctx.zoom, fit ?? 1);
  const step = (dir: 1 | -1) => {
    const next = dir > 0 ? ZOOMS.find((v) => v > z + 0.001) ?? ZOOMS[ZOOMS.length - 1] : [...ZOOMS].reverse().find((v) => v < z - 0.001) ?? ZOOMS[0];
    ctx.setZoom(next);
  };
  const [lead, rest] = splitNotice(ctx.notice);
  return (
    <div className={cx('nv-bar', className)} role="toolbar" aria-label="Viewer">
      <span className="nv-bar__label" title={ctx.notice}>
        <Eye size={13} aria-hidden /><b>{lead}</b><span className="nv-bar__rest">{rest}</span>
      </span>
      {children && <span className="nv-bar__group">{children}</span>}
      {zoomable && (
        <span className="nv-bar__group nv-bar__zoom">
          <IconButton size="sm" variant="ghost" label="Zoom out" icon={<ZoomOut size={15} />} onClick={() => step(-1)} disabled={z <= ZOOMS[0] + 0.001} />
          <button type="button" className="nv-bar__pct ui-tnum" title="Reset zoom to 100%" onClick={() => ctx.setZoom(1)}>{ctx.zoom === 'fit' && fit === undefined ? 'Fit' : `${Math.round(z * 100)}%`}</button>
          <IconButton size="sm" variant="ghost" label="Zoom in" icon={<ZoomIn size={15} />} onClick={() => step(1)} disabled={z >= ZOOMS[ZOOMS.length - 1] - 0.001} />
          {ctx.canFit !== false && (
            <IconButton size="sm" variant="ghost" label="Fit to width" icon={<Maximize2 size={14} />} pressed={ctx.zoom === 'fit'} onClick={() => ctx.setZoom('fit')} />
          )}
        </span>
      )}
      {right}
      {ctx.onOpenNative && (
        <Button size="sm" variant="ghost" className="nv-bar__native" leadingIcon={desk ? <Save size={14} /> : <Download size={14} />} onClick={ctx.onOpenNative}
          title={desk ? 'Save the original file and open it in its application (audited)' : 'Download the original file (audited)'}>Open native</Button>
      )}
    </div>
  );
}

function splitNotice(n: string): [string, string] {
  const i = n.indexOf(' — ');
  return i > 0 ? [n.slice(0, i), n.slice(i)] : [n, ''];
}

function useDeskOpt() {
  const { api } = useDesktop();
  return { desk: !!api };
}

/** Thin strip for fidelity banners / notices under the toolbar. */
export function Banner({ tone = 'info', children, title }: { tone?: 'info' | 'warn'; children: ReactNode; title?: string }) {
  return <div className={cx('nv-banner', `nv-banner--${tone}`)} role="note" title={title}>{children}</div>;
}
