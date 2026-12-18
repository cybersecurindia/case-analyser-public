import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { FolderOpen, HardDrive, Boxes, Filter, ListTree, Copy, Save, Folder } from 'lucide-react';
import { api } from '../api/client';
import type { ItemSummary, SortField, TreeNode } from '../api/types';
import { displayPath, fmtNum } from '../lib/format';
import { qk, useCaseId } from '../lib/hooks';
import { saveNativeAs } from '../lib/files';
import { analyseHref } from '../lib/searchState';
import { Button, Checkbox, EmptyState, NavTree, PillSelect, Skeleton, SkeletonGroup } from '../ui';
import type { NavItem } from '../ui';
import { CategoryIcon } from '../components/CategoryIcon';
import ResultsTable, { statusBadge } from '../components/ResultsTable';
import DetailPane from '../components/DetailPane';
import TagPicker from '../components/TagPicker';
import { SEP, useContextMenu } from '../components/Menu';
import { Splitter, usePaneSize } from '../components/Splitter';
import { copyItem, useItemMenu } from '../examine/itemMenu';
import { usePublishSelection, usePublishStats } from '../examine/workbench';
import { useShell } from '../examine/shell';
import { overlayOpen } from './Analyse';
import { FsFilterToggles, FsNodeLabel, FsRowStyles, fsNodeIcon, hasFsFlags, isDeleted, isListedOnly, isVolumeName, passesFsFilters, useFsFilters, type FsFlags } from '../features/images';
import { StarBulkButton } from '../features/keyevidence';
import './ExaminerLists.css';

const canExpand = (n: TreeNode) => (n.is_dir || n.is_container) && n.child_count > 0;

const SORTS = [
  { value: 'default', label: 'Folders first' }, { value: 'name:asc', label: 'Name A–Z' }, { value: 'name:desc', label: 'Name Z–A' },
  { value: 'size:desc', label: 'Largest first' }, { value: 'size:asc', label: 'Smallest first' }, { value: 'doc_time:desc', label: 'Newest first' },
  { value: 'doc_time:asc', label: 'Oldest first' }, { value: 'category:asc', label: 'Category' },
];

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
  const [detailW, startDetail, resetDetail] = usePaneSize('ca.detailW', 520, 360, 1000);
  const [checked, setChecked] = useState<Set<number>>(new Set());
  const ctx = useContextMenu();
  const shell = useShell();
  const [fsf, setFsf] = useFsFilters();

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

  // lazy children for every expanded node
  const expandedIds = useMemo(() => [...expanded], [expanded]);
  const kidsQ = useQueries({ queries: expandedIds.map((id) => ({ queryKey: qk.sub(cid, 'tree', id), queryFn: () => api.tree(cid, id), staleTime: 60_000 })) });
  const kidsOf = new Map<number, TreeNode[] | undefined>();
  expandedIds.forEach((id, i) => kidsOf.set(id, kidsQ[i]?.data));
  const nodeIndex = new Map<string, TreeNode>();
  const toNav = (n: TreeNode, depth: number): NavItem => {
    nodeIndex.set(`n:${n.id}`, n);
    let children: NavItem[] | undefined;
    if (canExpand(n)) {
      const kids = kidsOf.get(n.id);
      if (!expanded.has(n.id) || !kids) children = [{ id: `load:${n.id}`, label: <span className="ax-tloading">Loading…</span>, disabled: true }];
      else {
        const dirs = kids.filter((k) => (k.is_dir || k.is_container) && passesFsFilters(k as TreeNode & FsFlags, fsf));
        children = dirs.length ? dirs.map((k) => toNav(k, depth + 1)) : undefined;
      }
    }
    const open = expanded.has(n.id);
    return {
      id: `n:${n.id}`,
      label: <FsNodeLabel n={n}><span className="ax-tlabel" title={isDeleted(n as TreeNode & FsFlags) ? `${n.name} (deleted)` : n.name}><span>{n.name}</span>{statusBadge(n.status)}</span></FsNodeLabel>,
      icon: depth === 0 ? <HardDrive /> : fsNodeIcon(n) ?? (n.is_dir ? (open ? <FolderOpen /> : <Folder />) : <CategoryIcon category={n.category} size={16} boxed={false} />),
      count: n.child_count ? fmtNum(n.child_count) : undefined,
      children,
    };
  };
  const navItems = (roots.data || []).map((r) => toNav(r, 0));

  const children = useQuery({ queryKey: qk.sub(cid, 'children', nodeId), queryFn: () => api.children(cid, nodeId!, 1, 1000), enabled: !!nodeId });
  const allChildren = children.data?.items;
  const items = useMemo(() => {
    const arr = (allChildren || []).filter((i) => passesFsFilters(i as ItemSummary & FsFlags, fsf));
    if (sort) {
      const key = (i: ItemSummary): string | number => sort.field === 'size' ? i.size ?? -1 : sort.field === 'name' ? i.name.toLowerCase() : sort.field === 'category' ? i.category : i.doc_time || i.mtime || '';
      arr.sort((a, b) => { const x = key(a), y = key(b); return (x < y ? -1 : x > y ? 1 : 0) * (sort.dir === 'asc' ? 1 : -1); });
    } else {
      arr.sort((a, b) => Number(b.is_dir || b.is_container) - Number(a.is_dir || a.is_container) || a.name.localeCompare(b.name));
    }
    return arr;
  }, [allChildren, sort, fsf]);
  // file-system toggles only where image evidence exists (flags present, or volume nodes in view)
  const fsCounts = useMemo(() => {
    const l = (allChildren || []) as (ItemSummary & FsFlags)[];
    return { deleted: l.filter(isDeleted).length, listed: l.filter(isListedOnly).length };
  }, [allChildren]);
  const showFsToggles = (allChildren || []).some((i) => hasFsFlags(i) && (isDeleted(i as FsFlags) || isListedOnly(i as FsFlags)))
    || [...kidsOf.values()].some((k) => k?.some((n) => isVolumeName(n.name) || isDeleted(n as TreeNode & FsFlags)));

  const pick = (id: number, item?: number | null) => {
    const p: Record<string, string> = { node: String(id) };
    if (item) p.item = String(item);
    setParams(p);
    setChecked(new Set());
  };
  const selectItem = (id: number) => setParams({ node: String(nodeId), item: String(id) }, { replace: true });
  const toggle = (id: number) => setExpanded((e) => { const n = new Set(e); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const checkedIds = useMemo(() => [...checked], [checked]);
  usePublishSelection(checkedIds, itemId);
  usePublishStats({ results: children.data ? children.data.total : null, filters: 0 });
  const itemMenu = useItemMenu({ onOpen: selectItem, onBrowse: (c, sel) => pick(c, sel) });
  const onOpen = (it: ItemSummary) => { if (it.is_dir || it.is_container || it.child_count > 0) { pick(it.id); setExpanded((e) => new Set([...e, nodeId!, it.id])); } };
  const nodeMenu = (e: React.MouseEvent, n: TreeNode) => {
    const open = expanded.has(n.id);
    pick(n.id);
    const detail = () => qc.fetchQuery({ queryKey: qk.sub(cid, 'item', n.id), queryFn: () => api.item(cid, n.id), staleTime: 60_000 });
    ctx(e, [
      { label: 'Open', icon: <FolderOpen size={14} />, onClick: () => pick(n.id) },
      { label: open ? 'Collapse' : 'Expand', icon: <ListTree size={14} />, disabled: !canExpand(n), onClick: () => toggle(n.id) },
      { label: 'Open in Analyse', icon: <Filter size={14} />, onClick: () => nav(analyseHref(cid, { filters: { parent_id: n.id } })) },
      SEP,
      { label: 'Copy', icon: <Copy size={14} />, submenu: [copyItem('Name', () => n.name), copyItem('Path', async () => displayPath((await detail()).vpath)), copyItem('Item ID', () => String(n.id))] },
      ...(!n.is_dir ? [{ label: 'Save native as…', icon: <Save size={14} />, onClick: () => { saveNativeAs(cid, n); } }] : []),
    ]);
  };

  // keyboard in the children list (same model as Analyse)
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.defaultPrevented || ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(t.tagName) || t.isContentEditable || e.altKey || e.ctrlKey || e.metaKey) return;
      if (t.closest('.cm, .modal, .menubar, [role="dialog"], [role="tablist"], [role="tree"], .ui-popover') || overlayOpen()) return;
      const idx = items.findIndex((i) => i.id === itemId);
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        const next = idx < 0 ? 0 : Math.max(0, Math.min(items.length - 1, idx + (e.key === 'ArrowDown' ? 1 : -1)));
        if (items[next]) selectItem(items[next].id);
      } else if (e.key === 'Enter' && items[idx]) onOpen(items[idx]);
      else if (e.key === ' ' && items[idx]) { e.preventDefault(); const id = items[idx].id; setChecked((c) => { const n = new Set(c); if (n.has(id)) n.delete(id); else n.add(id); return n; }); }
      else if (e.key === 'Escape') setChecked(new Set());
    };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  });

  if (roots.data && roots.data.length === 0) {
    return (
      <div className="ax-page"><div className="ax-main ax-main__empty">
        <EmptyState icon={<HardDrive />} title="No evidence in this case yet" description="The file tree shows every evidence folder with archives, mailboxes and emails expandable like folders."
          actions={<Button variant="primary" leadingIcon={<Boxes size={15} />} onClick={() => shell.openProcessor()}>Add evidence in Case Processor</Button>} />
      </div></div>
    );
  }
  const allChecked = items.length > 0 && items.every((i) => checked.has(i.id));
  const nd = nodeDetail.data;
  return (
    <div className="ax-screen" style={{ ['--ax-left' as string]: `${leftW}px`, ['--ax-right' as string]: `${detailW}px` }}>
      <aside className="ax-side" aria-label="Evidence tree">
        <Splitter dir={1} onStart={startLeft} onReset={resetLeft} className="ax-split ax-split--right" />
        <div className="ax-side__scroll ui-scroll">
          <div className="ax-side__head"><h2 className="ax-side__title">Evidence</h2><span className="ax-faint ui-small">{fmtNum(roots.data?.length ?? 0)} sources · archives and mailboxes expand like folders</span></div>
          <div className="ftree ax-ftree" onContextMenu={(e) => {
            const id = (e.target as HTMLElement).closest<HTMLElement>('[data-nav-id]')?.dataset.navId;
            const n = id ? nodeIndex.get(id) : undefined;
            if (n) nodeMenu(e, n);
          }}>
            {roots.isLoading ? <SkeletonGroup className="ax-side__skel">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} width={`${50 + i * 7}%`} />)}</SkeletonGroup> : (
              <NavTree aria-label="Evidence tree" sections={[{ id: 'ev', items: navItems }]} value={nodeId ? `n:${nodeId}` : undefined}
                expanded={expandedIds.map((i) => `n:${i}`)}
                onExpandedChange={(ids) => setExpanded(new Set(ids.filter((x) => x.startsWith('n:')).map((x) => Number(x.slice(2)))))}
                onSelect={(id) => { const n = nodeIndex.get(id); if (n) { const wasSel = n.id === nodeId; pick(n.id); if (canExpand(n) && !wasSel) setExpanded((e) => new Set([...e, n.id])); } }} />
            )}
          </div>
        </div>
      </aside>
      <section className="ax-main" aria-label="Folder contents">
        <header className="ax-main__head">
          {nd && nd.ancestors.length > 0 && (
            <nav className="ax-crumbbar" aria-label="Location">
              {nd.ancestors.map((a, i) => <span key={a.id} className="ax-crumbs__seg">{i > 0 && <span className="ax-crumbs__sep" aria-hidden>›</span>}<button type="button" className="ax-crumbs__btn" onClick={() => pick(a.id)}>{a.name}</button></span>)}
            </nav>
          )}
          <div className="ax-resbar">
            <Checkbox checked={allChecked} indeterminate={checked.size > 0 && !allChecked} disabled={!items.length} aria-label="Select all children"
              onChange={(on) => setChecked(on ? new Set(items.map((i) => i.id)) : new Set())} />
            <h2 className="ax-resbar__title" title={nd?.name}>{nd?.name ?? '…'}</h2>
            {nd && statusBadge(nd.status)}
            <span className="ax-resbar__meta ui-tnum"><b>{fmtNum(children.data?.total ?? 0)}</b> children</span>
            <span className="ax-resbar__tools">
              <PillSelect label="Sort" size="sm" value={sort ? `${sort.field}:${sort.dir}` : 'default'} options={SORTS}
                onChange={(v) => { if (v === 'default') setSort(null); else { const [f, d] = v.split(':'); setSort({ field: f as SortField, dir: d as 'asc' | 'desc' }); } }} />
              {nodeId && <Button size="sm" variant="secondary" leadingIcon={<Filter size={14} />} onClick={() => nav(analyseHref(cid, { filters: { parent_id: nodeId } }))}>Open in Analyse</Button>}
            </span>
          </div>
          {showFsToggles && <div className="img-fsbar"><FsFilterToggles value={fsf} onChange={setFsf} counts={fsCounts} /></div>}
        </header>
        {children.isLoading ? <SkeletonGroup className="ax-listskel">{Array.from({ length: 6 }, (_, i) => <div key={i} className="ax-skelrow"><Skeleton variant="rect" width={30} height={30} /><div className="ax-skelrow__lines"><Skeleton width="50%" /><Skeleton width="30%" /></div></div>)}</SkeletonGroup>
          : !items.length ? <div className="ax-main__empty">{allChildren?.length ? <EmptyState icon={<FolderOpen />} title="Hidden by filters" description={`All ${fmtNum(allChildren.length)} entries here are deleted or listed-only system files. Turn on “Show deleted” / “Show system files” to see them.`} /> : <EmptyState icon={<FolderOpen />} title="Empty" description="This folder or container has no members." />}</div> : (
            <><FsRowStyles items={items} /><ResultsTable items={items} total={items.length} selected={itemId} checked={checked} showPath={false} aria-label="Folder contents"
              onSelect={selectItem} onOpen={onOpen}
              onCheck={(id) => setChecked((c) => { const n = new Set(c); if (n.has(id)) n.delete(id); else n.add(id); return n; })}
              onContextMenu={(e, it) => itemMenu(e, it)} /></>
          )}
        {checked.size > 0 && (
          <div className="ax-bulkbar ui-surface-dark" role="toolbar" aria-label="Checked items">
            <span className="ax-bulkbar__n ui-tnum"><b>{fmtNum(checked.size)}</b> selected</span>
            <TagPicker itemIds={checkedIds} label="Tag" />
            <StarBulkButton cid={cid} itemIds={checkedIds} />
            <Button size="sm" variant="ghost" onClick={() => setChecked(new Set())}>Clear</Button>
          </div>
        )}
      </section>
      <aside className="ax-detail" aria-label="Item detail">
        <Splitter dir={-1} onStart={startDetail} onReset={resetDetail} className="ax-split ax-split--left" />
        <DetailPane itemId={itemId} onSelect={(id) => { qc.fetchQuery({ queryKey: qk.sub(cid, 'item', id), queryFn: () => api.item(cid, id) }).then((d) => pick(d.parent_id ?? nodeId!, id)); }}
          onOpenContainer={(id) => pick(id)}
          onFilter={(f, q) => nav(analyseHref(cid, { filters: f, q: q ?? '' }))}
          onClose={itemId ? () => setParams({ node: String(nodeId) }, { replace: true }) : undefined} />
      </aside>
    </div>
  );
}
