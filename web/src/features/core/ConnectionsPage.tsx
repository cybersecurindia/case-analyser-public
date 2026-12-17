// Connections graph (route /cases/:caseId/connections?item=|entity=|identity=&depth=&limit=&node=): what an item,
// entity or person is connected to — containers, attachments, identifiers, participants, same hash, thread.
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY, type SimulationLinkDatum, type SimulationNodeDatum,
} from 'd3-force';
import { select } from 'd3-selection';
import { zoom, zoomIdentity, type ZoomBehavior } from 'd3-zoom';
import { ArrowUpRight, Crosshair, Fingerprint, Maximize2, Network, UserRound } from 'lucide-react';
import {
  Badge, Button, Card, EmptyState, IconButton, ListRow, PillSelect, PillTabs, RowList, SearchField, Skeleton, cx,
} from '../../ui';
import { useCaseId } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { analyseItemHref, coreApi, fk, type ConnEdge, type ConnNode } from './api';
import { BookmarkButton } from './BookmarkDialog';
import { SignificanceBadge, TargetGlyph, categoryVar, targetName } from './parts';
import './core.css';

type N = ConnNode & SimulationNodeDatum & { r: number; deg: number; isRoot: boolean };
type E = Omit<ConnEdge, 'source' | 'target'> & SimulationLinkDatum<N> & { source: N; target: N };

const W = 1200, H = 760;
const EDGE_LABEL: Record<string, string> = {
  contains: 'contains', attachment: 'attachment', mentions: 'mentions', sent: 'sent', received: 'received',
  same_hash: 'same SHA-256', thread: 'same thread', near_dup: 'near-duplicate',
};
const KIND_FILL: Record<string, string> = { entity: 'var(--contrast)', person: 'var(--card)' };
const fillOf = (n: ConnNode) => (n.kind === 'item' ? categoryVar(n.category) : KIND_FILL[n.kind] ?? 'var(--ink-3)');

function layout(nodes: ConnNode[], edges: ConnEdge[]) {
  const deg = new Map<string, number>();
  edges.forEach((e) => { deg.set(e.source, (deg.get(e.source) || 0) + 1); deg.set(e.target, (deg.get(e.target) || 0) + 1); });
  const maxD = Math.max(1, ...deg.values());
  const rootId = nodes[0]?.id;
  const ns: N[] = nodes.map((n) => {
    const d = deg.get(n.id) || 0;
    const isRoot = n.id === rootId;
    return { ...n, deg: d, isRoot, r: isRoot ? 20 : 7 + Math.sqrt(d / maxD) * 12, x: isRoot ? 0 : undefined, y: isRoot ? 0 : undefined, fx: isRoot ? 0 : undefined, fy: isRoot ? 0 : undefined };
  });
  const byId = new Map(ns.map((n) => [n.id, n]));
  const es = edges.filter((e) => byId.has(e.source) && byId.has(e.target)).map((e) => ({ ...e, source: byId.get(e.source)!, target: byId.get(e.target)! })) as E[];
  const sim = forceSimulation<N>(ns)
    .force('link', forceLink<N, E>(es).id((d) => d.id).distance((e) => 70 + (e.source.isRoot || e.target.isRoot ? 50 : 0)).strength(0.5))
    .force('charge', forceManyBody<N>().strength((d) => -140 - d.r * 10))
    .force('collide', forceCollide<N>().radius((d) => d.r + 8))
    .force('x', forceX(0).strength(0.035)).force('y', forceY(0).strength(0.05))
    .stop();
  for (let i = 0; i < 360; i++) sim.tick();
  return { ns, es, byId };
}

function NodeShape({ n, selected, dim }: { n: N; selected: boolean; dim: boolean }) {
  const r = n.r;
  const person = n.kind === 'person';
  const style = {
    fill: fillOf(n),
    stroke: person ? 'var(--ink)' : n.isRoot || selected ? 'var(--ink)' : 'var(--card)',
    strokeWidth: n.isRoot ? 3.5 : selected ? 3.5 : person ? 2.5 : 2,
    opacity: dim ? 0.18 : 1, transition: 'opacity .15s',
  };
  if (n.kind === 'item') return <rect x={-r} y={-r} width={2 * r} height={2 * r} rx={Math.max(3, r * 0.32)} style={style} />;
  if (n.kind === 'entity') return <rect x={-r * 0.86} y={-r * 0.86} width={r * 1.72} height={r * 1.72} rx={3} transform="rotate(45)" style={style} />;
  return <circle r={r} style={style} />;
}

export function ConnectionsPage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const itemId = Number(params.get('item')) || undefined;
  const entityId = Number(params.get('entity')) || undefined;
  const identity = params.get('identity') || undefined;
  const depth = params.get('depth') === '2' ? 2 : 1;
  const limit = [50, 150, 300, 600].includes(Number(params.get('limit'))) ? Number(params.get('limit')) : 150;
  const selId = params.get('node');
  const hasRoot = !!(itemId || entityId || identity);
  const setParam = (patch: Record<string, string | null>, replace = false) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) { if (v == null || v === '') p.delete(k); else p.set(k, v); }
    setParams(p, { replace });
  };
  const recentre = (n: ConnNode) => {
    const patch: Record<string, string | null> = { item: null, entity: null, identity: null, node: null };
    if (n.kind === 'item') patch.item = String(n.ref_id);
    else if (n.kind === 'entity') patch.entity = String(n.ref_id);
    else patch.identity = String(n.ref_id);
    setParam(patch);
  };

  const q = useQuery({
    queryKey: fk.connections(cid, { itemId, entityId, identity, depth, limit }),
    queryFn: ({ signal }) => coreApi.connections(cid, { item_id: itemId, entity_id: entityId, identity, depth, limit }, signal),
    enabled: hasRoot,
    placeholderData: (p) => p,
    meta: { silent: true },
  });
  const lay = useMemo(() => (q.data ? layout(q.data.nodes, q.data.edges) : null), [q.data]);
  const neighbours = useMemo(() => {
    const m = new Map<string, Set<string>>();
    lay?.es.forEach((e) => {
      if (!m.has(e.source.id)) m.set(e.source.id, new Set());
      if (!m.has(e.target.id)) m.set(e.target.id, new Set());
      m.get(e.source.id)!.add(e.target.id); m.get(e.target.id)!.add(e.source.id);
    });
    return m;
  }, [lay]);
  const labelled = useMemo(() => new Set((lay?.ns || []).slice().sort((a, b) => b.deg - a.deg).slice(0, 14).map((n) => n.id)), [lay]);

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
    const [x0, x1, y0, y1] = [Math.min(...xs) - 60, Math.max(...xs) + 60, Math.min(...ys) - 50, Math.max(...ys) + 50];
    const k = Math.min(W / (x1 - x0), H / (y1 - y0), 1.8);
    select(svgRef.current).call(zRef.current.transform, zoomIdentity.translate(W / 2, H / 2).scale(k).translate(-(x0 + x1) / 2, -(y0 + y1) / 2));
  };
  const focusOn = (id: string) => {
    const n = lay?.byId.get(id);
    if (!n || !svgRef.current || !zRef.current) return;
    select(svgRef.current).call(zRef.current.transform, zoomIdentity.translate(W / 2, H / 2).scale(1.6).translate(-n.x!, -n.y!));
  };
  useEffect(() => { fit(); }, [lay]); // eslint-disable-line react-hooks/exhaustive-deps

  // ------------------------------------------------ hover / tooltip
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
  const root = lay?.ns[0] ?? null;

  const selectNode = (id: string | null, pan = false) => {
    setParam({ node: id }, true);
    if (id && pan) focusOn(id);
    if (id) requestAnimationFrame(() => document.querySelector(`[data-conn-node="${CSS.escape(id)}"]`)?.scrollIntoView({ block: 'nearest' }));
  };

  // ------------------------------------------------ side list
  const groups = useMemo(() => {
    const g: Record<string, N[]> = { item: [], entity: [], person: [] };
    (lay?.ns || []).forEach((n) => { (g[n.kind] ||= []).push(n); });
    for (const k of Object.keys(g)) g[k].sort((a, b) => Number(b.isRoot) - Number(a.isRoot) || b.deg - a.deg || String(a.label).localeCompare(String(b.label)));
    return g;
  }, [lay]);

  if (!hasRoot) return <ConnectionsStart cid={cid} onPick={(p) => setParam(p)} />;

  const edgesOf = (id: string) => (lay?.es || []).filter((e) => e.source.id === id || e.target.id === id);

  return (
    <div className="fx-page fx-conn ui-app">
      <header className="fx-head">
        <div className="fx-head__title">
          <h1 className="ui-display-l">Connections</h1>
          <div className="ui-muted fx-head__sub">
            {root ? <>Around <b className="fx-ink">{root.label}</b> · {fmtNum(lay?.ns.length ?? 0)} nodes · {fmtNum(lay?.es.length ?? 0)} links</> : 'Loading…'}
          </div>
        </div>
        <div className="fx-head__actions">
          {q.data?.truncated && <Badge tone="warn" variant="soft" dot>Truncated — not every link is shown</Badge>}
          <PillTabs aria-label="Depth" size="sm" value={String(depth)} onChange={(v) => setParam({ depth: v === '2' ? '2' : null, node: null })}
            items={[{ id: '1', label: '1 hop' }, { id: '2', label: '2 hops' }]} />
          <PillSelect label="Node limit" size="sm" value={String(limit)} onChange={(v) => setParam({ limit: v === '150' ? null : v })}
            options={[50, 150, 300, 600].map((n) => ({ value: String(n), label: `${n} nodes` }))} />
          <IconButton label="Fit to screen" icon={<Maximize2 size={16} />} onClick={fit} />
        </div>
      </header>

      <div className="fx-conn__cols">
        <Card className="fx-canvas" padding="none" aria-label="Connections graph">
          <div ref={wrapRef} className="fx-canvas__wrap ui-dots">
            {q.isLoading && !lay ? <div className="fx-canvas__load"><Skeleton variant="rect" height={420} /></div>
              : q.error ? <EmptyState icon={<Network />} title="Connections unavailable" description={(q.error as Error).message} />
              : !lay?.ns.length ? <EmptyState icon={<Network />} title="Nothing connected" description="No containers, identifiers, participants or duplicates were found." />
              : (
                <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMid meet" className="fx-canvas__svg"
                  onClick={(e) => { if (e.target === svgRef.current) selectNode(null); }} role="img" aria-label={`Graph of ${lay.ns.length} connected nodes`}>
                  <defs>
                    <marker id="fx-arrow" viewBox="0 0 10 10" refX="10" refY="5" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="9" orient="auto-start-reverse">
                      <path d="M0,0 L10,5 L0,10 z" style={{ fill: 'var(--ink-3)' }} />
                    </marker>
                  </defs>
                  <g ref={gRef}>
                    {lay.es.map((e, i) => {
                      const on = !active || e.source.id === active || e.target.id === active;
                      const undirected = e.kind === 'same_hash' || e.kind === 'thread' || e.kind === 'near_dup';
                      // stop the line at the target's edge so the arrow head is visible
                      const dx = e.target.x! - e.source.x!, dy = e.target.y! - e.source.y!;
                      const len = Math.hypot(dx, dy) || 1;
                      const tx = e.target.x! - (dx / len) * (e.target.r + 3), ty = e.target.y! - (dy / len) * (e.target.r + 3);
                      return (
                        <g key={i} onMouseMove={(ev) => showTip(ev, <><b>{EDGE_LABEL[e.kind] ?? e.kind}</b>{e.weight > 1 ? ` ×${fmtNum(e.weight)}` : ''}<div className="ui-small ui-muted">{e.source.label} → {e.target.label}</div></>)} onMouseLeave={() => setTip(null)}>
                          <line x1={e.source.x} y1={e.source.y} x2={tx} y2={ty} stroke="transparent" strokeWidth={10} />
                          <line x1={e.source.x} y1={e.source.y} x2={tx} y2={ty}
                            style={{ stroke: on && active ? 'var(--ink-2)' : 'var(--ink-3)', strokeOpacity: on ? (active ? 0.9 : 0.5) : 0.07, strokeWidth: 1.2 + Math.min(3, Math.log2(e.weight + 1) * 0.6), strokeDasharray: undirected ? '5 4' : undefined }}
                            markerEnd={undirected ? undefined : 'url(#fx-arrow)'} />
                        </g>
                      );
                    })}
                    {lay.ns.map((n) => {
                      const isLit = lit(n.id);
                      const showLabel = n.isRoot || n.id === selId || n.id === hover || (active ? isLit && neighbours.get(active)?.has(n.id) : labelled.has(n.id));
                      return (
                        <g key={n.id} transform={`translate(${n.x},${n.y})`} className="fx-node" tabIndex={-1}
                          onMouseEnter={() => setHover(n.id)}
                          onMouseLeave={() => { setHover(null); setTip(null); }}
                          onMouseMove={(ev) => showTip(ev, <><b>{n.label}</b><div className="ui-small ui-muted">{n.kind === 'item' ? n.category : (n.type || n.kind).toString().toUpperCase()}{n.count != null ? ` · ${fmtNum(Number(n.count))} ${n.kind === 'person' ? 'records' : 'items'}` : ''} · {neighbours.get(n.id)?.size ?? 0} links</div></>)}
                          onClick={(ev) => { ev.stopPropagation(); selectNode(n.id); }}
                          onDoubleClick={(ev) => { ev.stopPropagation(); if (!n.isRoot) recentre(n); }}>
                          <NodeShape n={n} selected={n.id === selId} dim={!isLit} />
                          {showLabel && (
                            <text y={n.r + 15} textAnchor="middle" className={cx('fx-node__label', n.isRoot && 'is-root')} style={{ opacity: isLit ? 1 : 0.2 }}>
                              {n.label.length > 30 ? `${n.label.slice(0, 29)}…` : n.label}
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
              <span className="fx-legend__items" aria-hidden="true">{['Email', 'Word Processing', 'Picture', 'Database'].map((c) => <svg key={c} width="12" height="12"><rect x="1" y="1" width="10" height="10" rx="3" style={{ fill: categoryVar(c) }} /></svg>)}</span><span>Item (colour = category group)</span>
              <span><svg width="14" height="14" aria-hidden="true"><rect x="3" y="3" width="8" height="8" rx="1.5" transform="rotate(45 7 7)" style={{ fill: 'var(--contrast)' }} /></svg>Identifier / entity</span>
              <span><svg width="14" height="14" aria-hidden="true"><circle cx="7" cy="7" r="5.5" style={{ fill: 'var(--card)', stroke: 'var(--ink)', strokeWidth: 2 }} /></svg>Person</span>
              <span className="ui-muted">Double-click to re-centre · dashed = same hash / thread / near-dup</span>
            </div>
          </div>
        </Card>

        <Card className="fx-conn__side" padding="none" as="aside" aria-label="Nodes">
          {sel ? (
            <div className="fx-nodecard">
              <div className="fx-nodecard__head">
                {sel.kind === 'item' ? <TargetGlyph category={sel.category} size={40} /> : <TargetGlyph kind={sel.kind === 'entity' ? 'entity' : 'person'} size={40} />}
                <div className="fx-nodecard__txt">
                  <b className="fx-break">{sel.label}</b>
                  <span className="ui-small ui-muted">
                    {sel.kind === 'item' ? sel.category : `${(sel.type || sel.kind).toString().toUpperCase()}`}
                    {sel.count != null ? ` · ${fmtNum(Number(sel.count))} ${sel.kind === 'person' ? 'records' : 'items'}` : ''}
                    {sel.isRoot ? ' · centre' : ''}
                  </span>
                </div>
                <IconButton glyph="close" size="sm" label="Clear selection" onClick={() => selectNode(null)} />
              </div>
              <div className="fx-nodecard__actions">
                {sel.kind === 'item' && <Button size="sm" variant="primary" leadingIcon={<ArrowUpRight size={15} />} onClick={() => nav(analyseItemHref(cid, Number(sel.ref_id)))}>Open in Analyse</Button>}
                {!sel.isRoot && <Button size="sm" variant="secondary" leadingIcon={<Crosshair size={15} />} onClick={() => recentre(sel)}>Re-centre here</Button>}
                {sel.kind === 'item' && <BookmarkButton caseId={cid} target={{ kind: 'item', item_id: Number(sel.ref_id) }} defaultTitle={sel.label} />}
                {sel.kind === 'entity' && <BookmarkButton caseId={cid} target={{ kind: 'entity', entity_id: Number(sel.ref_id) }} defaultTitle={sel.label} />}
              </div>
              <div className="ui-micro ui-muted fx-nodecard__sec">Links ({edgesOf(sel.id).length})</div>
              <div className="fx-nodecard__links ui-scroll">
                {edgesOf(sel.id).map((e, i) => {
                  const o = e.source.id === sel.id ? e.target : e.source;
                  const dir = e.source.id === sel.id ? '→' : '←';
                  return (
                    <button key={i} type="button" className="fx-nlink" onClick={() => selectNode(o.id, true)}>
                      <span className="fx-nlink__kind ui-small">{dir} {EDGE_LABEL[e.kind] ?? e.kind}{e.weight > 1 ? ` ×${e.weight}` : ''}</span>
                      <span className="fx-nlink__name ui-ellipsis">{o.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          ) : (
            <div className="fx-conn__intro ui-small ui-muted">
              Click a node to see its links. Hover a line to read the relationship. Every item traces back to its path and hash in Analyse.
            </div>
          )}
          <div className="fx-conn__list ui-scroll">
            {(['item', 'entity', 'person'] as const).map((k) => groups[k]?.length ? (
              <div key={k} className="fx-conn__group">
                <div className="ui-micro ui-muted fx-conn__glabel">{k === 'item' ? 'Items' : k === 'entity' ? 'Entities' : 'People'} · {groups[k].length}</div>
                <RowList aria-label={k === 'item' ? 'Items' : k === 'entity' ? 'Entities' : 'People'}>
                  {groups[k].map((n) => (
                    <ListRow
                      key={n.id}
                      dense
                      data-conn-node={n.id}
                      selected={n.id === selId}
                      leading={n.kind === 'item' ? <TargetGlyph category={n.category} size={26} />
                        : <span className="fx-glyph fx-glyph--sm" style={{ ['--_c' as string]: n.kind === 'entity' ? 'var(--ink)' : 'var(--ink-2)' }} aria-hidden="true">{n.kind === 'entity' ? <Fingerprint size={14} /> : <UserRound size={14} />}</span>}
                      title={<span className="ui-ellipsis">{n.label}</span>}
                      badge={n.isRoot ? <Badge tone="dark" size="sm">Centre</Badge> : undefined}
                      metrics={[`${neighbours.get(n.id)?.size ?? 0} links`]}
                      secondary={n.kind === 'item' ? n.category : (n.type || '').toString().toUpperCase()}
                      onClick={() => selectNode(n.id, true)}
                      onDoubleClick={() => { if (n.kind === 'item') nav(analyseItemHref(cid, Number(n.ref_id))); }}
                    />
                  ))}
                </RowList>
              </div>
            ) : null)}
          </div>
        </Card>
      </div>
    </div>
  );
}

// ======================================================================== no root: pick a starting point

function ConnectionsStart({ cid, onPick }: { cid: string; onPick: (p: Record<string, string>) => void }) {
  const findings = useQuery({ queryKey: fk.list(cid, 'all'), queryFn: () => coreApi.findings(cid, {}), meta: { silent: true } });
  const [ident, setIdent] = useState('');
  const items = (findings.data?.items || []).slice(0, 12);
  return (
    <div className="fx-page fx-conn ui-app">
      <header className="fx-head">
        <div className="fx-head__title">
          <h1 className="ui-display-l">Connections</h1>
          <div className="ui-muted fx-head__sub">Start from a finding, an item, an entity (IBAN, wallet, phone…) or a person.</div>
        </div>
      </header>
      <div className="fx-start">
        <Card title="Start from a finding" subtitle="Your bookmarks are the best entry points.">
          {findings.isLoading ? <Skeleton lines={5} /> : items.length === 0 ? (
            <EmptyState size="sm" icon={<Network />} title="No findings yet" description="Use “Show connections” on any item in Analyse, or bookmark items first." />
          ) : (
            <RowList aria-label="Findings">
              {items.map((f) => (
                <ListRow key={f.id} dense leading={<TargetGlyph finding={f} size={30} />} title={f.title} badge={<SignificanceBadge value={f.significance} />}
                  secondary={targetName(f)}
                  onClick={() => onPick(f.entity_id ? { entity: String(f.entity_id) } : { item: String(f.item_id) })} />
              ))}
            </RowList>
          )}
        </Card>
        <Card title="Start from a person" subtitle="An e-mail address, phone number or chat name.">
          <form onSubmit={(e) => { e.preventDefault(); if (ident.trim()) onPick({ identity: ident.trim() }); }} className="fx-start__form">
            <SearchField value={ident} onChange={setIdent} placeholder="e.g. laura.finch@… or +44…" label="Identity" size="lg" />
            <Button type="submit" variant="primary" disabled={!ident.trim()}>Show connections</Button>
          </form>
          <div className="ui-small ui-muted">Identity resolution merges the addresses and numbers of the same person (as in Communications).</div>
        </Card>
      </div>
    </div>
  );
}
