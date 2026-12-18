// Route /cases/:caseId/provenance?item=|artifact=|identifier=&depth=&conf=&node= — file provenance ("Connections" as in
// AXIOM): where a file came from and what happened to it, across artifact types. Every link names its matching rule
// and confidence; nodes are never merged. Backend: analyser/features/connections_provenance.py.
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY, type SimulationLinkDatum, type SimulationNodeDatum,
} from 'd3-force';
import { select } from 'd3-selection';
import { zoom, zoomIdentity, type ZoomBehavior } from 'd3-zoom';
import {
  ArrowUpRight, AtSign, CalendarClock, Cloud, Copy, Cpu, Crosshair, Download, FileText, FolderOpen, Fingerprint, Globe, HardDrive,
  History, Link2, Maximize2, MessageSquare, Play, RefreshCw, Route, ScrollText, ShieldAlert, Trash2, Usb, UserRound,
} from 'lucide-react';
import { Badge, Button, Card, EmptyState, IconButton, PillTabs, SearchField, Skeleton, cx } from '../../ui';
import { useCaseId, useTrackJob } from '../../lib/hooks';
import { fmtDate, fmtNum, useTzDisplay } from '../../lib/format';
import { copyText } from '../../lib/clipboard';
import { toast } from '../../components/ui';
import { openItemWindow } from '../../examine/itemMenu';
import { analyseItemHref } from '../core/api';
import { BookmarkButton } from '../core/BookmarkDialog';
import { categoryVar } from '../core/parts';
import { provApi, superTimelineHref, type Confidence, type ProvEdge, type ProvGraph, type ProvNode } from './api';
import '../core/core.css';
import './connections.css';

type N = ProvNode & SimulationNodeDatum & { r: number; deg: number; isRoot: boolean };
type E = Omit<ProvEdge, 'source' | 'target'> & SimulationLinkDatum<N> & { source: N; target: N };

const W = 1200, H = 760;
export const REL_LABEL: Record<string, string> = {
  downloaded: 'downloaded as', download_origin: 'downloaded from', referrer: 'referrer', zone_identifier: 'Zone.Identifier',
  opened: 'opened', recent: 'recent documents', dialog: 'open/save dialog', folder_browsed: 'folder browsed', executed: 'executed',
  inventoried: 'Amcache', resource_usage: 'SRUM usage', deleted: 'Recycle Bin', journal: 'USN journal', chat_attachment: 'chat attachment',
  visited: 'visited', cloud: 'cloud copy', copy: 'identical copy', same_name_size: 'same name + size', attachment_of: 'attached to',
  inside: 'inside', on_volume: 'on volume', volume_device: 'USB device', recorded_in: 'device record', loaded_by: 'Prefetch reference',
  same_identifier: 'same identifier', mentions: 'mentions', communicated: 'communicated', belongs_to: 'person profile',
  records_identifier: 'records identifier', attachment: 'attachment', recorded: 'recorded',
};
const CONF_LABEL: Record<Confidence, string> = { high: 'High', medium: 'Medium', low: 'Low' };
const CONF_TONE: Record<Confidence, 'success' | 'warn' | 'alert'> = { high: 'success', medium: 'warn', low: 'alert' };

function artIcon(t?: string | null) {
  const s = t || '';
  if (s === 'web.download') return Download;
  if (s.startsWith('web.')) return Globe;
  if (s === 'win.lnk' || s === 'win.jumplist') return Link2;
  if (s === 'win.mru') return History;
  if (s === 'win.shellbag') return FolderOpen;
  if (s === 'win.amcache') return Cpu;
  if (['win.prefetch', 'win.bam', 'win.userassist', 'win.srum.app'].includes(s)) return Play;
  if (s === 'win.recycle') return Trash2;
  if (s === 'win.usn' || s === 'fs.logfile') return ScrollText;
  if (s === 'chat.message' || s === 'phone.email') return MessageSquare;
  if (s === 'drive.metadata') return Cloud;
  if (s.startsWith('win.usb') || s === 'win.mounted_device') return Usb;
  return ScrollText;
}
export function nodeIcon(n: ProvNode) {
  switch (n.kind) {
    case 'item': return n.sub === 'Zone.Identifier' ? ShieldAlert : FileText;
    case 'artifact': return artIcon(n.sub);
    case 'url': return Globe;
    case 'volume': return HardDrive;
    case 'device': return Usb;
    case 'identifier': return Fingerprint;
    case 'person': return UserRound;
    default: return AtSign;
  }
}
const KIND_LABEL: Record<string, string> = {
  item: 'File / item', artifact: 'Record', url: 'URL', volume: 'Volume', device: 'USB device', identifier: 'Identifier', person: 'Person profile', entity: 'Entity',
};
const fillOf = (n: ProvNode) => (n.kind === 'item' ? categoryVar(String(n.sub || '')) : `var(--cn-${n.kind}, var(--ink-3))`);

function layout(g: ProvGraph) {
  const deg = new Map<string, number>();
  g.edges.forEach((e) => { deg.set(e.source, (deg.get(e.source) || 0) + 1); deg.set(e.target, (deg.get(e.target) || 0) + 1); });
  const ns: N[] = g.nodes.map((n) => {
    const isRoot = n.id === g.root;
    return { ...n, deg: deg.get(n.id) || 0, isRoot, r: isRoot ? 22 : n.kind === 'artifact' || n.kind === 'item' ? 15 : 13, x: isRoot ? 0 : undefined, y: isRoot ? 0 : undefined, fx: isRoot ? 0 : undefined, fy: isRoot ? 0 : undefined };
  });
  const byId = new Map(ns.map((n) => [n.id, n]));
  const es = g.edges.filter((e) => byId.has(e.source) && byId.has(e.target)).map((e) => ({ ...e, source: byId.get(e.source)!, target: byId.get(e.target)! })) as E[];
  const sim = forceSimulation<N>(ns)
    .force('link', forceLink<N, E>(es).id((d) => d.id).distance((e) => 150 + (e.source.isRoot || e.target.isRoot ? 60 : 0)).strength(0.5))
    .force('charge', forceManyBody<N>().strength(-900))
    .force('collide', forceCollide<N>().radius((d) => d.r + 40))
    .force('x', forceX(0).strength(0.03)).force('y', forceY(0).strength(0.05))
    .stop();
  for (let i = 0; i < 400; i++) sim.tick();
  return { ns, es, byId };
}

/** Compact graph label: record titles lose their "Type: " prefix (the icon says it). */
function shortLabel(n: ProvNode, max: number): string {
  let t = n.label || '';
  if (n.kind === 'artifact') t = t.replace(/^[A-Za-z /()]+:\s*/, '');
  if (n.kind === 'url') t = t.replace(/^https?:\/\//, '');
  return t.length > max ? `${t.slice(0, max - 1)}…` : t;
}

function edgeDash(c: Confidence) { return c === 'high' ? undefined : c === 'medium' ? '7 5' : '2 5'; }

export function ProvenancePage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  useTzDisplay();
  const [params, setParams] = useSearchParams();
  const itemId = Number(params.get('item')) || undefined;
  const artifactId = Number(params.get('artifact')) || undefined;
  const identifier = params.get('identifier') || undefined;
  const depth = params.get('depth') === '1' ? 1 : 2;
  const conf = (['high', 'medium', 'low'].includes(params.get('conf') || '') ? params.get('conf') : 'low') as Confidence;
  const selId = params.get('node');
  const hasRoot = !!(itemId || artifactId || identifier);
  const setParam = (patch: Record<string, string | null>, replace = false) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) { if (v == null || v === '') p.delete(k); else p.set(k, v); }
    setParams(p, { replace });
  };

  const q = useQuery({
    queryKey: ['case', cid, 'provenance', { itemId, artifactId, identifier, depth, conf }],
    queryFn: () => (itemId ? provApi.item(cid, itemId, { depth, min_confidence: conf })
      : artifactId ? provApi.artifact(cid, artifactId, { depth, min_confidence: conf })
        : provApi.identifier(cid, identifier!)),
    enabled: hasRoot,
    placeholderData: (p) => p,
    meta: { silent: true },
  });
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useTrackJob(jobId).data;
  const rebuild = useMutation({
    mutationFn: () => provApi.rebuild(cid),
    onSuccess: (r) => setJobId(r.job_id),
    onError: (e) => toast('error', 'Could not rebuild the match index', (e as Error).message),
  });
  useEffect(() => {
    if (job?.status === 'done') { toast('success', 'Match index rebuilt', job.message || ''); qc.invalidateQueries({ queryKey: ['case', cid, 'provenance'] }); setJobId(null); }
    if (job?.status === 'failed') { toast('error', 'Index rebuild failed', job.message || ''); setJobId(null); }
  }, [job?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  const lay = useMemo(() => (q.data ? layout(q.data) : null), [q.data]);
  const neighbours = useMemo(() => {
    const m = new Map<string, Set<string>>();
    lay?.es.forEach((e) => {
      if (!m.has(e.source.id)) m.set(e.source.id, new Set());
      if (!m.has(e.target.id)) m.set(e.target.id, new Set());
      m.get(e.source.id)!.add(e.target.id); m.get(e.target.id)!.add(e.source.id);
    });
    return m;
  }, [lay]);

  // ------------------------------------------------ zoom
  const svgRef = useRef<SVGSVGElement>(null);
  const gRef = useRef<SVGGElement>(null);
  const zRef = useRef<ZoomBehavior<SVGSVGElement, unknown> | null>(null);
  useEffect(() => {
    if (!svgRef.current || !gRef.current) return;
    const z = zoom<SVGSVGElement, unknown>().scaleExtent([0.15, 6]).on('zoom', (ev) => gRef.current?.setAttribute('transform', ev.transform.toString()));
    zRef.current = z;
    select(svgRef.current).call(z).on('dblclick.zoom', null);
  }, [lay]);
  const fit = () => {
    if (!lay?.ns.length || !svgRef.current || !zRef.current) return;
    const xs = lay.ns.map((n) => n.x!), ys = lay.ns.map((n) => n.y!);
    const [x0, x1, y0, y1] = [Math.min(...xs) - 90, Math.max(...xs) + 90, Math.min(...ys) - 60, Math.max(...ys) + 60];
    const k = Math.min(W / (x1 - x0), H / (y1 - y0), 1.6);
    select(svgRef.current).call(zRef.current.transform, zoomIdentity.translate(W / 2, H / 2).scale(k).translate(-(x0 + x1) / 2, -(y0 + y1) / 2));
  };
  const focusOn = (id: string) => {
    const n = lay?.byId.get(id);
    if (!n || !svgRef.current || !zRef.current) return;
    select(svgRef.current).call(zRef.current.transform, zoomIdentity.translate(W / 2, H / 2).scale(1.5).translate(-n.x!, -n.y!));
  };
  useEffect(() => { fit(); }, [lay]); // eslint-disable-line react-hooks/exhaustive-deps

  const [hover, setHover] = useState<string | null>(null);
  const [tip, setTip] = useState<{ x: number; y: number; content: ReactNode } | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const showTip = (ev: React.MouseEvent, content: ReactNode) => {
    const r = wrapRef.current?.getBoundingClientRect();
    if (r) setTip({ x: ev.clientX - r.left + 14, y: ev.clientY - r.top + 14, content });
  };
  const active = hover || (selId && lay?.byId.has(selId) ? selId : null);
  const lit = (id: string) => !active || id === active || !!neighbours.get(active)?.has(id);
  const sel = selId ? lay?.byId.get(selId) ?? null : null;
  const root = lay?.byId.get(q.data?.root || '') ?? null;
  const [tab, setTab] = useState<'story' | 'node'>('story');
  const selectNode = (id: string | null, pan = false) => {
    setParam({ node: id }, true);
    if (id) setTab('node');
    if (id && pan) focusOn(id);
  };
  const recentre = (n: ProvNode) => {
    const patch: Record<string, string | null> = { item: null, artifact: null, identifier: null, node: null };
    if (n.kind === 'item') patch.item = String(n.ref_id);
    else if (n.kind === 'artifact') patch.artifact = String(n.ref_id);
    else if (n.kind === 'identifier' || n.kind === 'entity') patch.identifier = String(n.kind === 'entity' ? n.label : n.ref_id);
    else return;
    setParam(patch);
  };
  const openNode = (n: ProvNode) => {
    const iid = n.kind === 'item' ? Number(n.ref_id) : n.kind === 'artifact' ? Number(n.item_id) : null;
    if (iid) openItemWindow(cid, iid, n.label);
  };

  if (!hasRoot) return <ProvenanceStart onPick={(p) => setParam(p)} />;
  const edgesOf = (id: string) => (lay?.es || []).filter((e) => e.source.id === id || e.target.id === id);
  const data = q.data;
  const ruleLabel = (r: string) => data?.rules?.[r]?.label || r;

  return (
    <div className="fx-page fx-conn cn-page ui-app">
      <header className="fx-head">
        <div className="fx-head__title">
          <h1 className="ui-display-l">File provenance</h1>
          <div className="ui-muted fx-head__sub">
            {root ? <>Where <b className="fx-ink">{root.label}</b> came from and what happened to it · {fmtNum(lay?.ns.length ?? 0)} nodes · {fmtNum(lay?.es.length ?? 0)} links</> : q.isLoading ? 'Loading…' : ''}
          </div>
        </div>
        <div className="fx-head__actions">
          {data?.truncated && <Badge tone="warn" variant="soft" dot>Truncated — not every link is shown</Badge>}
          {data?.index && (!data.index.built || data.index.stale) && (
            <Button size="sm" variant="secondary" leadingIcon={<RefreshCw size={14} />} loading={rebuild.isPending || !!jobId}
              title={data.index.reason || 'The match index is not up to date'} onClick={() => rebuild.mutate()}>Rebuild match index</Button>
          )}
          <PillTabs aria-label="Minimum confidence" size="sm" value={conf} onChange={(v) => setParam({ conf: v === 'low' ? null : v, node: null })}
            items={[{ id: 'low', label: 'All links' }, { id: 'medium', label: 'Medium +' }, { id: 'high', label: 'High only' }]} />
          {!identifier && <PillTabs aria-label="Depth" size="sm" value={String(depth)} onChange={(v) => setParam({ depth: v === '1' ? '1' : null, node: null })}
            items={[{ id: '1', label: '1 hop' }, { id: '2', label: '2 hops' }]} />}
          <IconButton label="Fit to screen" icon={<Maximize2 size={16} />} onClick={fit} />
        </div>
      </header>

      <div className="fx-conn__cols">
        <Card className="fx-canvas" padding="none" aria-label="Provenance graph">
          <div ref={wrapRef} className="fx-canvas__wrap ui-dots">
            {q.isLoading && !lay ? <div className="fx-canvas__load"><Skeleton variant="rect" height={420} /></div>
              : q.error ? <EmptyState icon={<Route />} title="Provenance unavailable" description={(q.error as Error).message} />
              : !lay || lay.ns.length < 2 ? <EmptyState icon={<Route />} title="Nothing connected" description="No download, shortcut, registry, execution, copy or attachment record in the case refers to this item." />
              : (
                <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMid meet" className="fx-canvas__svg"
                  onClick={(e) => { if (e.target === svgRef.current) selectNode(null); }} role="img" aria-label={`Provenance graph of ${lay.ns.length} nodes`}>
                  <defs>
                    <marker id="cn-arrow" viewBox="0 0 10 10" refX="10" refY="5" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="9" orient="auto-start-reverse">
                      <path d="M0,0 L10,5 L0,10 z" style={{ fill: 'var(--ink-3)' }} />
                    </marker>
                  </defs>
                  <g ref={gRef}>
                    {lay.es.map((e, i) => {
                      const on = !active || e.source.id === active || e.target.id === active;
                      const dx = e.target.x! - e.source.x!, dy = e.target.y! - e.source.y!;
                      const len = Math.hypot(dx, dy) || 1;
                      const tx = e.target.x! - (dx / len) * (e.target.r + 3), ty = e.target.y! - (dy / len) * (e.target.r + 3);
                      const showLabel = !!active && on;
                      const mx = (e.source.x! + e.target.x!) / 2, my = (e.source.y! + e.target.y!) / 2;
                      return (
                        <g key={i} className={cx('cn-edge', `cn-edge--${e.confidence}`)}
                          onMouseMove={(ev) => showTip(ev, <><b>{REL_LABEL[e.kind] ?? e.kind}</b> · {CONF_LABEL[e.confidence]} confidence<div className="ui-small">{ruleLabel(e.rule)}</div>{e.detail && <div className="ui-small ui-muted">{e.detail}</div>}</>)}
                          onMouseLeave={() => setTip(null)}>
                          <line x1={e.source.x} y1={e.source.y} x2={tx} y2={ty} stroke="transparent" strokeWidth={12} />
                          <line x1={e.source.x} y1={e.source.y} x2={tx} y2={ty} className="cn-edge__line"
                            style={{ strokeOpacity: on ? (active ? 0.95 : 0.6) : 0.08, strokeDasharray: edgeDash(e.confidence) }} markerEnd="url(#cn-arrow)" />
                          {showLabel && <text x={mx} y={my - 4} textAnchor="middle" className="cn-edge__label" style={{ opacity: on ? 1 : 0.15 }}>{REL_LABEL[e.kind] ?? e.kind} · {e.rule}</text>}
                        </g>
                      );
                    })}
                    {lay.ns.map((n) => {
                      const isLit = lit(n.id);
                      const Icon = nodeIcon(n);
                      const r = n.r;
                      return (
                        <g key={n.id} transform={`translate(${n.x},${n.y})`} className="fx-node cn-node" tabIndex={-1} data-kind={n.kind}
                          onMouseEnter={() => setHover(n.id)} onMouseLeave={() => { setHover(null); setTip(null); }}
                          onMouseMove={(ev) => showTip(ev, <><b>{n.label}</b><div className="ui-small ui-muted">{KIND_LABEL[n.kind]}{n.sub ? ` · ${n.sub}` : ''}{n.ts ? ` · ${fmtDate(n.ts)}` : ''}{n.evidence ? ` · ${n.evidence}` : ''}</div></>)}
                          onClick={(ev) => { ev.stopPropagation(); selectNode(n.id); }}
                          onDoubleClick={(ev) => { ev.stopPropagation(); if (!n.isRoot) recentre(n); }}>
                          {n.kind === 'item'
                            ? <rect x={-r} y={-r} width={2 * r} height={2 * r} rx={r * 0.32} style={{ fill: fillOf(n), stroke: n.isRoot || n.id === selId ? 'var(--ink)' : 'var(--card)', strokeWidth: n.isRoot || n.id === selId ? 3 : 2, opacity: isLit ? 1 : 0.2 }} />
                            : <circle r={r} className="cn-node__disc" style={{ stroke: n.isRoot || n.id === selId ? 'var(--ink)' : undefined, strokeWidth: n.isRoot || n.id === selId ? 3 : undefined, opacity: isLit ? 1 : 0.2 }} />}
                          <Icon x={-8} y={-8} width={16} height={16} className="cn-node__icon" style={{ opacity: isLit ? 1 : 0.25 }} aria-hidden="true" />
                          {n.deleted && <circle cx={r - 2} cy={-r + 2} r={4.5} className="cn-node__deleted" />}
                          {(n.isRoot || (active ? isLit : true)) && (
                            <text y={r + 15} textAnchor="middle" className={cx('fx-node__label', n.isRoot && 'is-root')} style={{ opacity: isLit ? 1 : 0.2 }}>
                              {shortLabel(n, n.isRoot || n.id === active ? 48 : 26)}
                            </text>
                          )}
                        </g>
                      );
                    })}
                  </g>
                </svg>
              )}
            {tip && <div className="fx-tip" style={{ left: tip.x, top: tip.y }} role="tooltip">{tip.content}</div>}
            <div className="fx-legend" aria-label="Legend">
              <span><svg width="26" height="8" aria-hidden="true"><line x1="0" y1="4" x2="26" y2="4" className="cn-edge__line" /></svg>High</span>
              <span><svg width="26" height="8" aria-hidden="true"><line x1="0" y1="4" x2="26" y2="4" className="cn-edge__line" strokeDasharray="7 5" /></svg>Medium</span>
              <span><svg width="26" height="8" aria-hidden="true"><line x1="0" y1="4" x2="26" y2="4" className="cn-edge__line" strokeDasharray="2 5" /></svg>Low (name only / drive letter)</span>
              <span className="ui-muted">Square = file · circle = record / URL / device · double-click to re-centre</span>
            </div>
          </div>
        </Card>

        <Card className="fx-conn__side cn-side" padding="none" as="aside" aria-label="Provenance details">
          <div className="cn-side__tabs">
            <PillTabs aria-label="Panel" size="sm" value={tab} onChange={(v) => setTab(v as 'story' | 'node')}
              items={[{ id: 'story', label: `Story${data?.story?.length ? ` · ${data.story.length}` : ''}` }, { id: 'node', label: sel ? 'Selected' : 'Selected (none)' }]} />
          </div>
          {tab === 'story' ? (
            <div className="cn-story ui-scroll" aria-label="Provenance story">
              <p className="ui-small ui-muted cn-note">{data?.note}</p>
              {(data?.notes || []).map((n, i) => <p key={i} className="ui-small cn-warn">{n}</p>)}
              {data && data.story.length === 0 && <EmptyState size="sm" icon={<Route />} title="No story" description={identifier ? 'Identifier graphs show matching records; open a file for a provenance story.' : 'No dated or undated events refer to this item.'} />}
              <ol className="cn-steps">
                {(data?.story || []).map((s, i) => (
                  <li key={i} className={cx('cn-step', `is-${s.confidence}`, s.node === selId && 'is-selected')}>
                    <button type="button" className="cn-step__btn" onClick={() => selectNode(s.node, true)}>
                      <span className="cn-step__when ui-small">{s.ts ? fmtDate(s.ts) : 'undated'}</span>
                      <span className="cn-step__text">{s.text}</span>
                      <span className="cn-step__meta">
                        <Badge size="sm" variant="soft" tone={CONF_TONE[s.confidence]} title={ruleLabel(s.rule)}>{CONF_LABEL[s.confidence]} · {s.rule}</Badge>
                      </span>
                    </button>
                  </li>
                ))}
              </ol>
              {data?.story_text && (
                <div className="cn-story__actions">
                  <Button size="sm" variant="secondary" leadingIcon={<Copy size={14} />} onClick={() => copyText(data.story_text).then(() => toast('success', 'Story copied', 'Times in UTC; rules and confidence are part of the text.'))}>Copy story</Button>
                  {root?.kind === 'item' && <Button size="sm" variant="ghost" leadingIcon={<FileText size={14} />} title="Queue this item for the “File provenance” annex of the next report (Reports page)"
                    onClick={() => { addToReport(cid, Number(root.ref_id)); toast('success', 'Added to the report annex', `Item ${String(root.ref_id)} — see Reports › File provenance annex`); }}>Add to report</Button>}
                </div>
              )}
            </div>
          ) : sel ? (
            <div className="fx-nodecard cn-nodecard">
              <div className="fx-nodecard__head">
                <span className="fx-glyph fx-glyph--sm" aria-hidden="true">{(() => { const I = nodeIcon(sel); return <I size={15} />; })()}</span>
                <div className="fx-nodecard__txt">
                  <b className="fx-break">{sel.label}</b>
                  <span className="ui-small ui-muted">{KIND_LABEL[sel.kind]}{sel.sub ? ` · ${sel.sub}` : ''}{sel.isRoot ? ' · centre' : ''}</span>
                </div>
                <IconButton glyph="close" size="sm" label="Clear selection" onClick={() => selectNode(null)} />
              </div>
              <dl className="fx-kv">
                {sel.ts && <div className="fx-kv__row"><dt>Time</dt><dd>{fmtDate(sel.ts)}</dd></div>}
                {sel.evidence && <div className="fx-kv__row"><dt>Evidence</dt><dd>{sel.evidence}</dd></div>}
                {sel.path && <div className="fx-kv__row"><dt>Path</dt><dd className="fx-break ui-mono">{sel.path}</dd></div>}
                {sel.sha256 && <div className="fx-kv__row"><dt>SHA-256</dt><dd className="fx-break ui-mono">{sel.sha256}</dd></div>}
                {sel.deleted && <div className="fx-kv__row"><dt>State</dt><dd>Deleted (recovered from the file system)</dd></div>}
                {sel.kind === 'device' && <div className="fx-kv__row"><dt>Connected</dt><dd>first {sel.first_connected || '—'} · last {sel.last_connected || '—'}</dd></div>}
                {sel.zone && Object.entries(sel.zone).map(([k, v]) => <div key={k} className="fx-kv__row"><dt>{k}</dt><dd className="fx-break">{v}</dd></div>)}
              </dl>
              <div className="fx-nodecard__actions">
                {(sel.kind === 'item' || (sel.kind === 'artifact' && sel.item_id)) && <Button size="sm" variant="primary" leadingIcon={<ArrowUpRight size={15} />} onClick={() => openNode(sel)}>{sel.kind === 'item' ? 'Open item' : 'Open source item'}</Button>}
                {sel.kind === 'item' && <Button size="sm" variant="ghost" onClick={() => nav(analyseItemHref(cid, Number(sel.ref_id)))}>Analyse</Button>}
                {!sel.isRoot && ['item', 'artifact', 'identifier', 'entity'].includes(sel.kind) && <Button size="sm" variant="secondary" leadingIcon={<Crosshair size={15} />} onClick={() => recentre(sel)}>Re-centre</Button>}
                {sel.ts && <Button size="sm" variant="ghost" leadingIcon={<CalendarClock size={15} />} onClick={() => nav(superTimelineHref(cid, { around: sel.ts!, minutes: 10 }))}>±10 min in super timeline</Button>}
                {sel.kind === 'item' && <BookmarkButton caseId={cid} target={{ kind: 'item', item_id: Number(sel.ref_id) }} defaultTitle={sel.label} />}
              </div>
              <div className="ui-micro ui-muted fx-nodecard__sec">Links ({edgesOf(sel.id).length})</div>
              <div className="cn-links ui-scroll">
                {edgesOf(sel.id).map((e, i) => {
                  const o = e.source.id === sel.id ? e.target : e.source;
                  return (
                    <button key={i} type="button" className="cn-link" onClick={() => selectNode(o.id, true)}>
                      <span className="cn-link__top"><b>{REL_LABEL[e.kind] ?? e.kind}</b> <Badge size="sm" variant="soft" tone={CONF_TONE[e.confidence]}>{CONF_LABEL[e.confidence]}</Badge></span>
                      <span className="cn-link__name ui-ellipsis">{o.label}</span>
                      <span className="ui-small ui-muted">{ruleLabel(e.rule)}{e.detail ? ` — ${e.detail}` : ''}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          ) : (
            <div className="fx-conn__intro ui-small ui-muted">Click a node or a story step to see what matched and why.</div>
          )}
        </Card>
      </div>
    </div>
  );
}

function addToReport(cid: string, id: number) {
  const k = `ca.report.provenance.${cid}`;
  try {
    const cur = JSON.parse(localStorage.getItem(k) || '[]') as number[];
    if (!cur.includes(id)) localStorage.setItem(k, JSON.stringify([...cur, id].slice(-50)));
  } catch { /* storage unavailable */ }
}

function ProvenanceStart({ onPick }: { onPick: (p: Record<string, string>) => void }) {
  const [item, setItem] = useState('');
  const [ident, setIdent] = useState('');
  return (
    <div className="fx-page fx-conn cn-page ui-app">
      <header className="fx-head">
        <div className="fx-head__title">
          <h1 className="ui-display-l">File provenance</h1>
          <div className="ui-muted fx-head__sub">Downloads, shortcuts, jump lists, registry lists, execution traces, copies, attachments and USB devices that refer to one file — each link with its matching rule.</div>
        </div>
      </header>
      <div className="fx-start">
        <Card title="Start from a file" subtitle="Use “File provenance” on any item in Analyse, or enter an item ID.">
          <form onSubmit={(e) => { e.preventDefault(); if (Number(item)) onPick({ item: String(Number(item)) }); }} className="fx-start__form">
            <SearchField value={item} onChange={setItem} placeholder="Item ID, e.g. 1234" label="Item ID" size="lg" />
            <Button type="submit" variant="primary" disabled={!Number(item)}>Show provenance</Button>
          </form>
        </Card>
        <Card title="Start from an identifier" subtitle="A phone number or e-mail address: where else does it appear?">
          <form onSubmit={(e) => { e.preventDefault(); if (ident.trim()) onPick({ identifier: ident.trim() }); }} className="fx-start__form">
            <SearchField value={ident} onChange={setIdent} placeholder="+91… or name@…" label="Identifier" size="lg" />
            <Button type="submit" variant="primary" disabled={!ident.trim()}>Show</Button>
          </form>
        </Card>
      </div>
    </div>
  );
}
