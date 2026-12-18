// UI density (`data-density` on <html>, persisted, shared by both apps). Compact is the default: tighter type,
// spacing, radii and control heights (web/src/ui/tokens.css "Density scale"); comfortable is the airy reference look.
import { useSyncExternalStore } from 'react';

export type Density = 'compact' | 'comfortable';
export const DENSITY_KEY = 'ca.density';
const subs = new Set<() => void>();

const read = (): Density => { try { return localStorage.getItem(DENSITY_KEY) === 'comfortable' ? 'comfortable' : 'compact'; } catch { return 'compact'; } };
let density: Density = read();
const apply = () => { document.documentElement.dataset.density = density; };
apply();

if (typeof window !== 'undefined') {
  // keep pop-out windows / the other app in step
  window.addEventListener('storage', (e) => {
    if (e.key !== DENSITY_KEY) return;
    density = read();
    apply();
    subs.forEach((f) => f());
  });
}

export const getDensity = () => density;
/** Factor for JS-sized visuals (rings, chart heights): 1 in comfortable, 0.8 in compact. */
export const densityScale = (d: Density = density) => (d === 'compact' ? 0.8 : 1);

export function setDensity(d: Density) {
  density = d;
  try { localStorage.setItem(DENSITY_KEY, d); } catch { /* ignore */ }
  apply();
  subs.forEach((f) => f());
}

export function useDensity() {
  const d = useSyncExternalStore((f) => { subs.add(f); return () => subs.delete(f); }, () => density, () => density);
  return [d, setDensity] as const;
}
