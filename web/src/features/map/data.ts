// Location points for the map: typed-array store, grid clustering (anchored to world pixels so clusters stay put
// while panning), markers, trip / path lines and a heat layer. 50k points cluster in a few milliseconds per frame.
import { KINDS, type MapPoints, type MarkerKind } from './api';
import { latToY, lonToX, type View } from './geo';
import { frame, type Palette } from './basemap';

export const PATH_GAP_S = 30 * 60;     // Takeout raw fixes closer in time than this are joined into a path

export interface PointStore {
  n: number;
  x: Float64Array; y: Float64Array; t: Float64Array;
  lat: Float64Array; lon: Float64Array;
  kind: Uint8Array; cust: Int16Array; dup: Uint8Array;
  artifact: Int32Array; item: Int32Array; ev: Int32Array;
  ex: Float64Array; ey: Float64Array;          // trip end (NaN when none)
  source: string[];
  custodians: string[];
  /** Pairs of point indices joined as a path (Takeout raw fixes of the same item, in time order). */
  path: Uint32Array;
  tmin: number; tmax: number; undated: number;
}

export function buildStore(d: MapPoints): PointStore {
  const n = d.rows.length;
  const s: PointStore = {
    n,
    x: new Float64Array(n), y: new Float64Array(n), t: new Float64Array(n), lat: new Float64Array(n), lon: new Float64Array(n),
    kind: new Uint8Array(n), cust: new Int16Array(n), dup: new Uint8Array(n),
    artifact: new Int32Array(n), item: new Int32Array(n), ev: new Int32Array(n),
    ex: new Float64Array(n), ey: new Float64Array(n), source: new Array(n), custodians: d.custodians,
    path: new Uint32Array(0), tmin: Infinity, tmax: -Infinity, undated: 0,
  };
  const byItem = new Map<number, number[]>();
  d.rows.forEach((r, i) => {
    const [aid, iid, lat, lon, t, src, kind, ci, ev, el, eo, dup] = r;
    s.artifact[i] = aid; s.item[i] = iid; s.lat[i] = lat; s.lon[i] = lon;
    s.x[i] = lonToX(lon); s.y[i] = latToY(lat);
    s.t[i] = t == null ? NaN : t;
    if (t == null) s.undated++; else { if (t < s.tmin) s.tmin = t; if (t > s.tmax) s.tmax = t; }
    s.source[i] = src;
    const k = KINDS.indexOf(kind);
    s.kind[i] = k < 0 ? KINDS.indexOf('fix') : k;
    s.cust[i] = ci == null ? -1 : ci;
    s.ev[i] = ev == null ? -1 : ev;
    s.ex[i] = el == null || eo == null ? NaN : lonToX(eo);
    s.ey[i] = el == null || eo == null ? NaN : latToY(el);
    s.dup[i] = dup ? 1 : 0;
    if (kind === 'fix' && src === 'takeout' && t != null) {
      let a = byItem.get(iid);
      if (!a) byItem.set(iid, (a = []));
      a.push(i);
    }
  });
  const pairs: number[] = [];
  for (const idx of byItem.values()) {
    idx.sort((a, b) => s.t[a] - s.t[b]);
    for (let k = 1; k < idx.length; k++) {
      if (s.t[idx[k]] - s.t[idx[k - 1]] <= PATH_GAP_S) pairs.push(idx[k - 1], idx[k]);
    }
  }
  s.path = Uint32Array.from(pairs);
  return s;
}

export interface ActiveFilter { from: number; to: number; full: boolean; kinds: Set<MarkerKind> }

/** Indices of points passing the map's own filters (time window + marker kinds). Undated points show only
 *  while the time window spans the whole range. */
export function activeIndices(s: PointStore, f: ActiveFilter): Uint32Array {
  const out = new Uint32Array(s.n);
  let m = 0;
  const kmask = KINDS.map((k) => f.kinds.has(k));
  for (let i = 0; i < s.n; i++) {
    if (!kmask[s.kind[i]]) continue;
    const t = s.t[i];
    if (Number.isNaN(t)) { if (!f.full) continue; }
    else if (t < f.from || t > f.to) continue;
    out[m++] = i;
  }
  return out.subarray(0, m);
}

export function bboxOf(s: PointStore, idx: Uint32Array): { x0: number; y0: number; x1: number; y1: number } | null {
  if (!idx.length) return null;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const i of idx) {
    const xs = [s.x[i], s.ex[i]], ys = [s.y[i], s.ey[i]];
    for (let k = 0; k < 2; k++) {
      const x = xs[k], y = ys[k];
      if (Number.isNaN(x)) continue;
      if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
    }
  }
  return { x0, y0, x1, y1 };
}

// --------------------------------------------------------------------------------------------------- clusters
export interface Cluster { sx: number; sy: number; n: number; kinds: number[]; members: number[]; r: number }
export const CELL_PX = 46;

export function cluster(s: PointStore, idx: Uint32Array, v: View, cell = CELL_PX): Cluster[] {
  const f = frame(v);
  const map = new Map<number, Cluster>();
  const margin = 40;
  for (let k = 0; k < idx.length; k++) {
    const i = idx[k];
    const px = s.x[i] * f.s + f.ox, py = s.y[i] * f.s + f.oy;
    if (px < -margin || py < -margin || px > v.w + margin || py > v.h + margin) continue;
    // world-pixel grid: stable while panning
    const gx = Math.floor((s.x[i] * f.s) / cell), gy = Math.floor((s.y[i] * f.s) / cell);
    const key = gx * 1048576 + gy;
    let c = map.get(key);
    if (!c) { c = { sx: 0, sy: 0, n: 0, kinds: new Array(KINDS.length).fill(0), members: [], r: 0 }; map.set(key, c); }
    c.sx += px; c.sy += py; c.n++;
    c.kinds[s.kind[i]]++;
    c.members.push(i);
  }
  const radius = (n: number) => (n === 1 ? 7 : Math.min(26, 12 + 3.6 * Math.log10(n)));
  const cells = [...map.values()];
  for (const c of cells) { c.sx /= c.n; c.sy /= c.n; c.r = radius(c.n); }
  // second pass: merge grid cells whose circles would overlap (largest first), so clusters never pile up
  cells.sort((a, b) => b.n - a.n);
  const out: Cluster[] = [];
  for (const c of cells) {
    let host: Cluster | null = null;
    for (const o of out) {
      const d = Math.hypot(o.sx - c.sx, o.sy - c.sy);
      if (d < o.r + c.r + 2) { host = o; break; }
    }
    if (!host) { out.push(c); continue; }
    const n = host.n + c.n;
    host.sx = (host.sx * host.n + c.sx * c.n) / n;
    host.sy = (host.sy * host.n + c.sy * c.n) / n;
    host.n = n;
    for (let k = 0; k < host.kinds.length; k++) host.kinds[k] += c.kinds[k];
    for (const m of c.members) host.members.push(m);
    host.r = radius(n);
  }
  out.sort((a, b) => a.n - b.n);      // big clusters on top
  return out;
}

/** Marker glyph per kind (shape + colour, so kinds stay distinguishable without colour). */
export function markerPath(ctx: CanvasRenderingContext2D | Path2D, kind: MarkerKind, x: number, y: number, r: number) {
  switch (kind) {
    case 'video': ctx.rect(x - r * 0.85, y - r * 0.85, r * 1.7, r * 1.7); break;
    case 'visit': ctx.moveTo(x, y - r * 1.15); ctx.lineTo(x + r * 1.15, y); ctx.lineTo(x, y + r * 1.15); ctx.lineTo(x - r * 1.15, y); ctx.closePath(); break;
    case 'trip': ctx.moveTo(x, y - r * 1.1); ctx.lineTo(x + r * 1.05, y + r * 0.8); ctx.lineTo(x - r * 1.05, y + r * 0.8); ctx.closePath(); break;
    case 'fix': ctx.arc(x, y, r * 0.62, 0, Math.PI * 2); break;
    case 'chat': {
      ctx.moveTo(x - r, y - r * 0.75); ctx.lineTo(x + r, y - r * 0.75); ctx.lineTo(x + r, y + r * 0.45);
      ctx.lineTo(x - r * 0.1, y + r * 0.45); ctx.lineTo(x - r * 0.6, y + r * 1.05); ctx.lineTo(x - r * 0.5, y + r * 0.45);
      ctx.lineTo(x - r, y + r * 0.45); ctx.closePath(); break;
    }
    case 'ufdr': {
      for (let k = 0; k < 6; k++) {
        const a = Math.PI / 6 + (k * Math.PI) / 3;
        const px = x + r * 1.05 * Math.cos(a), py = y + r * 1.05 * Math.sin(a);
        if (k === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.closePath(); break;
    }
    default: ctx.arc(x, y, r, 0, Math.PI * 2);
  }
}

export function drawLines(ctx: CanvasRenderingContext2D, s: PointStore, idx: Uint32Array, active: Uint8Array, v: View, p: Palette) {
  const f = frame(v);
  // Takeout paths
  if (s.path.length) {
    ctx.save();
    ctx.strokeStyle = p.kinds.fix;
    ctx.globalAlpha = 0.7;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    for (let k = 0; k < s.path.length; k += 2) {
      const a = s.path[k], b = s.path[k + 1];
      if (!active[a] || !active[b]) continue;
      ctx.moveTo(s.x[a] * f.s + f.ox, s.y[a] * f.s + f.oy);
      ctx.lineTo(s.x[b] * f.s + f.ox, s.y[b] * f.s + f.oy);
    }
    ctx.stroke();
    ctx.restore();
  }
  // trips: start -> end (one batched path); arrow heads and end markers while few enough to read
  const segs: number[] = [];
  for (const i of idx) {
    if (Number.isNaN(s.ex[i])) continue;
    const x0 = s.x[i] * f.s + f.ox, y0 = s.y[i] * f.s + f.oy, x1 = s.ex[i] * f.s + f.ox, y1 = s.ey[i] * f.s + f.oy;
    if (Math.max(x0, x1) < 0 || Math.min(x0, x1) > v.w || Math.max(y0, y1) < 0 || Math.min(y0, y1) > v.h) continue;
    segs.push(x0, y0, x1, y1);
  }
  if (!segs.length) return;
  const many = segs.length / 4 > 400;
  ctx.save();
  ctx.strokeStyle = p.kinds.trip;
  ctx.fillStyle = p.kinds.trip;
  ctx.lineWidth = many ? 1 : 2;
  ctx.globalAlpha = many ? 0.45 : 1;
  if (!many) ctx.setLineDash([6, 4]);
  ctx.beginPath();
  for (let k = 0; k < segs.length; k += 4) { ctx.moveTo(segs[k], segs[k + 1]); ctx.lineTo(segs[k + 2], segs[k + 3]); }
  ctx.stroke();
  if (!many) {
    ctx.setLineDash([]);
    ctx.beginPath();
    for (let k = 0; k < segs.length; k += 4) {
      const x0 = segs[k], y0 = segs[k + 1], x1 = segs[k + 2], y1 = segs[k + 3];
      if (Math.hypot(x1 - x0, y1 - y0) <= 14) continue;
      const a = Math.atan2(y1 - y0, x1 - x0);
      const mx = x0 + (x1 - x0) * 0.55, my = y0 + (y1 - y0) * 0.55;
      ctx.moveTo(mx + 7 * Math.cos(a), my + 7 * Math.sin(a));
      ctx.lineTo(mx + 7 * Math.cos(a + 2.5), my + 7 * Math.sin(a + 2.5));
      ctx.lineTo(mx + 7 * Math.cos(a - 2.5), my + 7 * Math.sin(a - 2.5));
      ctx.closePath();
    }
    ctx.fill();
    ctx.beginPath();
    for (let k = 0; k < segs.length; k += 4) ctx.rect(segs[k + 2] - 4, segs[k + 3] - 4, 8, 8);
    ctx.fillStyle = p.card;
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.stroke();
  }
  ctx.restore();
}

export function drawClusters(ctx: CanvasRenderingContext2D, s: PointStore, cl: Cluster[], p: Palette, selected: number | null) {
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  for (const c of cl) {
    if (c.n === 1) {
      const i = c.members[0];
      const kind = KINDS[s.kind[i]];
      ctx.beginPath();
      markerPath(ctx, kind, c.sx, c.sy, 6.5);
      ctx.fillStyle = p.kinds[kind];
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = p.card;
      ctx.stroke();
      if (i === selected) {
        ctx.beginPath(); ctx.arc(c.sx, c.sy, 12, 0, Math.PI * 2);
        ctx.lineWidth = 2.5; ctx.strokeStyle = p.ink; ctx.stroke();
      }
      continue;
    }
    // donut by kind
    const r = c.r;
    ctx.beginPath(); ctx.arc(c.sx, c.sy, r + 1.5, 0, Math.PI * 2); ctx.fillStyle = p.card; ctx.fill();
    let a0 = -Math.PI / 2;
    for (let k = 0; k < KINDS.length; k++) {
      if (!c.kinds[k]) continue;
      const a1 = a0 + (c.kinds[k] / c.n) * Math.PI * 2;
      ctx.beginPath(); ctx.arc(c.sx, c.sy, r - 2.5, a0, a1); ctx.lineWidth = 5; ctx.strokeStyle = p.kinds[KINDS[k]]; ctx.stroke();
      a0 = a1;
    }
    ctx.beginPath(); ctx.arc(c.sx, c.sy, r - 5, 0, Math.PI * 2); ctx.fillStyle = p.card; ctx.fill();
    ctx.fillStyle = p.ink;
    ctx.font = `700 ${c.n >= 1000 ? 10.5 : 11.5}px ${p.font}`;
    ctx.fillText(c.n >= 10000 ? `${Math.round(c.n / 1000)}k` : c.n >= 1000 ? `${(c.n / 1000).toFixed(1)}k` : String(c.n), c.sx, c.sy + 0.5);
  }
  ctx.textAlign = 'start';
}

export function hitCluster(cl: Cluster[], x: number, y: number): Cluster | null {
  for (let k = cl.length - 1; k >= 0; k--) {
    const c = cl[k];
    const r = Math.max(c.r, 9) + 2;
    if ((c.sx - x) ** 2 + (c.sy - y) ** 2 <= r * r) return c;
  }
  return null;
}

// ------------------------------------------------------------------------------------------------------ heat
function parseColor(c: string): [number, number, number] {
  const cv = document.createElement('canvas').getContext('2d');
  if (!cv) return [255, 0, 0];
  cv.fillStyle = '#000';
  cv.fillStyle = c;
  const s = cv.fillStyle as string;
  if (s.startsWith('#')) return [parseInt(s.slice(1, 3), 16), parseInt(s.slice(3, 5), 16), parseInt(s.slice(5, 7), 16)];
  const m = s.match(/\d+(\.\d+)?/g);
  return m ? [Number(m[0]), Number(m[1]), Number(m[2])] : [255, 0, 0];
}

const stopCache = new Map<string, [number, number, number][]>();
function heatStops(p: Palette) {
  const key = p.heat.join('|');
  let s = stopCache.get(key);
  if (!s) { s = p.heat.map(parseColor); stopCache.set(key, s); }
  return s;
}

/** Kernel-density style heat: points binned to a 3 px grid, box-blurred 3x (≈ Gaussian), coloured. */
export function drawHeat(ctx: CanvasRenderingContext2D, s: PointStore, idx: Uint32Array, v: View, p: Palette) {
  const f = frame(v);
  const k = 3;                                   // grid cell = 3 CSS px
  const gw = Math.ceil(v.w / k), gh = Math.ceil(v.h / k);
  if (gw <= 0 || gh <= 0) return;
  const g = new Float32Array(gw * gh);
  for (const i of idx) {
    const gx = Math.floor((s.x[i] * f.s + f.ox) / k), gy = Math.floor((s.y[i] * f.s + f.oy) / k);
    if (gx < 0 || gy < 0 || gx >= gw || gy >= gh) continue;
    g[gy * gw + gx] += 1;
  }
  const rad = 5;
  const tmp = new Float32Array(gw * gh);
  for (let pass = 0; pass < 3; pass++) {
    for (let y = 0; y < gh; y++) {                // horizontal
      let acc = 0;
      const row = y * gw;
      for (let x = -rad; x < gw; x++) {
        if (x + rad < gw) acc += g[row + x + rad];
        if (x - rad - 1 >= 0) acc -= g[row + x - rad - 1];
        if (x >= 0) tmp[row + x] = acc;
      }
    }
    for (let x = 0; x < gw; x++) {                // vertical
      let acc = 0;
      for (let y = -rad; y < gh; y++) {
        if (y + rad < gh) acc += tmp[(y + rad) * gw + x];
        if (y - rad - 1 >= 0) acc -= tmp[(y - rad - 1) * gw + x];
        if (y >= 0) g[y * gw + x] = acc;
      }
    }
  }
  let max = 0;
  for (let i = 0; i < g.length; i++) if (g[i] > max) max = g[i];
  if (max <= 0) return;
  const stops = heatStops(p);
  const img = ctx.createImageData(gw, gh);
  const d = img.data;
  for (let i = 0; i < g.length; i++) {
    if (g[i] <= 0) continue;
    const t = Math.sqrt(g[i] / max);             // sqrt: sparse areas stay visible next to dense ones
    const pos = t * (stops.length - 1);
    const a = Math.min(stops.length - 2, Math.floor(pos)), u = pos - a;
    const c0 = stops[a], c1 = stops[a + 1];
    d[i * 4] = c0[0] + (c1[0] - c0[0]) * u;
    d[i * 4 + 1] = c0[1] + (c1[1] - c0[1]) * u;
    d[i * 4 + 2] = c0[2] + (c1[2] - c0[2]) * u;
    d[i * 4 + 3] = Math.min(220, 40 + 215 * t);
  }
  const off = document.createElement('canvas');
  off.width = gw; off.height = gh;
  off.getContext('2d')?.putImageData(img, 0, 0);
  ctx.save();
  ctx.imageSmoothingEnabled = true;
  ctx.drawImage(off, 0, 0, gw * k, gh * k);
  ctx.restore();
}
