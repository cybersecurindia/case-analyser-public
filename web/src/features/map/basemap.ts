// Offline vector basemap: GeoJSON layers (Natural Earth) projected once to Web Mercator and drawn on a canvas.
import { latToY, lonToX, worldPx, type View } from './geo';
import type { Feature, FeatureCollection } from './api';

type Props = Feature['properties'];

export interface Shape {
  /** Interleaved normalised Mercator x, y. */
  xy: Float64Array;
  /** Start index (in points) of every ring / line part, plus a final sentinel = point count. */
  parts: Uint32Array;
  x0: number; y0: number; x1: number; y1: number;
  props: Props;
  /** Label anchor (largest ring's centroid) for polygons. */
  lx?: number; ly?: number; area?: number;
}
export interface PointFeature { x: number; y: number; props: Props }

export interface Basemap {
  countries: Shape[];
  admin1: Shape[];
  lakes: Shape[];
  rivers: Shape[];
  roads: Shape[];
  railways: Shape[];
  airports: PointFeature[];
  ports: PointFeature[];
  places: PointFeature[];
}

function collectRings(g: Feature['geometry']): number[][][] {
  const c = g.coordinates as unknown;
  switch (g.type) {
    case 'LineString': return [c as number[][]];
    case 'MultiLineString': return c as number[][][];
    case 'Polygon': return c as number[][][];
    case 'MultiPolygon': return (c as number[][][][]).flat();
    default: return [];
  }
}

function toShape(f: Feature, polygon: boolean): Shape | null {
  const rings = collectRings(f.geometry);
  let n = 0;
  for (const r of rings) n += r.length;
  if (!n) return null;
  const xy = new Float64Array(n * 2);
  const parts = new Uint32Array(rings.length + 1);
  let i = 0, x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  let best = -1, lx = 0, ly = 0;
  rings.forEach((r, k) => {
    parts[k] = i;
    const start = i;
    for (const p of r) {
      const x = lonToX(p[0]), y = latToY(p[1]);
      xy[i * 2] = x; xy[i * 2 + 1] = y; i++;
      if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
    }
    if (polygon) {
      // shoelace centroid of this ring; keep the largest ring as the label anchor
      let a = 0, cx = 0, cy = 0;
      for (let j = start; j < i - 1; j++) {
        const xa = xy[j * 2], ya = xy[j * 2 + 1], xb = xy[j * 2 + 2], yb = xy[j * 2 + 3];
        const cr = xa * yb - xb * ya;
        a += cr; cx += (xa + xb) * cr; cy += (ya + yb) * cr;
      }
      if (Math.abs(a) > best && a !== 0) { best = Math.abs(a); lx = cx / (3 * a); ly = cy / (3 * a); }
    }
  });
  parts[rings.length] = i;
  const s: Shape = { xy, parts, x0, y0, x1, y1, props: f.properties };
  if (polygon && best > 0) { s.lx = lx; s.ly = ly; s.area = best / 2; }
  return s;
}

function shapes(fc: FeatureCollection | undefined, polygon: boolean, pick?: (f: Feature) => boolean): Shape[] {
  const out: Shape[] = [];
  for (const f of fc?.features ?? []) {
    if (pick && !pick(f)) continue;
    const s = toShape(f, polygon);
    if (s) out.push(s);
  }
  return out;
}
function points(fc: FeatureCollection | undefined): PointFeature[] {
  return (fc?.features ?? []).filter((f) => f.geometry.type === 'Point').map((f) => {
    const c = f.geometry.coordinates as number[];
    return { x: lonToX(c[0]), y: latToY(c[1]), props: f.properties };
  });
}

export function prepareBasemap(layers: Record<string, FeatureCollection | undefined>): Basemap {
  const water = layers.water;
  return {
    countries: shapes(layers.countries, true),
    admin1: shapes(layers.admin1, true),
    lakes: shapes(water, true, (f) => f.properties.k === 'lake'),
    rivers: shapes(water, false, (f) => f.properties.k === 'river'),
    roads: shapes(layers.roads, false),
    railways: shapes(layers.railways, false),
    airports: points(layers.airports),
    ports: points(layers.ports),
    places: points(layers.places),
  };
}

// ----------------------------------------------------------------------------------------------------- palette
export interface Palette {
  water: string; land: string; landAlt: string; border: string; admin: string; road: string; road2: string; rail: string;
  river: string; lake: string; label: string; label2: string; halo: string; place: string; font: string; ink: string;
  kinds: Record<string, string>; heat: string[]; card: string; line: string; dark: boolean;
}

/** Opaque colour of `tint` (may be translucent) laid over `base`. */
function over(base: string, tint: string, alpha = 1): string {
  const c = document.createElement('canvas');
  c.width = c.height = 1;
  const x = c.getContext('2d', { willReadFrequently: true });
  if (!x) return base;
  x.fillStyle = base; x.fillRect(0, 0, 1, 1);
  x.globalAlpha = alpha;
  x.fillStyle = tint; x.fillRect(0, 0, 1, 1);
  const d = x.getImageData(0, 0, 1, 1).data;
  return `rgb(${d[0]}, ${d[1]}, ${d[2]})`;
}

export function readPalette(el: Element): Palette {
  const cs = getComputedStyle(el);
  const v = (n: string, fb: string) => (cs.getPropertyValue(n).trim() || fb);
  const dark = (document.documentElement.dataset.theme || '') === 'dark';
  const card = v('--card', '#fff');
  return {
    dark,
    card,
    line: v('--line', '#e4e6eb'),
    water: over(v('--canvas', '#eceef2'), v('--cyan-soft', '#dcf4fb')),
    land: dark ? v('--fill', '#22252e') : card,
    landAlt: v('--canvas-2', '#f3f4f7'),
    border: v('--ink-3', '#9a9da8'),
    admin: v('--line-strong', '#cfd2da'),
    road: v('--orange', '#f08a1c'),
    road2: v('--ink-3', '#9a9da8'),
    rail: v('--ink-2', '#5b5e6b'),
    river: over(dark ? v('--fill', '#22252e') : card, v('--cyan', '#20c1e8'), dark ? 0.35 : 0.45),
    lake: over(v('--canvas', '#eceef2'), v('--cyan-soft', '#dcf4fb')),
    label: v('--ink-2', '#5b5e6b'),
    label2: v('--ink-3', '#9a9da8'),
    ink: v('--ink', '#16161d'),
    halo: dark ? v('--fill', '#22252e') : card,
    place: v('--ink-2', '#5b5e6b'),
    font: v('--font-ui', 'sans-serif'),
    kinds: {
      photo: v('--series-1', '#6c55e0'),
      video: v('--series-7', '#b6a4f6'),
      visit: v('--series-4', '#3fd95a'),
      trip: v('--series-3', '#f08a1c'),
      fix: v('--series-8', '#9a9da8'),
      chat: v('--series-2', '#20c1e8'),
      ufdr: v('--series-6', '#e5484d'),
    },
    heat: [v('--cyan', '#20c1e8'), v('--lime', '#3fd95a'), v('--orange', '#f08a1c'), v('--red', '#e5484d')],
  };
}

// ----------------------------------------------------------------------------------------------------- drawing
export interface Frame { v: View; s: number; ox: number; oy: number }
export function frame(v: View): Frame {
  const s = worldPx(v.z);
  return { v, s, ox: v.w / 2 - v.cx * s, oy: v.h / 2 - v.cy * s };
}
const visible = (f: Frame, sh: { x0: number; y0: number; x1: number; y1: number }, m = 0) =>
  sh.x1 * f.s + f.ox >= -m && sh.x0 * f.s + f.ox <= f.v.w + m && sh.y1 * f.s + f.oy >= -m && sh.y0 * f.s + f.oy <= f.v.h + m;

function trace(ctx: CanvasRenderingContext2D, f: Frame, sh: Shape, close: boolean, tol = 0.6) {
  const { xy, parts } = sh;
  for (let k = 0; k < parts.length - 1; k++) {
    const a = parts[k], b = parts[k + 1];
    if (b - a < 2) continue;
    let px = xy[a * 2] * f.s + f.ox, py = xy[a * 2 + 1] * f.s + f.oy;
    ctx.moveTo(px, py);
    for (let i = a + 1; i < b; i++) {
      const x = xy[i * 2] * f.s + f.ox, y = xy[i * 2 + 1] * f.s + f.oy;
      if (i < b - 1 && Math.abs(x - px) < tol && Math.abs(y - py) < tol) continue;
      ctx.lineTo(x, y);
      px = x; py = y;
    }
    if (close) ctx.closePath();
  }
}

function strokeShapes(ctx: CanvasRenderingContext2D, f: Frame, list: Shape[], pick?: (s: Shape) => boolean) {
  ctx.beginPath();
  for (const sh of list) if (visible(f, sh, 2) && (!pick || pick(sh))) trace(ctx, f, sh, false);
  ctx.stroke();
}

interface LabelBox { x0: number; y0: number; x1: number; y1: number }
class Collide {
  boxes: LabelBox[] = [];
  fits(b: LabelBox) {
    for (const o of this.boxes) if (b.x0 < o.x1 && o.x0 < b.x1 && b.y0 < o.y1 && o.y0 < b.y1) return false;
    return true;
  }
  add(b: LabelBox) { this.boxes.push(b); }
}

function label(ctx: CanvasRenderingContext2D, c: Collide, text: string, x: number, y: number, p: Palette, opts: { size: number; weight?: number; color: string; dot?: boolean; caps?: boolean; w: number; h: number }): boolean {
  const t = opts.caps ? text.toUpperCase() : text;
  ctx.font = `${opts.weight ?? 500} ${opts.size}px ${p.font}`;
  const tw = ctx.measureText(t).width;
  const lx = opts.dot ? x + 5 : x - tw / 2;
  const ly = opts.dot ? y : y;
  const box = { x0: lx - 3, y0: ly - opts.size / 2 - 3, x1: lx + tw + 3, y1: ly + opts.size / 2 + 3 };
  if (box.x1 < 0 || box.x0 > opts.w || box.y1 < 0 || box.y0 > opts.h) return false;
  if (!c.fits(box)) return false;
  c.add(box);
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  ctx.lineWidth = 3;
  ctx.strokeStyle = p.halo;
  ctx.strokeText(t, lx, ly);
  ctx.fillStyle = opts.color;
  ctx.fillText(t, lx, ly);
  return true;
}

/** Population threshold for place labels at zoom z. */
function popMin(z: number): number {
  if (z < 3.5) return 8e6;
  if (z < 4.5) return 3e6;
  if (z < 5.5) return 1e6;
  if (z < 6.5) return 3e5;
  if (z < 7.5) return 1e5;
  if (z < 8.5) return 3e4;
  return 0;
}

export interface DrawOpts { labels: boolean; vectorOver?: boolean }

/** Draw the offline basemap. With online tiles underneath, only boundaries and labels are drawn (vectorOver). */
export function drawBasemap(ctx: CanvasRenderingContext2D, bm: Basemap, v: View, p: Palette, opts: DrawOpts) {
  const f = frame(v);
  const z = v.z;
  const over = !!opts.vectorOver;
  if (!over) {
    ctx.fillStyle = p.water;
    ctx.fillRect(0, 0, v.w, v.h);
    // land
    ctx.beginPath();
    for (const sh of bm.countries) if (visible(f, sh)) trace(ctx, f, sh, true);
    ctx.fillStyle = p.land;
    ctx.fill('evenodd');
    // lakes
    ctx.beginPath();
    for (const sh of bm.lakes) if (visible(f, sh) && (z >= 3.5 || Number(sh.props.sr ?? 10) <= 2)) trace(ctx, f, sh, true);
    ctx.fillStyle = p.lake;
    ctx.fill('evenodd');
    // rivers
    if (z >= 4) {
      ctx.strokeStyle = p.river;
      ctx.lineWidth = z >= 7 ? 1.4 : 0.9;
      strokeShapes(ctx, f, bm.rivers, (s) => z >= 5.5 || Number(s.props.sr ?? 10) <= 6);
    }
  }
  // state / province lines
  if (z >= 3.2) {
    ctx.save();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = over ? 'rgba(80,60,160,0.65)' : p.admin;
    ctx.lineWidth = z >= 6 ? 1.1 : 0.8;
    strokeShapes(ctx, f, bm.admin1);
    ctx.restore();
  }
  if (!over) {
    // railways
    if (z >= 5) {
      ctx.save();
      ctx.strokeStyle = p.rail;
      ctx.globalAlpha = 0.55;
      ctx.lineWidth = 1;
      ctx.setLineDash([5, 3]);
      strokeShapes(ctx, f, bm.railways);
      ctx.restore();
    }
    // roads (secondary first, major on top)
    if (z >= 5.5) {
      ctx.save();
      ctx.strokeStyle = p.road2;
      ctx.globalAlpha = 0.6;
      ctx.lineWidth = z >= 7 ? 1.2 : 0.8;
      strokeShapes(ctx, f, bm.roads, (s) => s.props.t === 'secondary' || s.props.t === 'road');
      ctx.restore();
    }
    if (z >= 4.5) {
      ctx.save();
      ctx.strokeStyle = p.road;
      ctx.globalAlpha = z >= 5 ? 0.75 : 0.5;
      ctx.lineWidth = z >= 7 ? 2 : z >= 5 ? 1.3 : 0.8;
      strokeShapes(ctx, f, bm.roads, (s) => s.props.t === 'major' && (z >= 5.5 || Number(s.props.sr ?? 10) <= 5));
      ctx.restore();
    }
  }
  // country borders
  ctx.save();
  ctx.strokeStyle = over ? 'rgba(60,40,140,0.8)' : p.border;
  ctx.lineWidth = z >= 5 ? 1.4 : 0.9;
  strokeShapes(ctx, f, bm.countries);
  ctx.restore();

  if (!opts.labels) return;
  const c = new Collide();
  const dims = { w: v.w, h: v.h };
  // populated places (dots + names), largest first (layer is sorted by population)
  const pmin = popMin(z);
  ctx.fillStyle = p.place;
  for (const pt of bm.places) {
    const pop = Number(pt.props.pop ?? 0);
    if (pop < pmin) break;
    const x = pt.x * f.s + f.ox, y = pt.y * f.s + f.oy;
    if (x < -50 || x > v.w + 50 || y < -20 || y > v.h + 20) continue;
    const big = pop >= 5e6;
    if (label(ctx, c, String(pt.props.name ?? ''), x, y, p, { size: big ? 12.5 : 11.5, weight: big ? 650 : 550, color: p.label, dot: true, ...dims })) {
      ctx.beginPath();
      ctx.arc(x, y, big ? 3 : 2.4, 0, Math.PI * 2);
      ctx.fillStyle = p.halo;
      ctx.fill();
      ctx.lineWidth = 1.4;
      ctx.strokeStyle = p.place;
      ctx.stroke();
    }
  }
  // airports
  if (z >= 6) {
    for (const pt of bm.airports) {
      const x = pt.x * f.s + f.ox, y = pt.y * f.s + f.oy;
      if (x < 0 || x > v.w || y < 0 || y > v.h) continue;
      const name = z >= 7.5 ? String(pt.props.name ?? '') : String(pt.props.iata ?? '');
      if (!name) continue;
      if (label(ctx, c, `✈ ${name}`, x, y, p, { size: 10.5, weight: 500, color: p.label2, dot: true, ...dims })) {
        ctx.fillStyle = p.label2;
        ctx.fillRect(x - 2, y - 2, 4, 4);
      }
    }
  }
  if (z >= 7) {
    for (const pt of bm.ports) {
      const x = pt.x * f.s + f.ox, y = pt.y * f.s + f.oy;
      if (x < 0 || x > v.w || y < 0 || y > v.h) continue;
      if (label(ctx, c, `⚓ ${String(pt.props.name ?? '')}`, x, y, p, { size: 10.5, color: p.label2, dot: true, ...dims })) {
        ctx.fillStyle = p.label2;
        ctx.fillRect(x - 2, y - 2, 4, 4);
      }
    }
  }
  // states (South Asia) and countries
  if (z >= 4.3) {
    for (const sh of bm.admin1) {
      if (sh.lx == null || !visible(f, sh)) continue;
      const pxArea = (sh.area ?? 0) * f.s * f.s;
      if (pxArea < 9000) continue;
      label(ctx, c, String(sh.props.name ?? ''), sh.lx * f.s + f.ox, (sh.ly ?? 0) * f.s + f.oy, p, { size: 10.5, weight: 600, color: p.label2, caps: true, ...dims });
    }
  }
  if (z < 6.5) {
    for (const sh of bm.countries) {
      if (sh.lx == null || !visible(f, sh)) continue;
      const pxArea = (sh.area ?? 0) * f.s * f.s;
      if (pxArea < 2500) continue;
      label(ctx, c, String(sh.props.name ?? ''), sh.lx * f.s + f.ox, (sh.ly ?? 0) * f.s + f.oy, p, { size: z >= 4 ? 13 : 11.5, weight: 700, color: p.label, caps: true, ...dims });
    }
  }
}

// ------------------------------------------------------------------------------------------- online raster tiles
export class TileCache {
  private imgs = new Map<string, HTMLImageElement>();
  failed = 0;
  constructor(private template: string, private onLoad: () => void, private maxZ = 19) {}

  draw(ctx: CanvasRenderingContext2D, v: View): boolean {
    const z = Math.max(0, Math.min(this.maxZ, Math.round(v.z)));
    const n = 2 ** z;
    const ts = 256 * Math.pow(2, v.z - z);
    const f = frame(v);
    const tx0 = Math.floor(-f.ox / f.s * n), ty0 = Math.max(0, Math.floor(-f.oy / f.s * n));
    const tx1 = Math.floor((v.w - f.ox) / f.s * n), ty1 = Math.min(n - 1, Math.floor((v.h - f.oy) / f.s * n));
    let complete = true;
    for (let ty = ty0; ty <= ty1; ty++) {
      for (let tx = tx0; tx <= tx1; tx++) {
        const wx = ((tx % n) + n) % n;
        const key = `${z}/${wx}/${ty}`;
        let img = this.imgs.get(key);
        if (!img) {
          img = new Image();
          img.crossOrigin = 'anonymous';
          img.referrerPolicy = 'no-referrer';
          img.onload = () => this.onLoad();
          img.onerror = () => { this.failed++; };
          img.src = this.template.replace('{z}', String(z)).replace('{x}', String(wx)).replace('{y}', String(ty));
          this.imgs.set(key, img);
          if (this.imgs.size > 600) {
            const first = this.imgs.keys().next().value;
            if (first !== undefined) this.imgs.delete(first);
          }
        }
        if (img.complete && img.naturalWidth) ctx.drawImage(img, tx * ts + f.ox, ty * ts + f.oy, ts + 0.5, ts + 0.5);
        else complete = false;
      }
    }
    return complete;
  }
}
