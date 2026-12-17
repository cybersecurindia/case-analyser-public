import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { forceCenter, forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY, type SimulationLinkDatum, type SimulationNodeDatum } from 'd3-force';
import { select } from 'd3-selection';
import { zoom, zoomIdentity, type ZoomBehavior } from 'd3-zoom';
import { Crosshair, Maximize2, Network, X, Mail, MessageSquare } from 'lucide-react';
import { api } from '../api/client';
import type { GraphEdge, GraphNode } from '../api/types';
import { fmtDate, fmtNum } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { Empty, Pager, SkeletonRows } from '../components/ui';
import { SEP, useContextMenu } from '../components/Menu';
import { copyItem, useItemMenu } from '../examine/itemMenu';
import { useTip } from '../components/charts';

type N = GraphNode & SimulationNodeDatum & { r: number };
type E = Omit<GraphEdge, 'source' | 'target'> & SimulationLinkDatum<N> & { source: N; target: N };

const TYPE_COLOR: Record<string, string> = { email: 'var(--s1)', phone: 'var(--s3)', name: 'var(--s7)' };
const W = 1200, H = 800;

function layout(nodes: GraphNode[], edges: GraphEdge[]) {
  const maxC = Math.max(1, ...nodes.map((n) => n.count));
  const ns: N[] = nodes.map((n) => ({ ...n, r: 5 + Math.sqrt(n.count / maxC) * 22 }));
  const byId = new Map(ns.map((n) => [n.id, n]));
  const es = edges.filter((e) => byId.has(e.source) && byId.has(e.target)).map((e) => ({ ...e, source: byId.get(e.source)!, target: byId.get(e.target)! })) as E[];
  const maxW = Math.max(1, ...es.map((e) => e.weight));
  const sim = forceSimulation<N>(ns)
    .force('link', forceLink<N, E>(es).id((d) => d.id).distance((e) => 90 + 120 * (1 - e.weight / maxW)).strength(0.6))
    .force('charge', forceManyBody<N>().strength((d) => -180 - d.r * 14))
    .force('collide', forceCollide<N>().radius((d) => d.r + 6))
    .force('center', forceCenter(W / 2, H / 2))
    .force('x', forceX(W / 2).strength(0.04)).force('y', forceY(H / 2).strength(0.06))
    .stop();
  for (let i = 0; i < 320; i++) sim.tick();
  return { ns, es, maxW };
}

function MessagesPanel({ a, b, onClose }: { a: GraphNode; b: GraphNode; onClose: () => void }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const [page, setPage] = useState(1);
  useEffect(() => setPage(1), [a.id, b.id]);
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'graph-msgs', a.id, b.id, page), queryFn: () => api.graphMessages(cid, a.id, b.id, page) });
  const itemMenu = useItemMenu();
  return (
    <div>
      <div className="dp-h" style={{ paddingBottom: 12 }}>
        <div className="row"><b className="grow">Messages between</b><button className="btn ghost sm icon" onClick={onClose} aria-label="Close"><X size={14} /></button></div>
        <div className="small" style={{ marginTop: 6 }}><b>{a.label}</b> <span className="faint mono">{a.id !== a.label ? a.id : ''}</span></div>
        <div className="faint small">⇄</div>
        <div className="small"><b>{b.label}</b> <span className="faint mono">{b.id !== b.label ? b.id : ''}</span></div>
        <div className="faint small" style={{ marginTop: 6 }}>{fmtNum(data?.total ?? 0)} messages</div>
      </div>
      {isLoading ? <SkeletonRows /> : (
        <div className="mini-list">
          {(data?.items || []).map((m, i) => (
            <div key={i} className="mini-item" style={{ alignItems: 'flex-start' }} onClick={() => m.item_id && nav(analyseHref(cid, { filters: { ids: [m.item_id] }, item: m.item_id }))}
              onContextMenu={(e) => { if (m.item_id) itemMenu(e, { id: m.item_id, name: m.title || `Item ${m.item_id}` }); }}
              title={m.item_id ? 'Open source item in Analyse' : undefined}>
              {m.channel === 'email' ? <Mail size={13} color="var(--s1)" style={{ marginTop: 2 }} /> : <MessageSquare size={13} color="var(--s3)" style={{ marginTop: 2 }} />}
              <div className="grow">
                <div className="row small"><b className="ellipsis">{m.sender === a.id ? a.label : m.sender === b.id ? b.label : m.sender}</b><span className="faint">→</span><span className="ellipsis muted">{m.recipient === a.id ? a.label : m.recipient === b.id ? b.label : m.recipient}</span></div>
                <div className="ellipsis">{m.title || <span className="faint">(no text)</span>}</div>
                <div className="faint tiny">{fmtDate(m.ts)} · {m.channel}</div>
              </div>
            </div>
          ))}
        </div>
      )}
      {data && data.total > 100 && <div style={{ padding: '0 12px' }}><Pager page={page} pageSize={100} total={data.total} onPage={setPage} /></div>}
    </div>
  );
}

export default function Communications() {
  const cid = useCaseId();
  const [params, setParams] = useSearchParams();
  const focus = params.get('focus') || '';
  const channel = params.get('channel') || '';
  const [minW, setMinW] = useState(Number(params.get('min_weight') || 1));
  const [hover, setHover] = useState<string | null>(null);
  const [edgeSel, setEdgeSel] = useState<[string, string] | null>(null);
  const [nodeSel, setNodeSel] = useState<string | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const gRef = useRef<SVGGElement>(null);
  const zoomRef = useRef<ZoomBehavior<SVGSVGElement, unknown> | null>(null);
  const { node: tipNode, show, hide } = useTip();
  const ctx = useContextMenu();
  const nav = useNavigate();

  const { data, isLoading } = useQuery({
    queryKey: qk.sub(cid, 'graph', channel, minW, focus),
    queryFn: () => api.graph(cid, { channel: channel || undefined, min_weight: minW, limit: 150, focus: focus || undefined }),
    placeholderData: (p) => p,
  });
  const lay = useMemo(() => (data ? layout(data.nodes, data.edges) : null), [data]);
  const channels = useMemo(() => [...new Set((data?.edges || []).flatMap((e) => e.channels))].sort(), [data]);
  const neighbours = useMemo(() => {
    const m = new Map<string, Set<string>>();
    lay?.es.forEach((e) => {
      if (!m.has(e.source.id)) m.set(e.source.id, new Set());
      if (!m.has(e.target.id)) m.set(e.target.id, new Set());
      m.get(e.source.id)!.add(e.target.id); m.get(e.target.id)!.add(e.source.id);
    });
    return m;
  }, [lay]);

  useEffect(() => {
    if (!svgRef.current || !gRef.current) return;
    const z = zoom<SVGSVGElement, unknown>().scaleExtent([0.2, 6]).on('zoom', (ev) => gRef.current?.setAttribute('transform', ev.transform.toString()));
    zoomRef.current = z;
    select(svgRef.current).call(z).on('dblclick.zoom', null);
  }, [lay]);
  const fit = () => {
    if (!lay || !svgRef.current || !zoomRef.current || !lay.ns.length) return;
    const xs = lay.ns.map((n) => n.x!), ys = lay.ns.map((n) => n.y!);
    const [x0, x1, y0, y1] = [Math.min(...xs) - 60, Math.max(...xs) + 60, Math.min(...ys) - 60, Math.max(...ys) + 60];
    const k = Math.min(W / (x1 - x0), H / (y1 - y0), 2);
    select(svgRef.current).call(zoomRef.current.transform, zoomIdentity.translate(W / 2, H / 2).scale(k).translate(-(x0 + x1) / 2, -(y0 + y1) / 2));
  };
  useEffect(() => { fit(); }, [lay]); // eslint-disable-line react-hooks/exhaustive-deps

  const setParam = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); setParams(p); };
  const active = hover || nodeSel;
  const isLit = (id: string) => !active || id === active || neighbours.get(active)?.has(id);
  const nodeById = (id: string) => lay?.ns.find((n) => n.id === id);
  const selNode = nodeSel ? nodeById(nodeSel) : null;
  const partyQuery = (n: GraphNode) => (n.type === 'email' ? `from:${n.id} OR to:${n.id}` : `"${n.id.replace(/"/g, '')}"`);
  const nodeMenu = (e: React.MouseEvent, n: GraphNode) => {
    setNodeSel(n.id); setEdgeSel(null);
    ctx(e, [
      { label: 'Focus ego network', onClick: () => setParam('focus', n.id) },
      ...(focus ? [{ label: 'Clear focus', onClick: () => setParam('focus', '') }] : []),
      { label: n.type === 'email' ? 'Show messages from / to this address' : 'Search items for this party', onClick: () => nav(analyseHref(cid, { q: partyQuery(n) })) },
      SEP,
      { label: 'Copy', submenu: [copyItem('Identifier', () => n.id), copyItem('Label', () => n.label)] },
    ]);
  };
  const edgeMenu = (e: React.MouseEvent, ed: { source: GraphNode; target: GraphNode }) => {
    setEdgeSel([ed.source.id, ed.target.id]);
    ctx(e, [
      { label: 'Show messages between these parties', onClick: () => setEdgeSel([ed.source.id, ed.target.id]) },
      { label: `Focus ${ed.source.label}`, onClick: () => setParam('focus', ed.source.id) },
      { label: `Focus ${ed.target.label}`, onClick: () => setParam('focus', ed.target.id) },
      SEP,
      { label: 'Copy', submenu: [copyItem('Parties', () => `${ed.source.id} <-> ${ed.target.id}`)] },
    ]);
  };

  return (
    <div className="graph-wrap">
      <div className="graph-canvas">
        <div className="graph-toolbar">
          <Network size={14} color="var(--accent)" />
          <select className="select" style={{ height: 26 }} value={channel} onChange={(e) => setParam('channel', e.target.value)} aria-label="Channel">
            <option value="">All channels</option>
            {[...new Set(['email', 'chat', 'call', 'sms', ...channels])].map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
          <label className="row small muted" style={{ gap: 6 }}>Min messages
            <input type="range" min={1} max={Math.max(10, lay?.maxW ?? 10)} value={minW} onChange={(e) => setMinW(Number(e.target.value))} />
            <b style={{ color: 'var(--text)', width: 22 }}>{minW}</b>
          </label>
          {focus && <span className="chip"><span className="k">Focus</span>{nodeById(focus)?.label ?? focus}<button onClick={() => setParam('focus', '')} aria-label="Clear focus"><X size={12} /></button></span>}
          <button className="btn sm icon" title="Fit to screen" onClick={fit}><Maximize2 size={13} /></button>
        </div>
        <div className="legend" style={{ position: 'absolute', bottom: 12, left: 12, background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 8, padding: '6px 10px', zIndex: 2 }}>
          <span className="li"><span className="sw" style={{ background: TYPE_COLOR.email, borderRadius: 5 }} />Email address</span>
          <span className="li"><span className="sw" style={{ background: TYPE_COLOR.phone, borderRadius: 5 }} />Phone</span>
          <span className="li"><span className="sw" style={{ background: TYPE_COLOR.name, borderRadius: 5 }} />Name</span>
          <span className="li"><span className="sw" style={{ border: '2px solid var(--text)', background: 'transparent', borderRadius: 5 }} />Custodian</span>
          <span className="faint">· size = messages · click edge for messages</span>
        </div>
        {isLoading && !lay ? <div style={{ padding: 80 }}><SkeletonRows /></div> : !lay?.ns.length ? (
          <Empty icon={<Network size={22} />} title="No communications">No email or chat traffic matches these filters. Lower the minimum message count or clear the focus.</Empty>
        ) : (
          <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMid meet" onClick={(e) => { if (e.target === svgRef.current) { setNodeSel(null); setEdgeSel(null); } }}>
            <g ref={gRef}>
              {lay.es.map((e) => {
                const lit = !active || e.source.id === active || e.target.id === active;
                const sel = edgeSel && ((edgeSel[0] === e.source.id && edgeSel[1] === e.target.id) || (edgeSel[1] === e.source.id && edgeSel[0] === e.target.id));
                return (
                  <g key={`${e.source.id}|${e.target.id}`} style={{ cursor: 'pointer' }}
                    onClick={(ev) => { ev.stopPropagation(); setEdgeSel([e.source.id, e.target.id]); }}
                    onContextMenu={(ev) => { hide(); edgeMenu(ev, e); }}
                    onMouseMove={(ev) => show(ev, <><b>{e.source.label}</b> ⇄ <b>{e.target.label}</b><div className="muted">{fmtNum(e.weight)} messages · {e.channels.join(', ')}</div><div className="faint">{fmtDate(e.first, { seconds: false })} → {fmtDate(e.last, { seconds: false })}</div></>)}
                    onMouseLeave={hide}>
                    <line x1={e.source.x} y1={e.source.y} x2={e.target.x} y2={e.target.y} stroke="transparent" strokeWidth={12} />
                    <line x1={e.source.x} y1={e.source.y} x2={e.target.x} y2={e.target.y}
                      stroke={sel ? 'var(--accent)' : 'var(--text-3)'} strokeOpacity={sel ? 1 : lit ? 0.55 : 0.08}
                      strokeWidth={1 + (e.weight / lay.maxW) * 9} strokeLinecap="round" />
                  </g>
                );
              })}
              {lay.ns.map((n) => {
                const lit = isLit(n.id);
                return (
                  <g key={n.id} transform={`translate(${n.x},${n.y})`} style={{ cursor: 'pointer', opacity: lit ? 1 : 0.15, transition: 'opacity .15s' }}
                    onMouseEnter={() => setHover(n.id)} onMouseLeave={() => { setHover(null); hide(); }}
                    onMouseMove={(ev) => show(ev, <><b>{n.label}</b>{n.label !== n.id && <div className="mono faint">{n.id}</div>}<div className="muted">{fmtNum(n.count)} messages · {neighbours.get(n.id)?.size ?? 0} contacts</div></>)}
                    onClick={(ev) => { ev.stopPropagation(); setNodeSel(n.id); setEdgeSel(null); }}
                    onContextMenu={(ev) => { hide(); nodeMenu(ev, n); }}
                    onDoubleClick={(ev) => { ev.stopPropagation(); setParam('focus', n.id); }}>
                    <circle r={n.r + 2} fill="var(--bg)" />
                    <circle r={n.r} fill={TYPE_COLOR[n.type] ?? 'var(--s8)'} fillOpacity={0.9}
                      stroke={n.custodian_owner ? 'var(--text)' : nodeSel === n.id ? 'var(--accent)' : 'none'} strokeWidth={n.custodian_owner || nodeSel === n.id ? 3 : 0} />
                    {(n.r > 11 || lit && active) && <text y={n.r + 14} textAnchor="middle" fontSize={12} fill="var(--text)" style={{ paintOrder: 'stroke', stroke: 'var(--bg)', strokeWidth: 3, pointerEvents: 'none' }}>{n.label.length > 26 ? n.label.slice(0, 25) + '…' : n.label}</text>}
                  </g>
                );
              })}
            </g>
          </svg>
        )}
        {tipNode}
      </div>
      <aside className="graph-side">
        {edgeSel && nodeById(edgeSel[0]) && nodeById(edgeSel[1]) ? (
          <MessagesPanel a={nodeById(edgeSel[0])!} b={nodeById(edgeSel[1])!} onClose={() => setEdgeSel(null)} />
        ) : selNode ? (
          <div>
            <div className="dp-h" style={{ paddingBottom: 12 }}>
              <div className="row"><span className="dot" style={{ background: TYPE_COLOR[selNode.type], width: 10, height: 10 }} /><b className="grow">{selNode.label}</b><button className="btn ghost sm icon" onClick={() => setNodeSel(null)} aria-label="Close"><X size={14} /></button></div>
              <div className="mono faint small" style={{ marginTop: 4 }}>{selNode.id}</div>
              <div className="row" style={{ marginTop: 10, gap: 6 }}>
                <button className="btn sm primary" onClick={() => setParam('focus', selNode.id)}><Crosshair size={13} /> Focus ego network</button>
                {selNode.type === 'email' && <button className="btn sm" onClick={() => nav(analyseHref(cid, { q: `from:${selNode.id} OR to:${selNode.id}` }))}>Items</button>}
              </div>
            </div>
            <div className="kv-sec section-title">Contacts ({neighbours.get(selNode.id)?.size ?? 0})</div>
            <div className="mini-list">
              {lay!.es.filter((e) => e.source.id === selNode.id || e.target.id === selNode.id).sort((a, b) => b.weight - a.weight).map((e) => {
                const o = e.source.id === selNode.id ? e.target : e.source;
                return (
                  <div key={o.id} className="mini-item" onClick={() => setEdgeSel([selNode.id, o.id])} onContextMenu={(ev) => nodeMenu(ev, o)}>
                    <span className="dot" style={{ background: TYPE_COLOR[o.type] }} />
                    <span className="grow ellipsis">{o.label}</span>
                    <span className="badge">{fmtNum(e.weight)}</span>
                  </div>
                );
              })}
            </div>
          </div>
        ) : (
          <div style={{ padding: 16 }}>
            <div className="section-title" style={{ marginBottom: 8 }}>Communication network</div>
            <div className="muted small" style={{ marginBottom: 12 }}>Parties from email headers and chat messages. Hover to highlight a party's contacts, click a party for details, double-click to focus its ego network, click a line to read the messages.</div>
            <div className="kv" style={{ border: '1px solid var(--border)', borderRadius: 8 }}>
              <div>Parties</div><div>{fmtNum(lay?.ns.length ?? 0)}</div>
              <div>Links</div><div>{fmtNum(lay?.es.length ?? 0)}</div>
              <div>Messages</div><div>{fmtNum((lay?.es || []).reduce((s, e) => s + e.weight, 0))}</div>
            </div>
            <div className="section-title" style={{ margin: '16px 0 6px' }}>Strongest links</div>
            <div className="mini-list" style={{ margin: '0 -16px' }}>
              {(lay?.es || []).slice().sort((a, b) => b.weight - a.weight).slice(0, 10).map((e) => (
                <div key={`${e.source.id}|${e.target.id}`} className="mini-item" onClick={() => setEdgeSel([e.source.id, e.target.id])}>
                  <span className="grow ellipsis small">{e.source.label} ⇄ {e.target.label}</span><span className="badge">{fmtNum(e.weight)}</span>
                </div>
              ))}
            </div>
          </div>
        )}
      </aside>
    </div>
  );
}
