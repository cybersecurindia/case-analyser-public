import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { forceCenter, forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY, type SimulationLinkDatum, type SimulationNodeDatum } from 'd3-force';
import { select } from 'd3-selection';
import { zoom, zoomIdentity, type ZoomBehavior } from 'd3-zoom';
import { Crosshair, Mail, Maximize2, MessageSquare, Network, Search, Share2 } from 'lucide-react';
import { api } from '../api/client';
import type { GraphEdge, GraphNode } from '../api/types';
import { fmtDate, fmtNum } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { SEP, useContextMenu } from '../components/Menu';
import { copyItem, useItemMenu } from '../examine/itemMenu';
import { useTip } from '../components/charts';
import {
  Avatar, AvatarStack, Badge, Button, Card, Chip, EmptyState, IconButton, ListRow, PillTabs, RowList, Skeleton, SkeletonGroup,
  StatNumber, avatarSlot, initials,
} from '../ui';
import { Page, PageHead, Pager, SectionLabel } from './screenKit';
import './Communications.css';

/** Graph node as returned by /graph (identity-resolved; `aliases` = the person's other identifiers). */
type GNode = GraphNode & { aliases?: string[] };
type N = GNode & SimulationNodeDatum & { r: number };
type E = Omit<GraphEdge, 'source' | 'target'> & SimulationLinkDatum<N> & { source: N; target: N };

const W = 1200, H = 800;
const TYPE_LABEL: Record<string, string> = { email: 'E-mail address', phone: 'Phone number', name: 'Name / handle' };
const CHANNEL_LABEL: Record<string, string> = { email: 'E-mail', chat: 'Chat', call: 'Calls', sms: 'SMS' };

function layout(nodes: GNode[], edges: GraphEdge[]) {
  const maxC = Math.max(1, ...nodes.map((n) => n.count));
  const ns: N[] = nodes.map((n) => ({ ...n, r: 11 + Math.sqrt(n.count / maxC) * 30 }));
  const byId = new Map(ns.map((n) => [n.id, n]));
  const es = edges.filter((e) => byId.has(e.source) && byId.has(e.target)).map((e) => ({ ...e, source: byId.get(e.source)!, target: byId.get(e.target)! })) as E[];
  const maxW = Math.max(1, ...es.map((e) => e.weight));
  const sim = forceSimulation<N>(ns)
    .force('link', forceLink<N, E>(es).id((d) => d.id).distance((e) => 100 + 120 * (1 - e.weight / maxW)).strength(0.6))
    .force('charge', forceManyBody<N>().strength((d) => -200 - d.r * 14))
    .force('collide', forceCollide<N>().radius((d) => d.r + 10))
    .force('center', forceCenter(W / 2, H / 2))
    .force('x', forceX(W / 2).strength(0.04)).force('y', forceY(H / 2).strength(0.06))
    .stop();
  for (let i = 0; i < 320; i++) sim.tick();
  return { ns, es, maxW };
}

const people = (...ns: GraphNode[]) => ns.map((n) => ({ name: n.label, seed: n.id }));

function MessagesPanel({ a, b, onClose }: { a: GraphNode; b: GraphNode; onClose: () => void }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const [page, setPage] = useState(1);
  useEffect(() => setPage(1), [a.id, b.id]);
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'graph-msgs', a.id, b.id, page), queryFn: () => api.graphMessages(cid, a.id, b.id, page) });
  const itemMenu = useItemMenu();
  const who = (id: string) => (id === a.id ? a.label : id === b.id ? b.label : id);
  return (
    <Card className="comms-panel" eyebrow="Messages between" title={<span className="comms-pair"><AvatarStack size="sm" people={people(a, b)} label="Parties" />{a.label} ⇄ {b.label}</span>}
      subtitle={<span className="ui-tnum">{isLoading ? '…' : `${fmtNum(data?.total ?? 0)} message${data?.total === 1 ? '' : 's'}`}</span>}
      action={<IconButton glyph="close" label="Close messages" size="sm" onClick={onClose} />}>
      <div className="comms-ids">
        <span className="ui-mono" title={a.id}>{a.id}</span>
        <span className="ui-mono" title={b.id}>{b.id}</span>
      </div>
      {isLoading ? <SkeletonGroup><Skeleton lines={6} /></SkeletonGroup> : !data?.items.length ? <EmptyState size="sm" title="No messages" /> : (
        <RowList aria-label="Messages" className="comms-msgs">
          {data.items.map((m, i) => (
            <ListRow key={i} dense className="comms-msg"
              leading={<span className={`comms-chan comms-chan--${m.channel === 'email' ? 'email' : 'chat'}`} aria-hidden="true">{m.channel === 'email' ? <Mail size={14} /> : <MessageSquare size={14} />}</span>}
              title={m.title || <span className="xs-muted">(no text)</span>}
              secondary={<>{who(m.sender)} <span aria-label="to">→</span> {who(m.recipient)}</>}
              tertiary={<span className="ui-tnum">{fmtDate(m.ts)} · {m.channel}</span>}
              onClick={() => { if (m.item_id) nav(analyseHref(cid, { filters: { ids: [m.item_id] }, item: m.item_id })); }}
              onContextMenu={(e) => { if (m.item_id) itemMenu(e, { id: m.item_id, name: m.title || `Item ${m.item_id}` }); }} />
          ))}
        </RowList>
      )}
      {data && data.total > 100 && <Pager page={page} pageSize={100} total={data.total} onPage={setPage} />}
    </Card>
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
  const lay = useMemo(() => (data ? layout(data.nodes as GNode[], data.edges) : null), [data]);
  const channels = useMemo(() => [...new Set(['email', 'chat', 'call', 'sms', ...(data?.edges || []).flatMap((e) => e.channels)])].sort(), [data]);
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
    const [x0, x1, y0, y1] = [Math.min(...xs) - 70, Math.max(...xs) + 70, Math.min(...ys) - 70, Math.max(...ys) + 70];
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
  /** The person's e-mail addresses (node id + aliases) as an Analyse participant filter (same person's addresses on). */
  const emailAddrs = (n: GNode) => [...new Set([n.id, ...(n.aliases || [])].filter((a) => a.includes('@')).map((a) => a.toLowerCase().replace(/^<|>$/g, '')))];
  const emailsHref = (n: GNode) => analyseHref(cid, { filters: { category: ['Email'], addr_mode: 'participant', participant: emailAddrs(n), merge_identities: true }, sort: { field: 'doc_time', dir: 'desc' } });
  const connectionsHref = (n: GraphNode) => `/cases/${encodeURIComponent(cid)}/connections?identity=${encodeURIComponent(n.id)}`;
  const nodeMenu = (e: React.MouseEvent, n: GraphNode) => {
    setNodeSel(n.id); setEdgeSel(null);
    ctx(e, [
      { label: 'Focus ego network', onClick: () => setParam('focus', n.id) },
      ...(focus ? [{ label: 'Clear focus', onClick: () => setParam('focus', '') }] : []),
      { label: 'Show connections', onClick: () => nav(connectionsHref(n)) },
      { label: n.type === 'email' ? 'Show messages from / to this address' : 'Search items for this party', onClick: () => nav(analyseHref(cid, { q: partyQuery(n) })) },
      { label: 'Show their emails in Analyse', icon: <Mail size={14} />, disabled: !emailAddrs(n as GNode).length, onClick: () => nav(emailsHref(n as GNode)) },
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
  const totalMsgs = (lay?.es || []).reduce((s, e) => s + e.weight, 0);
  const strongest = (lay?.es || []).slice().sort((a, b) => b.weight - a.weight).slice(0, 8);
  const topParties = (lay?.ns || []).slice().sort((a, b) => b.count - a.count).slice(0, 6);
  const edgeA = edgeSel ? nodeById(edgeSel[0]) : null;
  const edgeB = edgeSel ? nodeById(edgeSel[1]) : null;

  return (
    <Page fill className="comms-page">
      <PageHead title="Communications"
        subtitle="Parties from e-mail headers and chat messages, merged per person. Hover a party to light its contacts, click a line to read the messages, double-click to focus." />
      <div className="comms-layout">
        <Card padding="none" className="comms-graph graph-canvas" aria-label="Communication network">
          <div className="comms-toolbar">
            <Network size={16} className="comms-toolbar__icon" aria-hidden="true" />
            <PillTabs aria-label="Channel" size="sm" value={channel || 'all'} onChange={(id) => setParam('channel', id === 'all' ? '' : id)}
              items={[{ id: 'all', label: 'All channels' }, ...channels.map((c) => ({ id: c, label: CHANNEL_LABEL[c] ?? c }))]} />
            <label className="comms-slider">
              <span>Min messages</span>
              <input type="range" min={1} max={Math.max(10, lay?.maxW ?? 10)} value={minW} onChange={(e) => setMinW(Number(e.target.value))} aria-label="Minimum messages per link" />
              <b className="ui-tnum">{minW}</b>
            </label>
            {focus && <Chip tone="lavender" size="sm" onRemove={() => setParam('focus', '')} removeLabel="Clear focus">Focus: {nodeById(focus)?.label ?? focus}</Chip>}
            <IconButton label="Fit to screen" size="sm" variant="card" icon={<Maximize2 size={15} strokeWidth={1.75} />} onClick={fit} />
          </div>
          {isLoading && !lay ? <div className="comms-empty"><SkeletonGroup><Skeleton variant="circle" width={120} height={120} /></SkeletonGroup></div> : !lay?.ns.length ? (
            <div className="comms-empty"><EmptyState icon={<Network />} title="No communications" description="No e-mail or chat traffic matches these filters. Lower the minimum message count or clear the focus." /></div>
          ) : (
            <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMid meet" className="comms-svg"
              onClick={(e) => { if (e.target === svgRef.current) { setNodeSel(null); setEdgeSel(null); } }}>
              <g ref={gRef}>
                {lay.es.map((e) => {
                  const touches = !!active && (e.source.id === active || e.target.id === active);
                  const sel = edgeSel && ((edgeSel[0] === e.source.id && edgeSel[1] === e.target.id) || (edgeSel[1] === e.source.id && edgeSel[0] === e.target.id));
                  const cls = sel ? 'comms-edge is-selected' : touches ? 'comms-edge is-lit' : active ? 'comms-edge is-dim' : 'comms-edge';
                  return (
                    <g key={`${e.source.id}|${e.target.id}`} className={cls}
                      onClick={(ev) => { ev.stopPropagation(); setEdgeSel([e.source.id, e.target.id]); setNodeSel(null); }}
                      onContextMenu={(ev) => { hide(); edgeMenu(ev, e); }}
                      onMouseMove={(ev) => show(ev, <><b>{e.source.label}</b> ⇄ <b>{e.target.label}</b><div className="xs-tip__sub">{fmtNum(e.weight)} messages · {e.channels.join(', ')}</div><div className="xs-tip__sub">{fmtDate(e.first, { seconds: false })} → {fmtDate(e.last, { seconds: false })}</div></>)}
                      onMouseLeave={hide}>
                      <line x1={e.source.x} y1={e.source.y} x2={e.target.x} y2={e.target.y} className="comms-edge__hit" />
                      <line x1={e.source.x} y1={e.source.y} x2={e.target.x} y2={e.target.y} className="comms-edge__line" strokeWidth={1.25 + (e.weight / lay.maxW) * 8} />
                    </g>
                  );
                })}
                {lay.ns.map((n) => {
                  const lit = isLit(n.id);
                  const slot = avatarSlot(n.id);
                  const selected = nodeSel === n.id || (!!edgeSel && edgeSel.includes(n.id));
                  const showLabel = n.r > 18 || (lit && !!active) || selected;
                  return (
                    <g key={n.id} transform={`translate(${n.x},${n.y})`} className={`comms-node${lit ? '' : ' is-dim'}${selected ? ' is-selected' : ''}`}
                      onMouseEnter={() => setHover(n.id)} onMouseLeave={() => { setHover(null); hide(); }}
                      onMouseMove={(ev) => show(ev, <><b>{n.label}</b>{n.label !== n.id && <div className="ui-mono xs-tip__sub">{n.id}</div>}<div className="xs-tip__sub">{fmtNum(n.count)} messages · {neighbours.get(n.id)?.size ?? 0} contacts{n.aliases?.length ? ` · ${n.aliases.length} alias${n.aliases.length === 1 ? '' : 'es'}` : ''}</div>{n.custodian_owner && <div className="xs-tip__sub">Custodian (device / mailbox owner)</div>}</>)}
                      onClick={(ev) => { ev.stopPropagation(); setNodeSel(n.id); setEdgeSel(null); }}
                      onContextMenu={(ev) => { hide(); nodeMenu(ev, n); }}
                      onDoubleClick={(ev) => { ev.stopPropagation(); setParam('focus', n.id); }}>
                      <circle r={n.r + 9} className="comms-node__halo" />
                      <circle r={n.r} className="comms-node__disc" fill={`var(--av-${slot}-bg)`} stroke={`var(--av-${slot}-fg)`} />
                      {n.custodian_owner && <circle r={n.r + 3.5} className="comms-node__owner" />}
                      {n.r >= 13 && <text className="comms-node__initials" fill={`var(--av-${slot}-fg)`} fontSize={Math.max(11, Math.min(22, n.r * 0.7))} dy="0.35em" textAnchor="middle">{initials(n.label)}</text>}
                      {showLabel && <text y={n.r + 22} textAnchor="middle" className="comms-node__label">{n.label.length > 26 ? n.label.slice(0, 25) + '…' : n.label}</text>}
                    </g>
                  );
                })}
              </g>
            </svg>
          )}
          <div className="comms-legend" aria-label="Legend">
            <span><i className="comms-lg comms-lg--owner" />Custodian</span>
            <span><i className="comms-lg comms-lg--sel" />Selected</span>
            <span><i className="comms-lg comms-lg--edge" />Line width = messages</span>
            <span className="xs-muted">Circle size = messages · colours identify people</span>
          </div>
          {tipNode}
        </Card>

        <aside className="comms-side ui-scroll" aria-label="Details">
          {edgeSel && edgeA && edgeB ? (
            <MessagesPanel a={edgeA} b={edgeB} onClose={() => setEdgeSel(null)} />
          ) : selNode ? (
            <>
              <Card className="comms-panel comms-person"
                action={<IconButton glyph="close" label="Close details" size="sm" onClick={() => setNodeSel(null)} />}>
                <div className="comms-person__head">
                  <Avatar name={selNode.label} seed={selNode.id} size={56} />
                  <div className="comms-person__titles">
                    <h2 className="ui-title comms-person__name">{selNode.label}</h2>
                    <span className="ui-mono comms-person__id" title={selNode.id}>{selNode.id}</span>
                    <span className="comms-person__badges">
                      <Badge size="sm" tone="neutral" variant="soft">{TYPE_LABEL[selNode.type] ?? selNode.type}</Badge>
                      {selNode.custodian_owner && <Badge size="sm" tone="dark">Custodian</Badge>}
                    </span>
                  </div>
                </div>
                <div className="comms-person__stats">
                  <StatNumber size="m" value={fmtNum(selNode.count)} label="messages" />
                  <StatNumber size="m" value={fmtNum(neighbours.get(selNode.id)?.size ?? 0)} label="contacts" />
                </div>
                {!!selNode.aliases?.length && (
                  <div className="comms-aliases">
                    <SectionLabel>Also known as ({selNode.aliases.length})</SectionLabel>
                    <div className="comms-aliases__chips">{selNode.aliases.map((a) => <Chip key={a} tone="neutral" size="sm" title={a}>{a}</Chip>)}</div>
                  </div>
                )}
                <div className="comms-actions">
                  <Button size="sm" variant="primary" leadingIcon={<Crosshair />} onClick={() => setParam('focus', selNode.id)}>Focus ego network</Button>
                  <Button size="sm" variant="secondary" leadingIcon={<Share2 />} onClick={() => nav(connectionsHref(selNode))}>Show connections</Button>
                  <Button size="sm" variant="secondary" leadingIcon={<Search />} onClick={() => nav(analyseHref(cid, { q: partyQuery(selNode) }))}>Items</Button>
                  {emailAddrs(selNode).length > 0 && (
                    <Button size="sm" variant="secondary" leadingIcon={<Mail />} onClick={() => nav(emailsHref(selNode))}
                      title={`E-mails sent or received by ${emailAddrs(selNode).join(', ')} (and linked addresses)`}>Show their emails in Analyse</Button>
                  )}
                </div>
              </Card>
              <Card className="comms-panel" title="Contacts" subtitle={`${fmtNum(neighbours.get(selNode.id)?.size ?? 0)} parties, strongest first`}>
                <RowList aria-label="Contacts" className="comms-list">
                  {lay!.es.filter((e) => e.source.id === selNode.id || e.target.id === selNode.id).sort((a, b) => b.weight - a.weight).map((e) => {
                    const o = e.source.id === selNode.id ? e.target : e.source;
                    return (
                      <ListRow key={o.id} dense leading={<Avatar name={o.label} seed={o.id} size="sm" />} title={o.label}
                        secondary={<span className="ui-ellipsis">{e.channels.join(', ')} · {fmtDate(e.last, { seconds: false })}</span>}
                        metrics={[<Badge key="n" tone="lavender" variant="soft" size="sm" caps={false}>{fmtNum(e.weight)}</Badge>]}
                        onClick={() => setEdgeSel([selNode.id, o.id])} onContextMenu={(ev) => nodeMenu(ev, o)} />
                    );
                  })}
                </RowList>
              </Card>
            </>
          ) : (
            <>
              <Card className="comms-panel" title="Network" subtitle={focus ? `Ego network of ${nodeById(focus)?.label ?? focus}` : channel ? `${channel} only` : 'All channels'}>
                <div className="comms-stats">
                  <StatNumber size="l" value={fmtNum(lay?.ns.length ?? 0)} label="parties" />
                  <StatNumber size="l" value={fmtNum(lay?.es.length ?? 0)} label="links" />
                  <StatNumber size="l" value={fmtNum(totalMsgs)} label="messages" />
                </div>
              </Card>
              <Card className="comms-panel" title="Strongest links" subtitle="Click to read the messages">
                {!strongest.length ? <EmptyState size="sm" title="No links" /> : (
                  <RowList aria-label="Strongest links" className="comms-list">
                    {strongest.map((e) => (
                      <ListRow key={`${e.source.id}|${e.target.id}`} dense
                        leading={<AvatarStack size="sm" people={people(e.source, e.target)} label={`${e.source.label} and ${e.target.label}`} />}
                        title={<span className="ui-ellipsis">{e.source.label} ⇄ {e.target.label}</span>}
                        secondary={<span className="ui-ellipsis">{e.channels.join(', ')} · {fmtDate(e.first, { seconds: false }).slice(0, 10)} → {fmtDate(e.last, { seconds: false }).slice(0, 10)}</span>}
                        metrics={[<Badge key="n" tone="lavender" variant="soft" size="sm" caps={false}>{fmtNum(e.weight)}</Badge>]}
                        onClick={() => { setEdgeSel([e.source.id, e.target.id]); setNodeSel(null); }}
                        onContextMenu={(ev) => edgeMenu(ev, e)} />
                    ))}
                  </RowList>
                )}
              </Card>
              <Card className="comms-panel" title="Most active parties">
                <RowList aria-label="Most active parties" className="comms-list">
                  {topParties.map((n) => (
                    <ListRow key={n.id} dense leading={<Avatar name={n.label} seed={n.id} size="sm" />}
                      title={n.label} badge={n.custodian_owner ? <Badge size="sm" tone="dark">Custodian</Badge> : undefined}
                      secondary={<span className="ui-mono ui-ellipsis">{n.id}</span>}
                      metrics={[<span key="n" className="ui-tnum">{fmtNum(n.count)} msgs</span>]}
                      onClick={() => { setNodeSel(n.id); setEdgeSel(null); }} onContextMenu={(ev) => nodeMenu(ev, n)} />
                  ))}
                </RowList>
              </Card>
            </>
          )}
        </aside>
      </div>
    </Page>
  );
}
