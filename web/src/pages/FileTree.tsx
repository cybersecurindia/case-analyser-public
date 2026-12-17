import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, FolderOpen, HardDrive, Lock, TriangleAlert, Plus } from 'lucide-react';
import { api } from '../api/client';
import type { ItemSummary, SortField, TreeNode } from '../api/types';
import { fmtNum } from '../lib/format';
import { qk, useCaseId, useLocalStorage } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { CategoryIcon } from '../components/CategoryIcon';
import ResultsTable, { columnsFor } from '../components/ResultsTable';
import DetailPane from '../components/DetailPane';
import { Empty, SkeletonRows } from '../components/ui';

function Node({ n, depth, active, onPick, expanded, toggle }: {
  n: TreeNode; depth: number; active: number | null; onPick: (n: TreeNode) => void; expanded: Set<number>; toggle: (id: number) => void;
}) {
  const cid = useCaseId();
  const open = expanded.has(n.id);
  const canExpand = (n.is_dir || n.is_container) && n.child_count > 0;
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'tree', n.id), queryFn: () => api.tree(cid, n.id), enabled: open && canExpand });
  const kids = (data || []).filter((k) => k.is_dir || k.is_container);
  return (
    <>
      <div className={`tnode ${active === n.id ? 'active' : ''}`} style={{ paddingLeft: 6 + depth * 14 }} onClick={() => onPick(n)} title={n.name}>
        <span className="tw" onClick={(e) => { e.stopPropagation(); if (canExpand) toggle(n.id); }}>
          {canExpand ? (open ? <ChevronDown size={13} /> : <ChevronRight size={13} />) : null}
        </span>
        {depth === 0 ? <HardDrive size={14} color="var(--accent)" /> : n.is_dir && open ? <FolderOpen size={14} color="var(--s7)" /> : <CategoryIcon category={n.category} size={14} boxed={false} />}
        <span className="ellipsis" style={{ marginLeft: 4 }}>{n.name}</span>
        {n.status === 'encrypted' && <Lock size={11} color="var(--warn)" />}
        {(n.status === 'corrupt' || n.status === 'error') && <TriangleAlert size={11} color="var(--bad)" />}
        {n.status === 'limit' && <span className="badge warn" style={{ height: 15, fontSize: 9.5 }}>limit</span>}
        <span className="cnt">{n.child_count ? fmtNum(n.child_count) : ''}</span>
      </div>
      {open && (isLoading ? <div style={{ paddingLeft: 26 + depth * 14 }}><SkeletonRows n={2} h={10} /></div> :
        kids.map((k) => <Node key={k.id} n={k} depth={depth + 1} active={active} onPick={onPick} expanded={expanded} toggle={toggle} />))}
    </>
  );
}

export default function FileTree() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const nodeId = Number(params.get('node')) || null;
  const itemId = Number(params.get('item')) || null;
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [sort, setSort] = useState<{ field: SortField; dir: 'asc' | 'desc' } | null>(null);
  const [detailW] = useLocalStorage('ca.detailW', 540);
  const [checked, setChecked] = useState<Set<number>>(new Set());

  const roots = useQuery({ queryKey: qk.sub(cid, 'tree', 'root'), queryFn: () => api.tree(cid) });
  useEffect(() => {
    if (!nodeId && roots.data?.length) {
      setParams({ node: String(roots.data[0].id) }, { replace: true });
      setExpanded(new Set([roots.data[0].id]));
    }
  }, [roots.data, nodeId, setParams]);

  // when navigating to a node (e.g. from breadcrumbs), expand its ancestors
  const nodeDetail = useQuery({ queryKey: qk.sub(cid, 'item', nodeId), queryFn: () => api.item(cid, nodeId!), enabled: !!nodeId });
  useEffect(() => {
    if (nodeDetail.data) setExpanded((e) => new Set([...e, ...nodeDetail.data!.ancestors.map((a) => a.id), nodeDetail.data!.id]));
  }, [nodeDetail.data]);

  const children = useQuery({ queryKey: qk.sub(cid, 'children', nodeId), queryFn: () => api.children(cid, nodeId!, 1, 1000), enabled: !!nodeId });
  const items = useMemo(() => {
    const arr = [...(children.data?.items || [])];
    if (sort) {
      const key = (i: ItemSummary): string | number => sort.field === 'size' ? i.size ?? -1 : sort.field === 'name' ? i.name.toLowerCase() : sort.field === 'category' ? i.category : i.doc_time || i.mtime || '';
      arr.sort((a, b) => { const x = key(a), y = key(b); return (x < y ? -1 : x > y ? 1 : 0) * (sort.dir === 'asc' ? 1 : -1); });
    } else {
      arr.sort((a, b) => Number(b.is_dir || b.is_container) - Number(a.is_dir || a.is_container) || a.name.localeCompare(b.name));
    }
    return arr;
  }, [children.data, sort]);
  const columns = useMemo(() => columnsFor(null, false, false).filter((c) => c.key !== 'path'), []);

  const pick = (id: number, item?: number | null) => {
    const p: Record<string, string> = { node: String(id) };
    if (item) p.item = String(item);
    setParams(p);
    setChecked(new Set());
  };
  const toggle = (id: number) => setExpanded((e) => { const n = new Set(e); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  if (roots.data && roots.data.length === 0) {
    return <div className="page"><div className="card" style={{ marginTop: 40 }}><Empty icon={<HardDrive size={22} />} title="Add evidence to get started" action={<button className="btn primary" onClick={() => nav(`/cases/${cid}/evidence`)}><Plus size={15} /> Add evidence</button>}>The file tree shows every evidence folder with archives, mailboxes and emails expandable like folders.</Empty></div></div>;
  }
  return (
    <div className="three" style={{ gridTemplateColumns: `300px minmax(420px, 1fr) ${detailW}px` }}>
      <aside className="pane pane-left" aria-label="Evidence tree">
        <div className="ftree">
          {roots.isLoading ? <SkeletonRows n={6} /> : (roots.data || []).map((r) => <Node key={r.id} n={r} depth={0} active={nodeId} onPick={(n) => pick(n.id)} expanded={expanded} toggle={toggle} />)}
        </div>
      </aside>
      <section className="pane">
        <div className="resbar">
          <span className="ellipsis"><b style={{ color: 'var(--text)' }}>{nodeDetail.data?.name ?? '…'}</b> <span className="faint">· {fmtNum(children.data?.total ?? 0)} children</span></span>
          <div style={{ flex: 1 }} />
          {nodeId && <button className="btn sm" onClick={() => nav(analyseHref(cid, { filters: { parent_id: nodeId } }))}>Open in Analyse</button>}
        </div>
        {children.isLoading ? <SkeletonRows n={14} /> : !items.length ? <Empty title="Empty">This folder or container has no members.</Empty> : (
          <ResultsTable items={items} total={items.length} columns={columns} columnsKey="tree" selected={itemId} checked={checked}
            onSelect={(id) => setParams({ node: String(nodeId), item: String(id) }, { replace: true })}
            onOpen={(it) => { if (it.is_dir || it.is_container) { pick(it.id); setExpanded((e) => new Set([...e, nodeId!, it.id])); } }}
            onCheck={(id) => setChecked((c) => { const n = new Set(c); if (n.has(id)) n.delete(id); else n.add(id); return n; })}
            onCheckAll={(all) => setChecked(all ? new Set(items.map((i) => i.id)) : new Set())}
            sort={sort} onSort={(f) => setSort((s) => ({ field: f, dir: s?.field === f && s.dir === 'asc' ? 'desc' : 'asc' }))} rowHeight={32} />
        )}
      </section>
      <aside className="pane pane-right">
        <DetailPane itemId={itemId} onSelect={(id) => { qc.fetchQuery({ queryKey: qk.sub(cid, 'item', id), queryFn: () => api.item(cid, id) }).then((d) => pick(d.parent_id ?? nodeId!, id)); }}
          onOpenContainer={(id) => pick(id)}
          onFilter={(f, q) => nav(analyseHref(cid, { filters: f, q: q ?? '' }))} />
      </aside>
    </div>
  );
}
