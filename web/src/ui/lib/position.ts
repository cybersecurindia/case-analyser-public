export type Placement =
  | 'top' | 'top-start' | 'top-end'
  | 'bottom' | 'bottom-start' | 'bottom-end'
  | 'left' | 'right' | 'right-start' | 'left-start';

export interface Rect { left: number; top: number; width: number; height: number; }

/**
 * Place a floating box next to an anchor rect inside the viewport, flipping to the opposite side when it does not
 * fit and clamping to an 8px viewport margin. Returns fixed-position coordinates.
 */
export function computePosition(
  anchor: Rect,
  size: { width: number; height: number },
  placement: Placement,
  offset = 8,
): { left: number; top: number; placement: Placement } {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const m = 8;
  const [side, align = 'center'] = placement.split('-') as [string, string?];

  const place = (s: string) => {
    let left = 0;
    let top = 0;
    if (s === 'top' || s === 'bottom') {
      top = s === 'top' ? anchor.top - size.height - offset : anchor.top + anchor.height + offset;
      if (align === 'start') left = anchor.left;
      else if (align === 'end') left = anchor.left + anchor.width - size.width;
      else left = anchor.left + anchor.width / 2 - size.width / 2;
    } else {
      left = s === 'left' ? anchor.left - size.width - offset : anchor.left + anchor.width + offset;
      if (align === 'start') top = anchor.top;
      else top = anchor.top + anchor.height / 2 - size.height / 2;
    }
    return { left, top };
  };

  let finalSide = side;
  let pos = place(side);
  const overflows = (p: { left: number; top: number }, s: string) =>
    (s === 'top' && p.top < m) ||
    (s === 'bottom' && p.top + size.height > vh - m) ||
    (s === 'left' && p.left < m) ||
    (s === 'right' && p.left + size.width > vw - m);
  if (overflows(pos, side)) {
    const opposite = ({ top: 'bottom', bottom: 'top', left: 'right', right: 'left' } as Record<string, string>)[side];
    const alt = place(opposite);
    if (!overflows(alt, opposite)) {
      pos = alt;
      finalSide = opposite;
    }
  }
  pos.left = Math.max(m, Math.min(pos.left, vw - size.width - m));
  pos.top = Math.max(m, Math.min(pos.top, vh - size.height - m));
  return { ...pos, placement: (align === 'center' ? finalSide : `${finalSide}-${align}`) as Placement };
}
