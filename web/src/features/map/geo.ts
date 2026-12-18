// Web Mercator (EPSG:3857) in normalised world units: x, y in [0, 1], y down. World size at zoom z = 256 * 2^z px.
export const TILE = 256;
export const MAX_LAT = 85.05112878;
export const EARTH_R_M = 6378137;            // WGS 84 semi-major axis (Web Mercator sphere)

export function lonToX(lon: number): number { return (lon + 180) / 360; }
export function latToY(lat: number): number {
  const la = Math.max(-MAX_LAT, Math.min(MAX_LAT, lat)) * Math.PI / 180;
  return (1 - Math.log(Math.tan(la) + 1 / Math.cos(la)) / Math.PI) / 2;
}
export function xToLon(x: number): number { return x * 360 - 180; }
export function yToLat(y: number): number { return Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180 / Math.PI; }

export interface View { cx: number; cy: number; z: number; w: number; h: number }
export const worldPx = (z: number) => TILE * Math.pow(2, z);

/** Ground metres per CSS pixel at the view centre. */
export function metresPerPx(v: View): number {
  const lat = yToLat(v.cy) * Math.PI / 180;
  return (Math.cos(lat) * 2 * Math.PI * EARTH_R_M) / worldPx(v.z);
}

/** A scale bar of a "nice" length (1/2/5 x 10^n) no longer than maxPx. */
export function scaleBar(v: View, maxPx = 120): { px: number; label: string } {
  const mpp = metresPerPx(v);
  const maxM = mpp * maxPx;
  const p = Math.pow(10, Math.floor(Math.log10(maxM)));
  const n = maxM / p >= 5 ? 5 : maxM / p >= 2 ? 2 : 1;
  const m = n * p;
  return { px: m / mpp, label: m >= 1000 ? `${m / 1000} km` : `${m} m` };
}

export function haversineKm(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const r = Math.PI / 180;
  const dp = (lat2 - lat1) * r, dl = (lon2 - lon1) * r;
  const a = Math.sin(dp / 2) ** 2 + Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin(dl / 2) ** 2;
  return 2 * 6371.0088 * Math.asin(Math.min(1, Math.sqrt(a)));
}

/** View that fits a normalised bbox with padding (px), clamped to [minZ, maxZ]. */
export function fitView(b: { x0: number; y0: number; x1: number; y1: number }, w: number, h: number, pad = 48, minZ = 1, maxZ = 15): View {
  const bw = Math.max(b.x1 - b.x0, 1e-9), bh = Math.max(b.y1 - b.y0, 1e-9);
  const zx = Math.log2(Math.max(1, w - 2 * pad) / (bw * TILE));
  const zy = Math.log2(Math.max(1, h - 2 * pad) / (bh * TILE));
  const z = Math.max(minZ, Math.min(maxZ, Math.min(zx, zy)));
  return { cx: (b.x0 + b.x1) / 2, cy: (b.y0 + b.y1) / 2, z, w, h };
}

export function fmtCoord(lat: number, lon: number): string { return `${lat}, ${lon}`; }
