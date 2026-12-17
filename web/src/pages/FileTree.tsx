import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, FolderOpen, HardDrive, Lock, TriangleAlert, Boxes, Filter, ListTree, Copy, Save } from 'lucide-react';
import { api } from '../api/client';
import type { ItemSummary, SortField, TreeNode } from '../api/types';
import { fmtNum } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { displayPath } from '../lib/format';
import { saveNativeAs } from '../lib/files';
import { analyseHref } from '../lib/searchState';
import { CategoryIcon } from '../components/CategoryIcon';
import ResultsTable, { columnsFor } from '../components/ResultsTable';
import DetailPane from '../components/DetailPane';
import { Empty, SkeletonRows } from '../components/ui';
import { SEP, useContextMenu } from '../components/Menu';
import { Splitter, usePaneSize } from '../components/Splitter';
import { copyItem, useItemMenu } from '../examine/itemMenu';
import { usePublishSelection, usePublishStats } from '../examine/workbench';
import { useShell } from '../examine/shell';

function Node({ n, depth, active, onPick, expanded, toggle, onMenu }: {
  n: TreeNode; depth: number; active: number | null; onPick: (n: TreeNode) => void; expanded: Set<number>; toggle: (id: number) => void;
  onMenu: (e: React.MouseEvent, n: TreeNode, open: boolean, canExpand: boolean) => void;
}) {
  const cid = useCaseId();
  const open = expanded.has(n.id);
  const canExpand = (n.is_dir || n.is_container) && n.child_count > 0;
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'tree', n.id), queryFn: () => api.tree(cid, n.id), enabled: open && canExpand });
  const kids = (data || []).filter((k) => k.is_dir || k.is_container);
  return (
    <>
      <div className={`tnode ${active === n.id ? 'active' : ''}`} style={{ paddingLeft: 6 + depth * 14 }} onClick={() => onPick(n)} title={n.name}
        onDoubleClick={() => canExpand && toggle(n.id)} onContextMenu={(e) => onMenu(e, n, open, canExpand)}>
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
        kids.map((k) => <Node key={k.id} n={k} depth={depth + 1} active={active} onPick={onPick} expanded={expanded} toggle={toggle} onMenu={onMenu} />))}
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
  const [leftW, startLeft, resetLeft] = usePaneSize('ca.treeW', 300, 200, 560);
  const [detailW, startDetail, resetDetail] = usePaneSize('ca.detailW', 540, 340, 1000);
  const [checked, setChecked] = useState<Set<number>>(new Set());
  const ctx = useContextMenu();
  const shell = useShell();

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
  const checkedIds = useMemo(() => [...checked], [checked]);
  usePublishSelection(checkedIds, itemId);
  usePublishStats({ results: children.data ? children.data.total : null, filters: 0 });
  const itemMenu = useItemMenu({
    onOpen: (id) => setParams({ node: String(nodeId), item: String(id) }, { replace: true }),
    onBrowse: (c, sel) => pick(c, sel),
  });
  const nodeMenu = (e: React.MouseEvent, n: TreeNode, open: boolean, canExpand: boolean) => {
    pick(n.id);
    const detail = () => qc.fetchQuery({ queryKey: qk.sub(cid, 'item', n.id), queryFn: () => api.item(cid, n.id), staleTime: 60_000 });
    ctx(e, [
      { label: 'Open', icon: <FolderOpen size={14} />, onClick: () => pick(n.id) },
      { label: open ? 'Collapse' : 'Expand', icon: <ListTree size={14} />, disabled: !canExpand, onClick: () => toggle(n.id) },
      { label: 'Open in Analyse', icon: <Filter size={14} />, onClick: () => nav(analyseHref(cid, { filters: { parent_id: n.id } })) },
      SEP,
      { label: 'Copy', icon: <Copy size={14} />, submenu: [copyItem('Name', () => n.name), copyItem('Path', async () => displayPath((await detail()).vpath)), copyItem('Item ID', () => String(n.id))] },
      ...(!n.is_dir ? [{ label: 'Save native as…', icon: <Save size={14} />, onClick: () => { saveNativeAs(cid, n); } }] : []),
    ]);
  };

  if (roots.data && roots.data.length === 0) {
    return <div className="page"><div className="card" style={{ marginTop: 40 }}><Empty icon={<HardDrive size={22} />} title="No evidence in this case yet" action={<button className="btn primary" onClick={() => shell.openProcessor()}><Boxes size={15} /> Add evidence in Case Processor</button>}>The file tree shows every evidence folder with archives, mailboxes and emails expandable like folders.</Empty></div></div>;
  }
  return (
    <div className="three" style={{ gridTemplateColumns: `${leftW}px minmax(360px, 1fr) ${detailW}px` }}>
      <aside className="pane pane-left" aria-label="Evidence tree">
        <Splitter dir={1} onStart={startLeft} onReset={resetLeft} className="right" />
        <div className="ftree">
          {roots.isLoading ? <SkeletonRows n={6} /> : (roots.data || []).map((r) => <Node key={r.id} n={r} depth={0} active={nodeId} onPick={(n) => pick(n.id)} expanded={expanded} toggle={toggle} onMenu={nodeMenu} />)}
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
            sort={sort} onSort={(f) => setSort((s) => ({ field: f, dir: s?.field === f && s.dir === 'asc' ? 'desc' : 'asc' }))} rowHeight={32}
            onContextMenu={(e, it) => itemMenu(e, it)} />
        )}
      </section>
      <aside className="pane pane-right">
        <Splitter dir={-1} onStart={startDetail} onReset={resetDetail} className="left" />
        <DetailPane itemId={itemId} onSelect={(id) => { qc.fetchQuery({ queryKey: qk.sub(cid, 'item', id), queryFn: () => api.item(cid, id) }).then((d) => pick(d.parent_id ?? nodeId!, id)); }}
          onOpenContainer={(id) => pick(id)}
          onFilter={(f, q) => nav(analyseHref(cid, { filters: f, q: q ?? '' }))} />
      </aside>
    </div>
  );
}
