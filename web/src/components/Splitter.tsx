import { useCallback } from 'react';
import { useLocalStorage } from '../lib/hooks';
import { getZoom } from '../lib/zoom';

/** Persisted pane size with a drag handler. dir = +1 when dragging right grows the pane, -1 when it shrinks it. */
export function usePaneSize(key: string, def: number, min: number, max: number) {
  const [raw, setRaw] = useLocalStorage<number>(key, def);
  const clamp = useCallback((v: number) => Math.round(Math.max(min, Math.min(max, v))), [min, max]);
  const size = clamp(Number(raw) || def);
  const start = useCallback((e: React.MouseEvent, dir: 1 | -1) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const x0 = e.clientX;
    const s0 = size;
    document.body.classList.add('resizing');
    const move = (ev: MouseEvent) => setRaw(clamp(s0 + (dir * (ev.clientX - x0)) / getZoom()));
    const up = () => {
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', up);
      document.body.classList.remove('resizing');
    };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
  }, [size, setRaw, clamp]);
  const reset = useCallback(() => setRaw(def), [setRaw, def]);
  return [size, start, reset] as const;
}

/** Vertical drag handle placed on the border between two panes. */
export function Splitter({ onStart, onReset, dir, className = '' }: { onStart: (e: React.MouseEvent, dir: 1 | -1) => void; onReset: () => void; dir: 1 | -1; className?: string }) {
  return (
    <div className={`splitter ${className}`} role="separator" aria-orientation="vertical" title="Drag to resize · double-click to reset"
      onMouseDown={(e) => onStart(e, dir)} onDoubleClick={onReset} />
  );
}
