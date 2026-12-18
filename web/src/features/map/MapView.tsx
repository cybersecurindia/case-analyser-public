// Offline map of every location record (Locations page, "Map" view). Canvas rendering on a bundled Natural Earth
// basemap (no network); optional OpenStreetMap tiles only after the examiner switches them on (audited).
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Crosshair, Download, Flame, Globe, Layers, Minus, Pause, Play, Plus, Route, Tags, X } from 'lucide-react';
import { Badge, Button, Dialog, EmptyState, IconButton, Popover, Skeleton, Toggle, Tooltip, cx } from '../../ui';
import { api } from '../../api/client';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { BookmarkButton } from '../core';
import { xapi, type LocationRow } from '../extra/api';
import { CopyButton, fmtDate, saveApiFile, stampedName, tzSuffix, useNotify, useTz } from '../extra/shared';
import { KINDS, mapApi, type FeatureCollection, type MapFilters, type MarkerKind } from './api';
import { drawBasemap, prepareBasemap, readPalette, TileCache, type Basemap, type Palette } from './basemap';
import { activeIndices, bboxOf, buildStore, cluster, drawClusters, drawHeat, drawLines, hitCluster, markerPath, type Cluster, type PointStore } from './data';
import { fitView, latToY, lonToX, scaleBar, xToLon, yToLat, type View } from './geo';
import './map.css';

export const KIND_LABEL: Record<MarkerKind, string> = {
  photo: 'Photo', video: 'Video', visit: 'Visit', trip: 'Trip (start → end)', fix: 'Location fix', chat: 'Shared in chat', ufdr: 'UFDR location',
};
const BASE_LAYERS = ['countries', 'admin1', 'water', 'roads', 'railways', 'airports', 'ports', 'places'];
const MIN_Z = 1.2;
const MAX_Z = 18;
const INDIA = { x0: lonToX(67.5), x1: lonToX(97.5), y0: latToY(36.5), y1: latToY(7.5) };

export interface MapViewProps {
  caseId: string;
  /** Same filters as the Locations list (custodian, evidence, source, date range). */
  filters: MapFilters;
  caseName?: string;
  /** Open the source item (default: Analyse view of the item). */
  onOpenItem?: (itemId: number) => void;
  className?: string;
  style?: CSSProperties;
}

type Mode = 'markers' | 'heat';
interface Selection { i: number }
interface ListPick { members: number[]; x: number; y: number }

const isoOf = (t: number) => new Date(t * 1000).toISOString();

function KindGlyph({ kind, size = 14 }: { kind: MarkerKind; size?: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const dpr = window.devicePixelRatio || 1;
    c.width = size * dpr; c.height = size * dpr;
    const ctx = c.getContext('2d');
    if (!ctx) return;
    ctx.scale(dpr, dpr);
    const p = readPalette(c);
    ctx.beginPath();
    markerPath(ctx, kind, size / 2, size / 2, size * 0.36);
    ctx.fillStyle = p.kinds[kind];
    ctx.fill();
  });
  return <canvas ref={ref} className="mv-glyph" style={{ width: size, height: size }} aria-hidden="true" data-kind={kind} />;
}

function rowTitle(r: LocationRow): string {
  if (r.source !== 'takeout') return r.item_name;
  if (!r.kind) return 'Photo position (Google Photos sidecar)';
  if (r.kind === 'visit') return `Visit: ${r.place_name || r.address || 'unnamed place'}${r.duration_min != null ? ` (${Math.round(r.duration_min)} min)` : ''}`;
  if (r.kind === 'trip') return `Trip${r.mode ? ` (${r.mode.replace(/_/g, ' ').toLowerCase()})` : ''}${r.distance_m != null ? ` ${(r.distance_m / 1000).toFixed(1)} km` : ''}`;
  return `Location fix${r.mode ? ` · ${r.mode.replace(/_/g, ' ').toLowerCase()}` : ''}`;
}

export function MapView({ caseId, filters, caseName, onOpenItem, className, style }: MapViewProps) {
  useTz();
  const nav = useNavigate();
  const notify = useNotify();
  const openItem = useCallback((id: number) => (onOpenItem ? onOpenItem(id) : nav(analyseHref(caseId, { item: id }))), [onOpenItem, nav, caseId]);

  // ------------------------------------------------------------------------------------------------ data
  const manifest = useQuery({ queryKey: ['basemap', 'manifest'], queryFn: ({ signal }) => mapApi.manifest(signal), staleTime: Infinity, gcTime: Infinity });
  const layersQ = useQuery({
    queryKey: ['basemap', 'layers', manifest.data?.version],
    enabled: !!manifest.data,
    staleTime: Infinity,
    gcTime: Infinity,
    queryFn: async ({ signal }) => {
      const ids = (manifest.data?.layers ?? []).map((l) => l.id).filter((id) => BASE_LAYERS.includes(id));
      const got = await Promise.all(ids.map((id) => mapApi.layer(id, signal).catch(() => undefined)));
      const rec: Record<string, FeatureCollection | undefined> = {};
      ids.forEach((id, k) => { rec[id] = got[k]; });
      return prepareBasemap(rec);
    },
  });
  const pf: MapFilters = { custodian: filters.custodian, evidence_id: filters.evidence_id, source: filters.source, date_from: filters.date_from, date_to: filters.date_to };
  const pointsQ = useQuery({ queryKey: ['case', caseId, 'map-points', pf], queryFn: ({ signal }) => mapApi.points(caseId, pf, signal), staleTime: 60_000 });
  const store = useMemo<PointStore | null>(() => (pointsQ.data ? buildStore(pointsQ.data) : null), [pointsQ.data]);
  const bm: Basemap | undefined = layersQ.data;

  // -------------------------------------------------------------------------------------------- map state
  const [kinds, setKinds] = useState<Set<MarkerKind>>(() => new Set(KINDS));
  const [mode, setMode] = useState<Mode>('markers');
  const [lines, setLines] = useState(true);
  const [labels, setLabels] = useState(true);
  const [online, setOnline] = useState(false);
  const [askOnline, setAskOnline] = useState(false);
  const [win, setWin] = useState<[number, number] | null>(null);       // time window (epoch s); null = everything
  const [playing, setPlaying] = useState(false);
  const [sel, setSel] = useState<Selection | null>(null);
  const [pick, setPick] = useState<ListPick | null>(null);
  const [exporting, setExporting] = useState(false);
  const [layersOpen, setLayersOpen] = useState(false);
  const layersBtn = useRef<HTMLButtonElement>(null);

  const wrap = useRef<HTMLDivElement>(null);
  const baseCv = useRef<HTMLCanvasElement>(null);
  const dataCv = useRef<HTMLCanvasElement>(null);
  const popRef = useRef<HTMLDivElement>(null);
  const tipRef = useRef<HTMLDivElement>(null);
  const scaleRef = useRef<HTMLDivElement>(null);
  const view = useRef<View>({ cx: (INDIA.x0 + INDIA.x1) / 2, cy: (INDIA.y0 + INDIA.y1) / 2, z: 4, w: 800, h: 500 });
  const pal = useRef<Palette | null>(null);
  const clusters = useRef<Cluster[]>([]);
  const raf = useRef(0);
  const fitted = useRef<string>('');
  const tiles = useRef<TileCache | null>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const renderMs = useRef(0);
  const baseMs = useRef(0);

  const full = !win || !store || (win[0] <= store.tmin && win[1] >= store.tmax);
  const active = useMemo(() => {
    if (!store) return new Uint32Array(0);
    return activeIndices(store, { from: win ? win[0] : -Infinity, to: win ? win[1] : Infinity, full, kinds });
  }, [store, win, full, kinds]);
  const activeMask = useMemo(() => {
    const m = new Uint8Array(store?.n ?? 0);
    for (const i of active) m[i] = 1;
    return m;
  }, [store, active]);
  const kindCounts = useMemo(() => {
    const all = new Array(KINDS.length).fill(0), shown = new Array(KINDS.length).fill(0);
    if (store) { for (let i = 0; i < store.n; i++) all[store.kind[i]]++; for (const i of active) shown[store.kind[i]]++; }
    return { all, shown };
  }, [store, active]);

  // -------------------------------------------------------------------------------------------- rendering
  const render = useCallback(() => {
    raf.current = 0;
    const t0 = performance.now();
    const v = view.current;
    const dpr = window.devicePixelRatio || 1;
    const b = baseCv.current, d = dataCv.current;
    if (!b || !d || v.w <= 0 || v.h <= 0) return;
    if (!pal.current) pal.current = readPalette(wrap.current ?? b);
    const p = pal.current;
    for (const c of [b, d]) {
      if (c.width !== Math.round(v.w * dpr) || c.height !== Math.round(v.h * dpr)) { c.width = Math.round(v.w * dpr); c.height = Math.round(v.h * dpr); }
    }
    const bc = b.getContext('2d');
    const dc = d.getContext('2d');
    if (!bc || !dc) return;
    bc.setTransform(dpr, 0, 0, dpr, 0, 0);
    dc.setTransform(dpr, 0, 0, dpr, 0, 0);
    bc.clearRect(0, 0, v.w, v.h);
    if (online && tiles.current) {
      bc.fillStyle = p.water;
      bc.fillRect(0, 0, v.w, v.h);
      tiles.current.draw(bc, v);
      if (bm) drawBasemap(bc, bm, v, p, { labels: false, vectorOver: true });
    } else if (bm) {
      drawBasemap(bc, bm, v, p, { labels });
    } else {
      bc.fillStyle = p.water; bc.fillRect(0, 0, v.w, v.h);
    }
    const t1 = performance.now();
    baseMs.current = t1 - t0;
    dc.clearRect(0, 0, v.w, v.h);
    if (store) {
      if (mode === 'heat') {
        drawHeat(dc, store, active, v, p);
        clusters.current = [];
      } else {
        if (lines) drawLines(dc, store, active, activeMask, v, p);
        clusters.current = cluster(store, active, v);
        drawClusters(dc, store, clusters.current, p, sel?.i ?? null);
      }
    }
    renderMs.current = performance.now() - t0;
    // overlays positioned to the map (no React re-render while panning)
    const sb = scaleBar(v);
    if (scaleRef.current) {
      const bar = scaleRef.current.querySelector<HTMLElement>('.mv-scale__bar');
      const lab = scaleRef.current.querySelector<HTMLElement>('.mv-scale__label');
      if (bar) bar.style.width = `${sb.px}px`;
      if (lab) lab.textContent = sb.label;
    }
    if (popRef.current && sel && store) {
      const s = 2 ** v.z * 256;
      const x = (store.x[sel.i] - v.cx) * s + v.w / 2, y = (store.y[sel.i] - v.cy) * s + v.h / 2;
      const pw = popRef.current.offsetWidth, ph = popRef.current.offsetHeight;
      let px = x + 16, py = y - ph / 2;
      if (px + pw > v.w - 8) px = x - pw - 16;
      px = Math.max(8, Math.min(v.w - pw - 8, px));
      py = Math.max(8, Math.min(v.h - ph - 8, py));
      popRef.current.style.transform = `translate(${Math.round(px)}px, ${Math.round(py)}px)`;
      popRef.current.style.visibility = x < -20 || y < -20 || x > v.w + 20 || y > v.h + 20 ? 'hidden' : 'visible';
    }
  }, [bm, store, mode, lines, labels, online, active, activeMask, sel]);

  const schedule = useCallback(() => { if (!raf.current) raf.current = requestAnimationFrame(render); }, [render]);
  useEffect(() => { schedule(); }, [schedule]);
  useEffect(() => () => { if (raf.current) cancelAnimationFrame(raf.current); raf.current = 0; }, []);

  // size + theme
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      const r = el.getBoundingClientRect();
      view.current = { ...view.current, w: Math.max(1, Math.round(r.width)), h: Math.max(1, Math.round(r.height)) };
      setSize({ w: view.current.w, h: view.current.h });
      schedule();
    });
    ro.observe(el);
    const mo = new MutationObserver(() => { pal.current = null; schedule(); });
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] });
    return () => { ro.disconnect(); mo.disconnect(); };
  }, [schedule]);

  const setView = useCallback((nv: Partial<View>) => {
    const v = { ...view.current, ...nv };
    v.z = Math.max(MIN_Z, Math.min(MAX_Z, v.z));
    v.cx = Math.max(0, Math.min(1, v.cx));
    v.cy = Math.max(0, Math.min(1, v.cy));
    view.current = v;
    schedule();
  }, [schedule]);

  const fit = useCallback(() => {
    const v = view.current;
    const bb = store ? bboxOf(store, active) : null;
    const nv = fitView(bb ?? INDIA, v.w, v.h, 84, MIN_Z, bb ? 14 : 6);
    setView({ cx: nv.cx, cy: nv.cy, z: nv.z });
  }, [store, active, setView]);

  // fit once per data set (and when the size first becomes known)
  useEffect(() => {
    if (!store || !size.w) return;
    const key = `${JSON.stringify(pf)}|${store.n}`;
    if (fitted.current === key) return;
    fitted.current = key;
    fit();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store, size.w, fit]);

  useEffect(() => { setSel(null); setPick(null); setWin(null); setPlaying(false); }, [pointsQ.data]);

  // online tiles
  useEffect(() => {
    const ot = manifest.data?.online_tiles;
    if (online && ot) tiles.current = new TileCache(ot.url, () => schedule(), ot.max_zoom);
    else tiles.current = null;
    schedule();
  }, [online, manifest.data, schedule]);

  // ------------------------------------------------------------------------------------------- interaction
  const drag = useRef<{ x: number; y: number; cx: number; cy: number; moved: boolean; id: number } | null>(null);
  const zoomAt = useCallback((dz: number, mx?: number, my?: number) => {
    const v = view.current;
    const x = mx ?? v.w / 2, y = my ?? v.h / 2;
    const s0 = 256 * 2 ** v.z;
    const wx = v.cx + (x - v.w / 2) / s0, wy = v.cy + (y - v.h / 2) / s0;
    const z = Math.max(MIN_Z, Math.min(MAX_Z, v.z + dz));
    const s1 = 256 * 2 ** z;
    setView({ z, cx: wx - (x - v.w / 2) / s1, cy: wy - (y - v.h / 2) / s1 });
  }, [setView]);

  useEffect(() => {
    const el = dataCv.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const dz = -e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0025);
      zoomAt(Math.max(-1, Math.min(1, dz)), e.clientX - r.left, e.clientY - r.top);
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [zoomAt]);

  const local = (e: { clientX: number; clientY: number }) => {
    const r = dataCv.current?.getBoundingClientRect();
    return { x: e.clientX - (r?.left ?? 0), y: e.clientY - (r?.top ?? 0) };
  };

  const onPointerDown = (e: React.PointerEvent) => {
    if (e.button !== 0) return;
    (e.target as Element).setPointerCapture(e.pointerId);
    drag.current = { x: e.clientX, y: e.clientY, cx: view.current.cx, cy: view.current.cy, moved: false, id: e.pointerId };
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const dg = drag.current;
    if (dg) {
      const dx = e.clientX - dg.x, dy = e.clientY - dg.y;
      if (!dg.moved && Math.hypot(dx, dy) < 4) return;
      dg.moved = true;
      const s = 256 * 2 ** view.current.z;
      setView({ cx: dg.cx - dx / s, cy: dg.cy - dy / s });
      if (tipRef.current) tipRef.current.hidden = true;
      return;
    }
    const { x, y } = local(e);
    const c = hitCluster(clusters.current, x, y);
    const el = dataCv.current;
    if (el) el.style.cursor = c ? 'pointer' : 'grab';
    const tip = tipRef.current;
    if (tip && store) {
      if (c) {
        tip.hidden = false;
        tip.style.transform = `translate(${Math.round(x + 14)}px, ${Math.round(y + 12)}px)`;
        if (c.n === 1) {
          const i = c.members[0];
          const t = store.t[i];
          tip.textContent = `${KIND_LABEL[KINDS[store.kind[i]]]} · ${Number.isNaN(t) ? 'undated' : fmtDate(isoOf(t), { seconds: false })}`;
        } else {
          tip.textContent = `${fmtNum(c.n)} records · ${KINDS.map((k, n) => (c.kinds[n] ? `${c.kinds[n]} ${KIND_LABEL[k].toLowerCase()}` : '')).filter(Boolean).join(', ')} — click to zoom in`;
        }
      } else tip.hidden = true;
    }
  };
  const onPointerUp = (e: React.PointerEvent) => {
    const dg = drag.current;
    drag.current = null;
    if (!dg || dg.moved) return;
    const { x, y } = local(e);
    const c = hitCluster(clusters.current, x, y);
    setPick(null);
    if (!c) { setSel(null); return; }
    if (c.n === 1) { setSel({ i: c.members[0] }); return; }
    // zoom into the cluster; when it cannot be split any further, list its records
    if (store) {
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (const i of c.members) { x0 = Math.min(x0, store.x[i]); x1 = Math.max(x1, store.x[i]); y0 = Math.min(y0, store.y[i]); y1 = Math.max(y1, store.y[i]); }
      const v = view.current;
      const nv = fitView({ x0, y0, x1, y1 }, v.w, v.h, 80, MIN_Z, MAX_Z);
      if (nv.z - v.z < 0.25 || (x1 - x0) * 256 * 2 ** MAX_Z < 2) {
        setSel(null);
        setPick({ members: c.members.slice(0, 200), x, y });
      } else {
        setSel(null);
        setView({ cx: nv.cx, cy: nv.cy, z: Math.min(nv.z, v.z + 4) });
      }
    }
  };
  const onKey = (e: React.KeyboardEvent) => {
    const s = 256 * 2 ** view.current.z, step = 80 / s;
    const k = e.key;
    if (k === '+' || k === '=') zoomAt(0.5);
    else if (k === '-' || k === '_') zoomAt(-0.5);
    else if (k === 'ArrowLeft') setView({ cx: view.current.cx - step });
    else if (k === 'ArrowRight') setView({ cx: view.current.cx + step });
    else if (k === 'ArrowUp') setView({ cy: view.current.cy - step });
    else if (k === 'ArrowDown') setView({ cy: view.current.cy + step });
    else if (k === '0') fit();
    else if (k === 'Escape') { setSel(null); setPick(null); return; }
    else return;
    e.preventDefault();
  };

  // ------------------------------------------------------------------------------------------- time slider
  const hasTime = !!store && store.tmax >= store.tmin;
  const span = hasTime ? Math.max(1, store!.tmax - store!.tmin) : 1;
  const w0 = win ? win[0] : store?.tmin ?? 0, w1 = win ? win[1] : store?.tmax ?? 0;
  const bins = useMemo(() => {
    const n = 72;
    const out = new Array(n).fill(0);
    if (!store || !hasTime) return out;
    const kmask = KINDS.map((k) => kinds.has(k));
    for (let i = 0; i < store.n; i++) {
      const t = store.t[i];
      if (Number.isNaN(t) || !kmask[store.kind[i]]) continue;
      out[Math.min(n - 1, Math.floor(((t - store.tmin) / span) * n))]++;
    }
    return out;
  }, [store, hasTime, span, kinds]);
  const binMax = Math.max(1, ...bins);

  useEffect(() => {
    if (!playing || !store) return;
    const id = window.setInterval(() => {
      setWin((cur) => {
        const a = cur ? cur[0] : store.tmin, b = cur ? cur[1] : store.tmax;
        let width = b - a;
        if (width >= span * 0.999) width = span / 10;
        const stepS = Math.max(width / 12, span / 400);
        let na = (cur && width < span * 0.999 ? a : store.tmin - width) + stepS;
        if (na + width > store.tmax + stepS) { setPlaying(false); na = store.tmax - width; }
        return [na, na + width];
      });
    }, 160);
    return () => window.clearInterval(id);
  }, [playing, store, span]);

  // ------------------------------------------------------------------------------------------- popup data
  const selRow = sel && store ? { item: store.item[sel.i], artifact: store.artifact[sel.i], lat: store.lat[sel.i], lon: store.lon[sel.i] } : null;
  const detail = useQuery({
    queryKey: ['case', caseId, 'map-detail', selRow?.item],
    enabled: !!selRow,
    staleTime: 60_000,
    queryFn: ({ signal }) => xapi.locations(caseId, { item_id: selRow!.item, page_size: 10000 } as never, signal),
  });
  const row: LocationRow | undefined = selRow
    ? detail.data?.items.find((r) => r.artifact_id === selRow.artifact && r.lat === selRow.lat && r.lon === selRow.lon)
      ?? detail.data?.items.find((r) => r.artifact_id === selRow.artifact)
    : undefined;
  useEffect(() => { schedule(); }, [row, schedule]);

  // ------------------------------------------------------------------------------------------- online tiles
  const ot = manifest.data?.online_tiles;
  const toggleOnline = (on: boolean) => {
    if (!on) {
      setOnline(false);
      mapApi.event(caseId, 'online_tiles.disabled').catch(() => undefined);
      return;
    }
    setAskOnline(true);
  };
  const confirmOnline = async () => {
    setAskOnline(false);
    try {
      await mapApi.event(caseId, 'online_tiles.enabled', { tile_server: ot?.url });
    } catch (e) {
      notify('alert', 'Online map not enabled', (e as Error).message);
      return;
    }
    setOnline(true);
  };

  // ------------------------------------------------------------------------------------------- PNG export
  const filterText = useMemo(() => {
    const parts: string[] = [];
    if (filters.custodian) parts.push(`custodian ${filters.custodian}`);
    if (filters.evidence_id) parts.push(`evidence #${filters.evidence_id}`);
    if (filters.source) parts.push(`source ${filters.source}`);
    if (filters.date_from || filters.date_to) parts.push(`dates ${filters.date_from || '…'} to ${filters.date_to || '…'}`);
    const off = KINDS.filter((k) => !kinds.has(k) && kindCounts.all[KINDS.indexOf(k)]);
    if (off.length) parts.push(`hidden: ${off.map((k) => KIND_LABEL[k]).join(', ')}`);
    return parts.length ? parts.join(' · ') : 'no filters';
  }, [filters, kinds, kindCounts]);

  const exportPng = async () => {
    if (!bm || !store) return;
    setExporting(true);
    try {
      const v = view.current;
      const scale = 2;
      const legendH = 118;
      const make = (withTiles: boolean) => {
        const cv = document.createElement('canvas');
        cv.width = v.w * scale; cv.height = (v.h + legendH) * scale;
        const ctx = cv.getContext('2d')!;
        ctx.scale(scale, scale);
        const p = readPalette(wrap.current!);
        const lightP = p;
        if (withTiles && tiles.current) {
          ctx.fillStyle = p.water; ctx.fillRect(0, 0, v.w, v.h);
          tiles.current.draw(ctx, v);
          drawBasemap(ctx, bm, v, p, { labels: false, vectorOver: true });
        } else drawBasemap(ctx, bm, v, p, { labels });
        if (mode === 'heat') drawHeat(ctx, store, active, v, p);
        else {
          if (lines) drawLines(ctx, store, active, activeMask, v, p);
          drawClusters(ctx, store, cluster(store, active, v), p, sel?.i ?? null);
        }
        // scale bar on the map
        const sb = scaleBar(v);
        ctx.fillStyle = lightP.card; ctx.globalAlpha = 0.85; ctx.fillRect(10, v.h - 34, sb.px + 20, 24); ctx.globalAlpha = 1;
        ctx.strokeStyle = lightP.ink; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(20, v.h - 20); ctx.lineTo(20, v.h - 15); ctx.lineTo(20 + sb.px, v.h - 15); ctx.lineTo(20 + sb.px, v.h - 20); ctx.stroke();
        ctx.fillStyle = lightP.ink; ctx.font = `600 10.5px ${p.font}`; ctx.textBaseline = 'alphabetic';
        ctx.fillText(sb.label, 22, v.h - 22);
        // legend panel
        ctx.fillStyle = p.card; ctx.fillRect(0, v.h, v.w, legendH);
        ctx.fillStyle = p.line; ctx.fillRect(0, v.h, v.w, 1);
        ctx.fillStyle = p.ink; ctx.font = `700 13px ${p.font}`; ctx.textBaseline = 'middle';
        ctx.fillText(`${caseName || caseId} — Locations map`, 14, v.h + 18);
        ctx.font = `500 11px ${p.font}`; ctx.fillStyle = p.label;
        const t0 = Number.isFinite(w0) && hasTime ? fmtDate(isoOf(w0), { seconds: false }) : '—';
        const t1 = Number.isFinite(w1) && hasTime ? fmtDate(isoOf(w1), { seconds: false }) : '—';
        ctx.fillText(`${fmtNum(active.length)} of ${fmtNum(store.n)} records shown${full ? '' : ` · time window ${t0} – ${t1}`}${full && store.undated ? ` (incl. ${store.undated} undated)` : ''} · filters: ${filterText}`, 14, v.h + 38);
        let lx = 14;
        const ly = v.h + 62;
        KINDS.forEach((k, n) => {
          if (!kindCounts.all[n]) return;
          ctx.beginPath(); markerPath(ctx, k, lx + 6, ly, 5.5); ctx.fillStyle = p.kinds[k]; ctx.fill();
          ctx.fillStyle = p.ink; ctx.font = `500 11px ${p.font}`;
          const txt = `${KIND_LABEL[k]} (${fmtNum(kindCounts.shown[n])})`;
          ctx.fillText(txt, lx + 16, ly);
          lx += 16 + ctx.measureText(txt).width + 18;
        });
        if (mode === 'heat') { ctx.fillStyle = p.label; ctx.fillText('Heat layer: density of the records shown', lx, ly); }
        ctx.font = `500 10px ${p.font}`; ctx.fillStyle = p.label2;
        const center = `${yToLat(v.cy).toFixed(4)}, ${xToLon(v.cx).toFixed(4)}`;
        ctx.fillText(`View centre ${center} (WGS 84) · zoom ${v.z.toFixed(2)} · Web Mercator · scale bar valid at the centre latitude · times in ${tzSuffix()}`, 14, v.h + 84);
        const attr = `${manifest.data?.attribution ?? 'Basemap: Natural Earth (public domain)'}${withTiles ? ` · Tiles ${ot?.attribution ?? '© OpenStreetMap contributors'}` : ''} · Boundaries illustrative (India point of view), not authoritative · Exported ${new Date().toISOString().replace(/\.\d+Z$/, 'Z')} by Case Analyser`;
        ctx.fillText(attr, 14, v.h + 102);
        return cv;
      };
      let cv = make(online);
      let blob: Blob | null = null;
      let tilesOmitted = false;
      try {
        blob = await new Promise<Blob | null>((res) => cv.toBlob(res, 'image/png'));
      } catch {
        tilesOmitted = true;
        cv = make(false);
        blob = await new Promise<Blob | null>((res) => cv.toBlob(res, 'image/png'));
      }
      if (!blob) throw new Error('The map could not be rendered to PNG.');
      const name = stampedName('locations-map', 'png', caseName);
      const v2 = view.current;
      const up = await mapApi.uploadPng(caseId, blob, name, {
        center: [Number(yToLat(v2.cy).toFixed(6)), Number(xToLon(v2.cx).toFixed(6))], zoom: Number(v2.z.toFixed(2)),
        filters: pf, kinds: [...kinds], mode, shown: active.length, total: store.n,
        window: full ? null : [isoOf(w0), isoOf(w1)], online_tiles: online && !tilesOmitted,
      });
      await saveApiFile(up.url, up.name, 'PNG image (*.png)', notify);
      if (tilesOmitted) notify('warn', 'Online tiles omitted', 'The tile server did not allow its images to be exported; the PNG uses the offline basemap.');
    } catch (e) {
      notify('alert', 'Export failed', (e as Error).message);
    } finally {
      setExporting(false);
    }
  };

  // read-only introspection for the UI tests (tests/ui/map.spec.js): marker positions and the last frame time
  useEffect(() => {
    const el = dataCv.current as (HTMLCanvasElement & { __map?: unknown }) | null;
    if (!el) return;
    el.__map = {
      clusters: () => clusters.current.map((c) => ({ x: c.sx, y: c.sy, n: c.n })),
      view: () => ({ ...view.current }),
      lastFrameMs: () => renderMs.current,
      lastBaseMs: () => baseMs.current,
      renderNow: () => { render(); return renderMs.current; },
    };
  }, [render]);

  // ------------------------------------------------------------------------------------------- UI
  const loading = manifest.isLoading || layersQ.isLoading || pointsQ.isLoading;
  const toggleKind = (k: MarkerKind) => setKinds((cur) => {
    const n = new Set(cur);
    if (n.has(k)) n.delete(k); else n.add(k);
    return n;
  });
  const pct = (t: number) => (hasTime ? ((t - store!.tmin) / span) * 100 : 0);
  const sb0 = scaleBar(view.current);

  return (
    <div className={cx('mv', className)} style={style} data-testid="map-view">
      <div
        ref={wrap}
        className="mv-stage"
        tabIndex={0}
        role="application"
        aria-roledescription="map"
        aria-label={`Map of ${fmtNum(active.length)} location records. Drag to pan, mouse wheel or + and − to zoom, arrow keys to move, 0 to fit.`}
        onKeyDown={onKey}
      >
        <canvas ref={baseCv} className="mv-canvas" aria-hidden="true" />
        <canvas
          ref={dataCv}
          className="mv-canvas mv-canvas--data"
          data-testid="map-canvas"
          data-shown={active.length}
          data-total={store?.n ?? 0}
          aria-hidden="true"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerLeave={() => { if (tipRef.current) tipRef.current.hidden = true; }}
          onDoubleClick={(e) => { const { x, y } = local(e); zoomAt(1, x, y); }}
        />
        <div ref={tipRef} className="mv-tip" hidden role="tooltip" />

        {loading && (
          <div className="mv-loading"><Skeleton variant="rect" width={220} height={14} /><span className="ui-small ui-muted">Loading offline map…</span></div>
        )}
        {(manifest.isError || pointsQ.isError) && (
          <div className="mv-center">
            <EmptyState title="The map could not be loaded" description={((manifest.error || pointsQ.error) as Error)?.message} actions={<Button size="sm" onClick={() => { manifest.refetch(); pointsQ.refetch(); }}>Retry</Button>} />
          </div>
        )}
        {store && !store.n && !loading && (
          <div className="mv-center mv-center--soft"><span className="ui-small">No location records match these filters.</span></div>
        )}

        {/* toolbar */}
        <div className="mv-tools" role="toolbar" aria-label="Map tools">
          <IconButton variant="card" size="sm" label="Zoom in (+)" icon={<Plus size={16} />} onClick={() => zoomAt(1)} />
          <IconButton variant="card" size="sm" label="Zoom out (−)" icon={<Minus size={16} />} onClick={() => zoomAt(-1)} />
          <IconButton variant="card" size="sm" label="Fit to data (0)" icon={<Crosshair size={16} />} onClick={fit} />
          <span className="mv-tools__sep" />
          <IconButton variant="card" size="sm" label="Heat layer" pressed={mode === 'heat'} icon={<Flame size={16} />} onClick={() => setMode(mode === 'heat' ? 'markers' : 'heat')} />
          <IconButton variant="card" size="sm" label="Trips and paths" pressed={lines} icon={<Route size={16} />} onClick={() => setLines(!lines)} disabled={mode === 'heat'} />
          <IconButton variant="card" size="sm" label="Place labels" pressed={labels} icon={<Tags size={16} />} onClick={() => setLabels(!labels)} />
          <IconButton ref={layersBtn} variant="card" size="sm" label="Map layers and online street map" pressed={layersOpen} icon={<Layers size={16} />} onClick={() => setLayersOpen(!layersOpen)} />
          <span className="mv-tools__sep" />
          <Tooltip content="Export the current view as PNG (legend, scale bar, attribution)">
            <Button size="sm" variant="secondary" leadingIcon={<Download size={14} />} loading={exporting} disabled={!bm || !store} onClick={exportPng}>PNG</Button>
          </Tooltip>
        </div>
        <Popover open={layersOpen} onClose={() => setLayersOpen(false)} anchor={layersBtn.current} insideRefs={[layersBtn]} placement="bottom-end" aria-label="Map layers">
          <div className="mv-layers">
            <div className="ui-micro ui-muted">Basemap</div>
            <p className="ui-small">Offline: Natural Earth (public domain) — countries (India point of view), states, roads, railways, airports, ports, towns. No network is used.</p>
            <Toggle
              size="sm"
              label={<span className="mv-inline"><Globe size={14} /> Online street map (OpenStreetMap)</span>}
              description={ot?.allowed === false ? 'Disabled by the administrator.' : 'Off by default. Sends the viewed area to tile.openstreetmap.org.'}
              checked={online}
              disabled={ot?.allowed === false}
              onChange={toggleOnline}
            />
            {manifest.data?.boundary_note && <p className="ui-micro ui-muted mv-layers__note">{manifest.data.boundary_note}</p>}
          </div>
        </Popover>

        {/* legend */}
        <div className="mv-legend" role="group" aria-label="Marker kinds (click to show or hide)">
          {KINDS.map((k, n) => kindCounts.all[n] ? (
            <button key={k} type="button" className={cx('mv-legend__item', !kinds.has(k) && 'is-off')} aria-pressed={kinds.has(k)} onClick={() => toggleKind(k)} data-kind={k}>
              <KindGlyph kind={k} />
              <span>{KIND_LABEL[k]}</span>
              <span className="mv-legend__n ui-tnum">{fmtNum(kindCounts.shown[n])}</span>
            </button>
          ) : null)}
          {mode === 'heat' && <span className="mv-legend__heat" aria-label="Heat scale, low to high"><span>low</span><i /><span>high</span></span>}
        </div>

        {/* scale + attribution */}
        <div className="mv-foot">
          <div ref={scaleRef} className="mv-scale" aria-label="Scale bar">
            <span className="mv-scale__label ui-tnum">{sb0.label}</span>
            <span className="mv-scale__bar" style={{ width: sb0.px }} />
          </div>
          <div className="mv-attr">
            {online ? <>{ot?.attribution} · </> : null}
            <a href={manifest.data?.licence_url ?? '/api/basemap/licence'} target="_blank" rel="noreferrer">{manifest.data?.attribution ?? 'Basemap: Natural Earth'}</a>
            {online && <Badge tone="warn" size="sm" variant="soft">Online</Badge>}
          </div>
        </div>

        {/* marker popup */}
        {sel && store && (
          <div ref={popRef} className="mv-pop" role="dialog" aria-label="Location record" data-testid="map-popup">
            <div className="mv-pop__head">
              <KindGlyph kind={KINDS[store.kind[sel.i]]} />
              <span className="ui-micro ui-muted">{KIND_LABEL[KINDS[store.kind[sel.i]]]}</span>
              <IconButton size="sm" variant="ghost" label="Close" icon={<X size={14} />} onClick={() => setSel(null)} />
            </div>
            {!row ? (
              detail.isError ? <p className="ui-small">{(detail.error as Error).message}</p> : <Skeleton lines={3} />
            ) : (
              <>
                <div className="mv-pop__body">
                  {(row.source === 'exif' || row.source === 'video' || (row.source === 'takeout' && !row.kind)) && (
                    <img className="mv-pop__thumb" src={api.thumbUrl(caseId, row.item_id)} alt="" loading="lazy" onError={(e) => { (e.target as HTMLImageElement).style.display = 'none'; }} />
                  )}
                  <div className="mv-pop__text">
                    <div className="mv-pop__title" title={rowTitle(row)}>{rowTitle(row)}</div>
                    <div className="ui-small ui-tnum">{row.ts ? fmtDate(row.ts) : 'No time recorded'}</div>
                    {(row as LocationRow & { time_basis?: string }).time_basis && <div className="mv-pop__basis">{(row as LocationRow & { time_basis?: string }).time_basis}</div>}
                  </div>
                </div>
                <dl className="mv-pop__dl">
                  <dt>Nearest place</dt>
                  <dd>{row.place ? <>{row.place.name}{row.place.admin ? `, ${row.place.admin}` : ''} <span className="ui-muted">({row.place.distance_km.toFixed(1)} km, derived)</span></> : <span className="ui-muted">none in gazetteer</span>}</dd>
                  <dt>Coordinates</dt>
                  <dd className="mv-inline"><span className="ui-mono">{row.lat}, {row.lon}</span><CopyButton value={`${row.lat}, ${row.lon}`} label="Copy coordinates" /></dd>
                  {row.end_lat != null && <><dt>Trip end</dt><dd className="ui-mono">{row.end_lat}, {row.end_lon}{row.end_place ? <span className="ui-muted"> · near {row.end_place.name}</span> : null}</dd></>}
                  <dt>Source item</dt>
                  <dd><span className="mv-pop__src" title={row.vpath}>{row.item_name}</span>{row.custodian ? <span className="ui-muted"> · {row.custodian}</span> : null}</dd>
                  <dt>Basis</dt>
                  <dd className="ui-muted">{row.basis}</dd>
                </dl>
                <div className="mv-pop__actions">
                  <Button size="sm" variant="primary" onClick={() => openItem(row.item_id)}>Open item</Button>
                  <BookmarkButton caseId={caseId} compact target={{ kind: 'artifact', artifact_id: row.artifact_id }} defaultTitle={`${rowTitle(row)} — ${row.lat}, ${row.lon}`} />
                </div>
              </>
            )}
          </div>
        )}

        {/* records of a cluster that cannot be split further (same position) */}
        {pick && store && (
          <div className="mv-pick" style={{ transform: `translate(${Math.min(Math.max(8, pick.x + 14), size.w - 300)}px, ${Math.min(Math.max(8, pick.y - 20), size.h - 280)}px)` }} role="dialog" aria-label="Records at this position">
            <div className="mv-pop__head">
              <span className="ui-small"><b>{fmtNum(pick.members.length)}</b> records at this position</span>
              <IconButton size="sm" variant="ghost" label="Close" icon={<X size={14} />} onClick={() => setPick(null)} />
            </div>
            <ul className="mv-pick__list ui-scroll">
              {pick.members.map((i) => (
                <li key={i}>
                  <button type="button" onClick={() => { setPick(null); setSel({ i }); }}>
                    <KindGlyph kind={KINDS[store.kind[i]]} size={12} />
                    <span>{KIND_LABEL[KINDS[store.kind[i]]]}</span>
                    <span className="ui-muted ui-tnum">{Number.isNaN(store.t[i]) ? 'undated' : fmtDate(isoOf(store.t[i]), { seconds: false })}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      {/* time slider */}
      {hasTime && (
        <div className="mv-time" role="group" aria-label="Time window">
          <IconButton size="sm" variant={playing ? 'solid' : 'soft'} label={playing ? 'Pause' : 'Play through time'} icon={playing ? <Pause size={14} /> : <Play size={14} />} onClick={() => setPlaying(!playing)} />
          <div className="mv-time__track">
            <div className="mv-time__bins" aria-hidden="true">
              {bins.map((b, k) => {
                const t = store!.tmin + (k / bins.length) * span;
                const inWin = t + span / bins.length >= w0 && t <= w1;
                return <i key={k} className={cx(inWin && 'is-in')} style={{ height: `${b ? Math.max(8, (b / binMax) * 100) : 0}%` }} />;
              })}
            </div>
            <div className="mv-time__sel" style={{ left: `${pct(w0)}%`, width: `${Math.max(0.5, pct(w1) - pct(w0))}%` }} aria-hidden="true" />
            <input
              type="range" className="mv-time__in" aria-label="Window start"
              min={store!.tmin} max={store!.tmax} step={Math.max(1, span / 1000)} value={w0}
              onChange={(e) => { setPlaying(false); const a = Math.min(Number(e.target.value), w1); setWin([a, w1]); }}
            />
            <input
              type="range" className="mv-time__in" aria-label="Window end"
              min={store!.tmin} max={store!.tmax} step={Math.max(1, span / 1000)} value={w1}
              onChange={(e) => { setPlaying(false); const b = Math.max(Number(e.target.value), w0); setWin([w0, b]); }}
            />
          </div>
          <div className="mv-time__labels ui-small ui-tnum" data-testid="map-window">
            <span>{fmtDate(isoOf(w0), { seconds: false })}</span>
            <span className="ui-muted">→</span>
            <span>{fmtDate(isoOf(w1), { seconds: false })}</span>
            {!full && store!.undated > 0 && <span className="ui-muted"> · {store!.undated} undated hidden</span>}
          </div>
          {!full && <Button size="sm" variant="ghost" onClick={() => { setPlaying(false); setWin(null); }}>All time</Button>}
        </div>
      )}

      <Dialog
        open={askOnline}
        onClose={() => setAskOnline(false)}
        title="Use the online street map?"
        description="The offline basemap never uses the network. Online tiles do."
        size="sm"
        footer={<><Button variant="ghost" onClick={() => setAskOnline(false)}>Keep offline</Button><Button variant="primary" onClick={confirmOnline}>Use online tiles</Button></>}
      >
        <p className="ui-small">{ot?.warning}</p>
        <p className="ui-small ui-muted">Switching this on is recorded in the case audit log. It stays on only for this map session.</p>
      </Dialog>
    </div>
  );
}
