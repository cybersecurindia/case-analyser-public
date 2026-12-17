import { useCallback, useEffect, useMemo, useState } from 'react';
import { useQueries, useQuery } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, CopyMinus, LayoutGrid, List, Search, X, Layers, FolderOpen } from 'lucide-react';
import { api } from '../api/client';
import type { Facet, FacetKey, ItemSummary, SearchFilters, SearchResponse, SortField } from '../api/types';
import { fmtBytes, fmtNum } from '../lib/format';
import { qk, useCaseId, useLocalStorage } from '../lib/hooks';
import { cleanFilters, toggleIn, toSearchRequest, useAnalyseState } from '../lib/searchState';
import { groupColor } from '../lib/palette';
import { CategoryIcon } from '../components/CategoryIcon';
import ResultsTable, { columnsFor, ThumbGrid } from '../components/ResultsTable';
import DetailPane from '../components/DetailPane';
import QueryHelp from '../components/QueryHelp';
import TagPicker from '../components/TagPicker';
import ExportButton from '../components/ExportButton';
import { Empty, SkeletonRows } from '../components/ui';
import { useContextMenu, SEP } from '../components/Menu';
import { Splitter, usePaneSize } from '../components/Splitter';
import { useItemMenu } from '../examine/itemMenu';
import { usePublishSelection, usePublishStats } from '../examine/workbench';

const PAGE = 200;

// ---------------- left: category tree ----------------
function CategoryTree({ facetCounts, filters, onPick }: {
  facetCounts: Map<string, number> | null; filters: SearchFilters; onPick: (f: SearchFilters, additive: boolean) => void;
}) {
  const cid = useCaseId();
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'categories'), queryFn: () => api.categories(cid) });
  const [closed, setClosed] = useLocalStorage<string[]>('ca.closedGroups', []);
  const ctx = useContextMenu();
  const catMenu = (e: React.MouseEvent, f: SearchFilters, label: string, on: boolean) => ctx(e, [
    { label: <>Show only <b>{label}</b></>, onClick: () => onPick(f, false) },
    { label: on ? 'Already in filter' : 'Add to filter', shortcut: 'Ctrl+Click', disabled: on, onClick: () => onPick(f, true) },
    SEP,
    { label: 'Show all categories', onClick: () => onPick({ category: [], group: [] }, false) },
  ]);
  if (isLoading) return <SkeletonRows n={10} />;
  const cnt = (cat: string, base: number) => (facetCounts ? facetCounts.get(cat) ?? 0 : base);
  const noCat = !filters.category?.length && !filters.group?.length;
  const all = (data || []).reduce((s, g) => s + g.categories.reduce((a, c) => a + (c.category === 'Folder' ? 0 : cnt(c.category, c.count)), 0), 0);
  return (
    <div className="cat-tree">
      <div className={`cat-gh ${noCat ? 'active' : ''}`} onClick={() => onPick({ category: [], group: [] }, false)}>
        <Layers size={14} /> All items<span className="cnt">{fmtNum(all)}</span>
      </div>
      {(data || []).map((g) => {
        const isClosed = closed.includes(g.group);
        const gCount = g.categories.reduce((a, c) => a + cnt(c.category, c.count), 0);
        return (
          <div key={g.group} className="cat-group">
            <div className={`cat-gh ${filters.group?.includes(g.group) ? 'active' : ''}`}>
              <span onClick={() => setClosed(toggleIn(closed, g.group))} style={{ display: 'grid', placeItems: 'center' }}>{isClosed ? <ChevronRight size={13} /> : <ChevronDown size={13} />}</span>
              <span className="dot" style={{ background: groupColor(g.group) }} />
              <span className="grow" onClick={(e) => onPick({ group: [g.group], category: [] }, e.ctrlKey || e.metaKey)}
                onContextMenu={(e) => catMenu(e, { group: [g.group], category: [] }, g.group, !!filters.group?.includes(g.group))}>{g.group}</span>
              <span className="cnt">{fmtNum(gCount)}</span>
            </div>
            {!isClosed && g.categories.map((c) => {
              const n = cnt(c.category, c.count);
              return (
                <div key={c.category} className={`cat-row ${filters.category?.includes(c.category) ? 'active' : ''} ${n ? '' : 'zero'}`}
                  title={`${c.category} · ${fmtBytes(c.bytes)}  (Ctrl-click to add)`} onClick={(e) => onPick({ category: [c.category], group: [] }, e.ctrlKey || e.metaKey)}
                  onContextMenu={(e) => catMenu(e, { category: [c.category], group: [] }, c.category, !!filters.category?.includes(c.category))}>
                  <CategoryIcon category={c.category} size={13} boxed={false} />
                  <span className="ellipsis">{c.category}</span>
                  <span className="cnt">{fmtNum(n)}</span>
                </div>
              );
            })}
          </div>
        );
      })}
    </div>
  );
}

// ---------------- left: facets ----------------
const FACETS: { key: FacetKey; label: string }[] = [
  { key: 'custodian', label: 'Custodian' }, { key: 'ext', label: 'Extension' }, { key: 'status', label: 'Status' },
  { key: 'tag', label: 'Tags' }, { key: 'year', label: 'Year' }, { key: 'entity_type', label: 'Contains entity' }, { key: 'size_band', label: 'Size' },
];
function parseBand(v: string): [number | undefined, number | undefined] {
  const m = v.match(/^(\d*)\s*[-–]\s*(\d*)$/);
  if (!m) return [undefined, undefined];
  return [m[1] ? Number(m[1]) : undefined, m[2] ? Number(m[2]) : undefined];
}
function facetChecked(key: FacetKey, v: string, f: SearchFilters): boolean {
  switch (key) {
    case 'tag': return !!f.tag?.includes(Number(v));
    case 'year': return f.date_from === `${v}-01-01` && f.date_to === `${v}-12-31`;
    case 'size_band': { const [a, b] = parseBand(v); return (a !== undefined || b !== undefined) ? f.size_min === a && f.size_max === b : !!f.size_band?.includes(v); }
    default: return !!((f as Record<string, unknown>)[key] as string[] | undefined)?.includes(v);
  }
}
function facetToggle(key: FacetKey, v: string, f: SearchFilters): SearchFilters {
  const on = facetChecked(key, v, f);
  switch (key) {
    case 'tag': return { ...f, tag: toggleIn(f.tag, Number(v)) };
    case 'year': return on ? { ...f, date_from: undefined, date_to: undefined } : { ...f, date_from: `${v}-01-01`, date_to: `${v}-12-31` };
    case 'size_band': {
      const [a, b] = parseBand(v);
      if (a === undefined && b === undefined) return { ...f, size_band: toggleIn(f.size_band, v) };
      return on ? { ...f, size_min: undefined, size_max: undefined } : { ...f, size_min: a, size_max: b };
    }
    default: return { ...f, [key]: toggleIn((f as Record<string, unknown>)[key] as string[] | undefined, v) };
  }
}
function FacetPanel({ k, label, facets, filters, onChange }: { k: FacetKey; label: string; facets: Facet[]; filters: SearchFilters; onChange: (f: SearchFilters) => void }) {
  const [open, setOpen] = useLocalStorage(`ca.facet.${k}`, k !== 'entity_type' && k !== 'size_band');
  const [more, setMore] = useState(false);
  if (!facets.length) return null;
  const shown = more ? facets : facets.slice(0, 8);
  return (
    <div className="facet">
      <div className="facet-h" onClick={() => setOpen(!open)}>{open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}{label}<span className="cnt">{facets.length}</span></div>
      {open && (
        <>
          {shown.map((f) => (
            <label key={f.value} className="facet-row">
              <input type="checkbox" checked={facetChecked(k, f.value, filters)} onChange={() => onChange(facetToggle(k, f.value, filters))} />
              <span className="lb">{f.label ?? (f.value || '(none)')}</span>
              <span className="cnt">{fmtNum(f.count)}</span>
            </label>
          ))}
          {facets.length > 8 && <button className="btn ghost sm" style={{ marginLeft: 22 }} onClick={() => setMore(!more)}>{more ? 'Show less' : `Show all ${facets.length}`}</button>}
        </>
      )}
    </div>
  );
}

// ---------------- filter chips ----------------
function useChipLabels(cid: string, f: SearchFilters) {
  const tags = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid), enabled: !!f.tag?.length });
  const lists = useQuery({ queryKey: qk.sub(cid, 'keyword-lists'), queryFn: () => api.keywordLists(cid), enabled: !!(f.keyword?.length || f.keyword_list?.length) });
  const parent = useQuery({ queryKey: qk.sub(cid, 'item', f.parent_id), queryFn: () => api.item(cid, f.parent_id!), enabled: f.parent_id !== undefined });
  const ents = useQueries({ queries: (f.entity || []).map((id) => ({ queryKey: qk.sub(cid, 'entity', id), queryFn: () => api.entity(cid, id), staleTime: Infinity })) });
  return {
    tag: (id: number) => tags.data?.find((t) => t.id === id)?.name ?? `#${id}`,
    keyword: (id: number) => lists.data?.flatMap((l) => l.terms).find((t) => t.id === id)?.term ?? `#${id}`,
    list: (id: number) => lists.data?.find((l) => l.id === id)?.name ?? `#${id}`,
    parent: parent.data?.name ?? `#${f.parent_id}`,
    entity: (id: number) => ents.find((e) => e.data?.entity.id === id)?.data?.entity.display ?? `#${id}`,
  };
}
interface Chip { key: string; k: string; v: string; remove: SearchFilters }
function buildChips(f: SearchFilters, L: ReturnType<typeof useChipLabels>): Chip[] {
  const chips: Chip[] = [];
  const arr = <T,>(key: keyof SearchFilters, label: string, fmt: (v: T) => string = (v) => String(v)) => {
    const vals = (f[key] as T[] | undefined) || [];
    vals.forEach((v) => chips.push({ key: `${key}:${v}`, k: label, v: fmt(v), remove: { ...f, [key]: vals.filter((x) => x !== v) } }));
  };
  arr<string>('group', 'Group'); arr<string>('category', 'Category'); arr<string>('ext', 'Ext'); arr<string>('custodian', 'Custodian');
  arr<string>('status', 'Status'); arr<number>('tag', 'Tag', L.tag); arr<number>('entity', 'Entity', L.entity); arr<string>('entity_type', 'Has entity');
  arr<number>('keyword', 'Keyword', L.keyword); arr<number>('keyword_list', 'Keyword list', L.list); arr<string>('from', 'From'); arr<string>('to', 'To');
  arr<number>('evidence', 'Evidence'); arr<string>('mime', 'MIME'); arr<string>('size_band', 'Size'); arr<string>('year', 'Year');
  if (f.ids?.length) chips.push({ key: 'ids', k: 'Items', v: `${f.ids.length} selected`, remove: { ...f, ids: undefined } });
  if (f.date_from || f.date_to) chips.push({ key: 'date', k: f.date_field && f.date_field !== 'doc_time' ? f.date_field : 'Date', v: `${f.date_from?.slice(0, 16) || '…'} → ${f.date_to?.slice(0, 16) || '…'}`, remove: { ...f, date_from: undefined, date_to: undefined, date_field: undefined } });
  if (f.size_min !== undefined || f.size_max !== undefined) chips.push({ key: 'size', k: 'Size', v: `${f.size_min !== undefined ? fmtBytes(f.size_min) : '0'} – ${f.size_max !== undefined ? fmtBytes(f.size_max) : '∞'}`, remove: { ...f, size_min: undefined, size_max: undefined } });
  if (f.parent_id !== undefined) chips.push({ key: 'parent', k: 'In', v: L.parent, remove: { ...f, parent_id: undefined } });
  if (f.family_id !== undefined) chips.push({ key: 'family', k: 'Family of', v: `#${f.family_id}`, remove: { ...f, family_id: undefined } });
  if (f.thread_id !== undefined) chips.push({ key: 'thread', k: 'Thread', v: `#${f.thread_id}`, remove: { ...f, thread_id: undefined } });
  if (f.near_dup_group !== undefined) chips.push({ key: 'ndg', k: 'Near-dup group', v: `#${f.near_dup_group}`, remove: { ...f, near_dup_group: undefined } });
  if (f.in_archive !== undefined) chips.push({ key: 'arch', k: 'In archive', v: f.in_archive ? 'yes' : 'no', remove: { ...f, in_archive: undefined } });
  if (f.has_text !== undefined) chips.push({ key: 'txt', k: 'Has text', v: f.has_text ? 'yes' : 'no', remove: { ...f, has_text: undefined } });
  if (f.ext_mismatch) chips.push({ key: 'mm', k: 'Extension', v: 'mismatch', remove: { ...f, ext_mismatch: undefined } });
  if (f.hide_duplicates) chips.push({ key: 'dup', k: 'Duplicates', v: 'hidden', remove: { ...f, hide_duplicates: undefined } });
  return chips;
}

// ---------------- page ----------------
export default function Analyse() {
  const cid = useCaseId();
  const [st, update] = useAnalyseState();
  const [qText, setQText] = useState(st.q);
  useEffect(() => setQText(st.q), [st.q]);
  const [checked, setChecked] = useState<Set<number>>(new Set());
  const [lastCheck, setLastCheck] = useState<number | null>(null);
  const [leftW, startLeft, resetLeft] = usePaneSize('ca.leftW', 252, 180, 460);
  const [detailW, startDetail, resetDetail] = usePaneSize('ca.detailW', 540, 340, 1000);
  const filtersKey = JSON.stringify(cleanFilters(st.filters));
  const reqKey = `${st.q}|${filtersKey}|${st.sort?.field}:${st.sort?.dir}`;

  // which pages are needed (random access for the virtual table)
  const [pages, setPages] = useState<number[]>([1]);
  useEffect(() => { setPages([1]); setChecked(new Set()); }, [reqKey]);
  const results = useQueries({
    queries: pages.map((p) => ({
      queryKey: qk.sub(cid, 'search', reqKey, p),
      queryFn: ({ signal }: { signal: AbortSignal }) => api.search(cid, toSearchRequest(st, p, PAGE, p === 1), signal),
      placeholderData: p === 1 ? (prev: SearchResponse | undefined) => prev : undefined,
      staleTime: 60_000,
    })),
  });
  const first = results[0]?.data as SearchResponse | undefined;
  const firstLoading = results[0]?.isLoading;
  const firstFetching = results[0]?.isFetching;
  const total = first?.total ?? 0;
  const items = useMemo(() => {
    const arr: (ItemSummary | undefined)[] = new Array(Math.min(total, 1_000_000));
    results.forEach((r, i) => {
      const d = r.data as SearchResponse | undefined;
      if (!d || d.total !== total) return;
      const base = (pages[i] - 1) * PAGE;
      d.items.forEach((it, j) => { if (base + j < arr.length) arr[base + j] = it; });
    });
    return arr;
  }, [results, pages, total]);
  const onNeedRange = useCallback((s: number, e: number) => {
    const need: number[] = [];
    for (let p = Math.floor(s / PAGE) + 1; p <= Math.floor(e / PAGE) + 1; p++) need.push(p);
    setPages((cur) => (need.every((p) => cur.includes(p)) ? cur : [...new Set([...cur, ...need])].sort((a, b) => a - b)));
  }, []);

  const singleCat = st.filters.category?.length === 1 ? st.filters.category[0] : null;
  const hasHits = !!(st.filters.keyword?.length || st.filters.keyword_list?.length);
  const columns = useMemo(() => columnsFor(singleCat, hasHits, !!st.q), [singleCat, hasHits, st.q]);
  const isPictures = singleCat === 'Picture';
  const view = st.view === 'grid' ? 'grid' : 'table';

  const facetCounts = useMemo(() => {
    const active = st.q || Object.keys(cleanFilters({ ...st.filters, category: undefined, group: undefined })).length;
    if (!active || !first?.facets?.category) return null;
    return new Map(first.facets.category.map((f) => [f.value, f.count]));
  }, [first, st.q, st.filters]);

  const setFilters = (f: SearchFilters) => update({ filters: cleanFilters(f) });
  const applyFilter = (f: SearchFilters, q?: string) => update({ filters: cleanFilters(f), q: q ?? '' });
  const L = useChipLabels(cid, st.filters);
  const chips = buildChips(st.filters, L);

  const select = (id: number) => update({ item: id }, { replace: true });
  const openContainer = (id: number) => update({ filters: { parent_id: id }, q: '', item: null });
  const onOpen = (it: ItemSummary) => { if (it.is_container || it.is_dir) openContainer(it.id); };
  const onSort = (field: SortField) => update({ sort: { field, dir: st.sort?.field === field && st.sort.dir === 'desc' ? 'asc' : 'desc' } }, { replace: true });

  // keyboard navigation
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.defaultPrevented || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable || e.altKey) return;
      if (t.closest('.cm, .modal, .menubar') || document.querySelector('.cm, .modal')) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a' && !e.shiftKey) {
        e.preventDefault();
        setChecked(new Set(items.filter(Boolean).map((i) => i!.id)));
        return;
      }
      if (e.ctrlKey || e.metaKey) return;
      const idx = items.findIndex((i) => i?.id === st.item);
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'j' || e.key === 'k') {
        e.preventDefault();
        const dn = e.key === 'ArrowDown' || e.key === 'j';
        const next = idx < 0 ? 0 : Math.max(0, Math.min(total - 1, idx + (dn ? 1 : -1)));
        const it = items[next];
        if (it) select(it.id);
      } else if (e.key === 'Enter' && idx >= 0 && items[idx]) {
        onOpen(items[idx]!);
      } else if (e.key === ' ' && idx >= 0 && items[idx]) {
        e.preventDefault();
        const id = items[idx]!.id;
        setChecked((c) => { const n = new Set(c); if (n.has(id)) n.delete(id); else n.add(id); return n; });
      } else if (e.key === 'Escape') {
        setChecked(new Set());
      }
    };
    window.addEventListener('keydown', h);
    return () => window.removeEventListener('keydown', h);
  });

  const onCheck = (id: number, shift: boolean) => {
    setChecked((c) => {
      const n = new Set(c);
      if (shift && lastCheck != null) {
        const a = items.findIndex((i) => i?.id === lastCheck); const b = items.findIndex((i) => i?.id === id);
        if (a >= 0 && b >= 0) { for (let i = Math.min(a, b); i <= Math.max(a, b); i++) if (items[i]) n.add(items[i]!.id); return n; }
      }
      if (n.has(id)) n.delete(id); else n.add(id);
      return n;
    });
    setLastCheck(id);
  };
  // publish selection + counts for the menu bar, accelerators (Ctrl+T / Ctrl+E) and the status bar
  const checkedIds = useMemo(() => [...checked], [checked]);
  usePublishSelection(checkedIds, st.item);
  usePublishStats({ results: first ? total : null, filters: chips.length + (st.q ? 1 : 0), search: toSearchRequest(st, 1, 1000, false), label: 'results' });
  const itemMenu = useItemMenu({
    onOpen: (id) => select(id),
    onBrowse: (c, s) => update({ filters: { parent_id: c }, q: '', item: s ?? null }),
    onFilter: (f) => setFilters({ ...st.filters, ...f }),
  });

  const sortLabel = st.sort ? `${st.sort.field} ${st.sort.dir}` : st.q ? 'relevance' : 'date desc';
  return (
    <div className="three" style={{ gridTemplateColumns: `${leftW}px minmax(360px, 1fr) ${detailW}px` }}>
      <aside className="pane pane-left" aria-label="Categories and facets">
        <Splitter dir={1} onStart={startLeft} onReset={resetLeft} className="right" />
        <CategoryTree facetCounts={facetCounts} filters={st.filters}
          onPick={(f, add) => setFilters(add ? { ...st.filters, category: [...new Set([...(st.filters.category || []), ...(f.category || [])])], group: [...new Set([...(st.filters.group || []), ...(f.group || [])])] } : { ...st.filters, ...f })} />
        {FACETS.map((fc) => <FacetPanel key={fc.key} k={fc.key} label={fc.label} facets={first?.facets?.[fc.key] || []} filters={st.filters} onChange={setFilters} />)}
      </aside>

      <section className="pane" aria-label="Results">
        <div className="qbar">
          <form className="qrow" onSubmit={(e) => { e.preventDefault(); update({ q: qText.trim() }); }}>
            <div className="qinput">
              <Search size={15} className="lead" />
              <input data-search-focus className="input" value={qText} onChange={(e) => setQText(e.target.value)} placeholder='Keyword search…  "bank transfer"  transf*  from:alice@x.test  ext:pdf  after:2024-01-01' aria-label="Search query" />
            </div>
            <QueryHelp onInsert={(s) => setQText((x) => (x ? x + ' ' : '') + s)} />
            <button className="btn primary" type="submit">Search</button>
          </form>
          {(chips.length > 0 || st.q) && (
            <div className="chips">
              {st.q && <span className="chip"><span className="k">Query</span><span className="mono">{st.q}</span><button aria-label="Clear query" onClick={() => update({ q: '' })}><X size={12} /></button></span>}
              {chips.map((c) => <span key={c.key} className="chip"><span className="k">{c.k}</span>{c.v}<button aria-label={`Remove ${c.k} filter`} onClick={() => setFilters(c.remove)}><X size={12} /></button></span>)}
              <button className="btn ghost sm" onClick={() => update({ q: '', filters: {} })}>Clear all</button>
            </div>
          )}
        </div>
        {first?.query_error && <div className="qerror" style={{ marginTop: 8 }}><b>Query error:</b> {first.query_error}</div>}
        <div className="resbar">
          {checked.size > 0 ? (
            <>
              <b style={{ color: 'var(--text)' }}>{fmtNum(checked.size)} selected</b>
              <TagPicker itemIds={[...checked]} label="Tag selected" />
              <ExportButton label="Export selected" request={() => ({ item_ids: [...checked], include_natives: true, include_family: false, format: 'zip' })} />
              <button className="btn sm ghost" onClick={() => setChecked(new Set())}>Clear</button>
            </>
          ) : (
            <>
              <span><b style={{ color: 'var(--text)' }}>{firstLoading ? '…' : fmtNum(total)}</b> items{first ? <span className="faint"> · {first.took_ms} ms</span> : null}</span>
              {firstFetching && !firstLoading && <span className="faint">updating…</span>}
              <span className="faint">· sorted by {sortLabel}</span>
            </>
          )}
          <div style={{ flex: 1 }} />
          {st.filters.parent_id !== undefined && <span className="badge info"><FolderOpen size={11} /> browsing container</span>}
          <button className={`btn sm ${st.filters.hide_duplicates ? 'primary' : ''}`} onClick={() => setFilters({ ...st.filters, hide_duplicates: !st.filters.hide_duplicates })} title="Hide exact duplicates"><CopyMinus size={13} /> Dedup</button>
          {total > 0 && checked.size === 0 && <ExportButton label="Export all" request={() => ({ search: toSearchRequest(st, 1, 1000, false), include_natives: true, include_family: true, format: 'zip' })} />}
          <div className="seg">
            <button className={view === 'table' ? 'on' : ''} onClick={() => update({ view: 'table' }, { replace: true })} title="Table"><List size={13} /></button>
            <button className={view === 'grid' ? 'on' : ''} onClick={() => update({ view: 'grid' }, { replace: true })} title="Thumbnail grid"><LayoutGrid size={13} /></button>
          </div>
        </div>
        {firstLoading ? <SkeletonRows n={16} /> : total === 0 ? (
          <Empty icon={<Search size={22} />} title={first?.query_error ? 'Fix the query to see results' : 'No items match'}>
            {st.q || chips.length ? 'Try removing a filter or broadening the query. Use OR between alternatives and * for prefixes.' : 'This case has no indexed items yet. Add evidence to get started.'}
          </Empty>
        ) : view === 'grid' || (isPictures && st.view === 'grid') ? (
          <ThumbGrid cid={cid} items={items} selected={st.item} onSelect={(id) => select(id)} onOpen={onOpen} onContextMenu={(e, it) => itemMenu(e, it)}
            onNeedMore={() => onNeedRange(0, Math.min(total - 1, pages.length * PAGE + 1))} />
        ) : (
          <ResultsTable items={items} total={total} columns={columns} columnsKey={singleCat === 'Email' ? 'email' : 'default'} selected={st.item}
            checked={checked} onSelect={(id) => select(id)} onOpen={onOpen} onCheck={onCheck}
            onCheckAll={(all) => setChecked(all ? new Set(items.filter(Boolean).map((i) => i!.id)) : new Set())}
            sort={st.sort ?? (st.q ? { field: 'score', dir: 'desc' } : { field: 'doc_time', dir: 'desc' })} onSort={onSort} onNeedRange={onNeedRange}
            onContextMenu={(e, it) => itemMenu(e, it)} />
        )}
      </section>

      <aside className="pane pane-right" aria-label="Item detail">
        <Splitter dir={-1} onStart={startDetail} onReset={resetDetail} className="left" />
        <DetailPane itemId={st.item} q={st.q} onSelect={select} onOpenContainer={openContainer} onFilter={applyFilter} />
      </aside>
    </div>
  );
}
