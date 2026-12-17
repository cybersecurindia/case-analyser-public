// Application zoom (CSS `zoom` on <body>, persisted). Geometry helpers convert visual pixels
// (getBoundingClientRect / MouseEvent.clientX) into CSS pixels inside the zoomed body.
import { useSyncExternalStore } from 'react';

const KEY = 'ca.zoom';
export const ZOOM_STEPS = [0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75];
const subs = new Set<() => void>();

function read(): number {
  try { const z = parseFloat(localStorage.getItem(KEY) || '1'); return z >= 0.5 && z <= 2 ? z : 1; } catch { return 1; }
}
let zoom = read();

function apply() {
  document.documentElement.style.setProperty('--app-zoom', String(zoom));
}
apply();

export const getZoom = () => zoom;

export function setZoom(z: number) {
  zoom = Math.max(0.5, Math.min(2, Math.round(z * 100) / 100));
  try { localStorage.setItem(KEY, String(zoom)); } catch { /* ignore */ }
  apply();
  subs.forEach((f) => f());
}
export function zoomIn() { setZoom(ZOOM_STEPS.find((s) => s > zoom + 0.001) ?? zoom); }
export function zoomOut() { setZoom([...ZOOM_STEPS].reverse().find((s) => s < zoom - 0.001) ?? zoom); }
export function zoomReset() { setZoom(1); }

export function useZoom(): number {
  return useSyncExternalStore((f) => { subs.add(f); return () => subs.delete(f); }, () => zoom, () => zoom);
}

/** Visual (viewport) pixels → CSS pixels for position:fixed elements inside the zoomed body. */
export const toCss = (v: number) => v / zoom;
/** Viewport size in CSS pixels. */
export const viewportCss = () => ({ w: window.innerWidth / zoom, h: window.innerHeight / zoom });
