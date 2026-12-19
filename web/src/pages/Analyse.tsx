import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueries, useQuery } from '@tanstack/react-query';
import {
  Archive, AtSign, Check, ChevronDown, Sparkles, FileText, FolderOpen, Globe, Image, LayoutGrid, Layers, List, MessagesSquare, SearchX, Shapes, TriangleAlert, Users,
} from 'lucide-react';
import { api } from '../api/client';
import type { Facet, FacetKey, ItemSummary, SearchFilters, SearchResponse, SortField } from '../api/types';
import { fmtBytes, fmtNum } from '../lib/format';
import { qk, useCaseId, useLocalStorage } from '../lib/hooks';
import { cleanFilters, toggleIn, toSearchRequest, useAnalyseState } from '../lib/searchState';
import { Badge, Button, Checkbox, Chip, EmptyState, NavTree, PillSelect, PillTabs, SearchField, Skeleton, SkeletonGroup, cx } from '../ui';
import type { NavItem, NavSection } from '../ui';
import { CategoryIcon } from '../components/CategoryIcon';
import ResultsTable, { ThumbGrid } from '../components/ResultsTable';
import DetailPane from '../components/DetailPane';
import QueryHelp from '../components/QueryHelp';
import FuzzyExpansions, { hasFuzzySyntax, highlightQuery, withFuzzy } from '../components/FuzzyExpansions';
import type { FuzzyResponse } from '../components/FuzzyExpansions';
import { FS_FACETS, isFsFacet, fsFacetChecked, fsFacetToggle } from '../features/images/fsflags';
import { DEL_LABEL, RefineSelection, SIG_LABEL, type DelStatus, type SigStatus } from '../features/images/recovery';
import TagPicker from '../components/TagPicker';
import { TaggedRecordsLink } from '../features/artifacttags';
import { ReviewShortcuts } from '../features/tagkeys';
import ExportButton from '../components/ExportButton';
import { AnalyseExportMenu, CheckedExportTools } from '../features/exports';
import { AnalyseBulkTagMenu } from '../features/bulktag';
import { SavedSearchMenu } from '../features/savedsearch';
import { StarBulkButton } from '../features/keyevidence';
import { Star } from 'lucide-react';
import { useContextMenu, SEP } from '../components/Menu';
import type { MenuItem } from '../components/Menu';
import { toast } from '../components/ui';
import { EmailPartyFacets, EmailSortHeader, addressLabel, hasPartyFilter, rememberAddressLabels } from './EmailParties';
import { Splitter, usePaneSize } from '../components/Splitter';
import { useItemMenu } from '../examine/itemMenu';
import { usePublishSelection, usePublishStats } from '../examine/workbench';
import { DataExportButton, searchLabel } from '../features/dataexport';
import './ExaminerLists.css';

const PAGE = 200;

const GROUP_ICON: Record<string, JSX.Element> = {
  Communication: <MessagesSquare />, Documents: <FileText />, Media: <Image />, 'Web & Data': <Globe />, Containers: <Archive />, Other: <Shapes />,
};

/** True while a modal surface owns the keyboard (legacy + v2 dialogs, menus, popovers). */
export const overlayOpen = () => !!document.querySelector('.cm, .modal, [role="dialog"][aria-modal="true"], .ui-popover');

// ---------------- left: category tree ----------------
function CategoryTree({ facetCounts, filters, onPick }: {
  facetCounts: Map<string, number> | null; filters: SearchFilters; onPick: (f: SearchFilters, additive: boolean) => void;
}) {
  const cid = useCaseId();
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'categories'), queryFn: () => api.categories(cid) });
  const [closed, setClosed] = useLocalStorage<string[]>('ca.closedGroups', []);
  const additive = useRef(false);
  const ctx = useContextMenu();
  if (isLoading) return <SkeletonGroup className="ax-side__skel">{Array.from({ length: 9 }, (_, i) => <Skeleton key={i} width={`${50 + ((i * 19) % 40)}%`} />)}</SkeletonGroup>;
  const groups = data || [];
  const cnt = (cat: string, base: number) => (facetCounts ? facetCounts.get(cat) ?? 0 : base);
  const cats = filters.category || [];
  const grps = filters.group || [];
  const noCat = !cats.length && !grps.length;
  const all = groups.reduce((s, g) => s + g.categories.reduce((a, c) => a + (c.category === 'Folder' ? 0 : cnt(c.category, c.count)), 0), 0);
  const filterFor = (id: string): { f: SearchFilters; label: string; on: boolean } | null => {
    if (id.startsWith('g:')) { const g = id.slice(2); return { f: { group: [g], category: [] }, label: g, on: grps.includes(g) }; }
    if (id.startsWith('c:')) { const c = id.slice(2); return { f: { category: [c], group: [] }, label: c, on: cats.includes(c) }; }
    return null;
  };
  const mark = (on: boolean) => (on && !noCat && cats.length + grps.length > 1 ? <span className="ax-nav-on" aria-label="in filter"><Check size={12} /></span> : null);
  const sections: NavSection[] = [
    { id: 'all', items: [{ id: 'all', label: 'All items', icon: <Layers />, count: fmtNum(all) }] },
    {
      id: 'cats', label: 'Categories',
      items: groups.map<NavItem>((g) => {
        const gCount = g.categories.reduce((a, c) => a + cnt(c.category, c.count), 0);
        return {
          id: `g:${g.group}`,
          label: <span className={cx('ax-navlbl', !gCount && 'is-zero')}>{g.group}{mark(grps.includes(g.group))}</span>,
          icon: GROUP_ICON[g.group] ?? <Shapes />,
          count: fmtNum(gCount),
          children: g.categories.map<NavItem>((c) => {
            const n = cnt(c.category, c.count);
            return {
              id: `c:${c.category}`,
              label: <span className={cx('ax-navlbl', !n && 'is-zero')} title={`${c.category} · ${fmtBytes(c.bytes)} (Ctrl+click to add to the filter)`}>{c.category}{mark(cats.includes(c.category))}</span>,
              icon: <CategoryIcon category={c.category} size={16} boxed={false} />,
              count: fmtNum(n),
            };
          }),
        };
      }),
    },
  ];
  const value = noCat ? 'all' : cats.length === 1 && !grps.length ? `c:${cats[0]}` : grps.length === 1 && !cats.length ? `g:${grps[0]}` : cats.length ? `c:${cats[0]}` : `g:${grps[0]}`;
  const expanded = groups.map((g) => `g:${g.group}`).filter((id) => !closed.includes(id.slice(2)));
  const select = (id: string) => {
    const add = additive.current;
    additive.current = false;
    if (id === 'all') { onPick({ category: [], group: [] }, false); return; }
    const t = filterFor(id);
    if (t) onPick(t.f, add);
  };
  return (
    <div className="cat-tree ax-cattree"
      onClickCapture={(e) => { additive.current = e.ctrlKey || e.metaKey; }}
      onKeyDownCapture={(e) => { additive.current = e.ctrlKey || e.metaKey; }}
      onContextMenu={(e) => {
        const id = (e.target as HTMLElement).closest<HTMLElement>('[data-nav-id]')?.dataset.navId;
        if (!id) return;
        if (id === 'all') { ctx(e, [{ label: 'Show all categories', onClick: () => onPick({ category: [], group: [] }, false) }]); return; }
        const t = filterFor(id);
        if (!t) return;
        ctx(e, [
          { label: <>Show only <b>{t.label}</b></>, onClick: () => onPick(t.f, false) },
          { label: t.on ? 'Already in filter' : 'Add to filter', shortcut: 'Ctrl+Click', disabled: t.on, onClick: () => onPick(t.f, true) },
          SEP,
          { label: 'Show all categories', onClick: () => onPick({ category: [], group: [] }, false) },
        ]);
      }}>
      <NavTree aria-label="Categories" sections={sections} value={value} onSelect={select} expanded={expanded}
        onExpandedChange={(ids) => setClosed(groups.map((g) => g.group).filter((g) => !ids.includes(`g:${g}`)))} />
    </div>
  );
}

// ---------------- left: facets ----------------
const FACETS: { key: FacetKey; label: string }[] = [
  { key: 'custodian', label: 'Custodian' }, { key: 'ext', label: 'Extension' }, { key: 'status', label: 'Status' },
  { key: 'tag', label: 'Tags' }, { key: 'year', label: 'Year' }, { key: 'entity_type', label: 'Contains entity' }, { key: 'size_band', label: 'Size' },
  ...FS_FACETS,
  { key: 'sig_status', label: 'Signature' }, { key: 'deleted_status', label: 'Deleted-file status' },
];
function parseBand(v: string): [number | undefined, number | undefined] {
  const m = v.match(/^(\d*)\s*[-–]\s*(\d*)$/);
  if (!m) return [undefined, undefined];
  return [m[1] ? Number(m[1]) : undefined, m[2] ? Number(m[2]) : undefined];
}
function facetChecked(key: FacetKey, v: string, f: SearchFilters): boolean {
  if (isFsFacet(key)) return fsFacetChecked(key, v, f);
  switch (key) {
    case 'tag': return !!f.tag?.includes(Number(v));
    case 'year': return f.date_from === `${v}-01-01` && f.date_to === `${v}-12-31`;
    case 'size_band': { const [a, b] = parseBand(v); return (a !== undefined || b !== undefined) ? f.size_min === a && f.size_max === b : !!f.size_band?.includes(v); }
    default: return !!((f as Record<string, unknown>)[key] as string[] | undefined)?.includes(v);
  }
}
function facetToggle(key: FacetKey, v: string, f: SearchFilters): SearchFilters {
  if (isFsFacet(key)) return fsFacetToggle(key, v, f);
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
const STATUS_LABEL: Record<string, string> = { ok: 'OK', corrupt: 'Damaged', encrypted: 'Encrypted', limit: 'Limit reached', unsupported: 'Unsupported', error: 'Error' };
/** Under the item-level tag facet: link to records (chat messages, calls …) tagged individually (features/artifacttags). */
function TagFacetRecords() { return <TaggedRecordsLink cid={useCaseId()} />; }
function FacetPanel({ k, label, facets, filters, onChange }: { k: FacetKey; label: string; facets: Facet[]; filters: SearchFilters; onChange: (f: SearchFilters) => void }) {
  const [open, setOpen] = useLocalStorage(`ca.facet.${k}`, k !== 'entity_type' && k !== 'size_band');
  const [more, setMore] = useState(false);
  if (!facets.length) return null;
  const shown = more ? facets : facets.slice(0, 8);
  const active = facets.filter((f) => facetChecked(k, f.value, filters)).length;
  return (
    <section className="facet ax-facet">
      <button type="button" className="ax-facet__h" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="ui-micro">{label}</span>
        {active > 0 && <Badge tone="dark" variant="solid" size="sm" shape="pill" caps={false}>{active}</Badge>}
        <span className="ax-facet__n ui-tnum">{facets.length}</span>
        <ChevronDown size={15} className={cx('ax-facet__chev', open && 'is-open')} aria-hidden />
      </button>
      {open && (
        <div className="ax-facet__pills" role="group" aria-label={label}>
          {shown.map((f) => {
            const on = facetChecked(k, f.value, filters);
            const text = k === 'status' ? STATUS_LABEL[f.value] ?? f.value : f.label ?? (f.value || '(none)');
            return (
              <Chip key={f.value} tone="outline" size="sm" selected={on} onClick={() => onChange(facetToggle(k, f.value, filters))}
                icon={on ? <Check /> : undefined} role="checkbox" aria-checked={on} title={`${text}: ${fmtNum(f.count)} items`}>
                {text}<span className="ax-pill-n ui-tnum">{fmtNum(f.count)}</span>
              </Chip>
            );
          })}
          {facets.length > 8 && <Button size="sm" variant="ghost" onClick={() => setMore(!more)}>{more ? 'Show less' : `Show all ${facets.length}`}</Button>}
        </div>
      )}
      {open && k === 'tag' && <TagFacetRecords />}
    </section>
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
interface FilterChip { key: string; k: string; v: string; remove: SearchFilters }
function buildChips(f: SearchFilters, L: ReturnType<typeof useChipLabels>): FilterChip[] {
  const chips: FilterChip[] = [];
  const arr = <T,>(key: keyof SearchFilters, label: string, fmt: (v: T) => string = (v) => String(v)) => {
    const vals = (f[key] as T[] | undefined) || [];
    vals.forEach((v) => chips.push({ key: `${key}:${v}`, k: label, v: fmt(v), remove: { ...f, [key]: vals.filter((x) => x !== v) } }));
  };
  arr<string>('group', 'Group'); arr<string>('category', 'Category'); arr<string>('ext', 'Ext'); arr<string>('custodian', 'Custodian');
  arr<string>('status', 'Status', (v) => STATUS_LABEL[v] ?? v); arr<number>('tag', 'Tag', L.tag); arr<number>('entity', 'Entity', L.entity); arr<string>('entity_type', 'Has entity');
  arr<number>('keyword', 'Keyword', L.keyword); arr<number>('keyword_list', 'Keyword list', L.list);
  arr<string>('from', 'From', addressLabel); arr<string>('to', 'To', addressLabel); arr<string>('participant', 'Participant', addressLabel);
  if (f.recipient_fields?.length && f.recipient_fields.length < 3) chips.push({ key: 'rf', k: 'Recipients in', v: f.recipient_fields.map((x) => x[0].toUpperCase() + x.slice(1)).join(', '), remove: { ...f, recipient_fields: undefined } });
  if (f.to_mode === 'all') chips.push({ key: 'tomode', k: 'Recipients', v: 'all of them', remove: { ...f, to_mode: undefined } });
  if (f.merge_identities) chips.push({ key: 'merge', k: 'Same person', v: 'other addresses included', remove: { ...f, merge_identities: undefined } });
  arr<number>('evidence', 'Evidence'); arr<string>('mime', 'MIME'); arr<string>('size_band', 'Size'); arr<string>('year', 'Year');
  if (f.ids?.length) chips.push({ key: 'ids', k: 'Items', v: `${f.ids.length} selected`, remove: { ...f, ids: undefined } });
  if (f.date_from || f.date_to) chips.push({ key: 'date', k: f.date_field && f.date_field !== 'doc_time' ? f.date_field : 'Date', v: `${f.date_from?.slice(0, 16) || '…'} → ${f.date_to?.slice(0, 16) || '…'}`, remove: { ...f, date_from: undefined, date_to: undefined, date_field: undefined } });
  if (f.size_min !== undefined || f.size_max !== undefined) chips.push({ key: 'size', k: 'Size', v: `${f.size_min !== undefined ? fmtBytes(f.size_min) : '0'} – ${f.size_max !== undefined ? fmtBytes(f.size_max) : '∞'}`, remove: { ...f, size_min: undefined, size_max: undefined } });
  if (f.parent_id !== undefined) chips.push({ key: 'parent', k: 'In', v: L.parent, remove: { ...f, parent_id: undefined } });
  if (f.family_id !== undefined) chips.push({ key: 'family', k: 'Family of', v: `#${f.family_id}`, remove: { ...f, family_id: undefined } });
  if (f.thread_id !== undefined) chips.push({ key: 'thread', k: 'Thread', v: `#${f.thread_id}`, remove: { ...f, thread_id: undefined } });
  if (f.person?.length) chips.push({ key: 'person', k: 'Person', v: f.person.map((x) => `#${x}`).join(', '), remove: { ...f, person: undefined } });
  if (f.near_dup_group !== undefined) chips.push({ key: 'ndg', k: 'Near-dup group', v: `#${f.near_dup_group}`, remove: { ...f, near_dup_group: undefined } });
  if (f.in_archive !== undefined) chips.push({ key: 'arch', k: 'In archive', v: f.in_archive ? 'yes' : 'no', remove: { ...f, in_archive: undefined } });
  if (f.has_text !== undefined) chips.push({ key: 'txt', k: 'Has text', v: f.has_text ? 'yes' : 'no', remove: { ...f, has_text: undefined } });
  if (f.ext_mismatch) chips.push({ key: 'mm', k: 'Extension', v: 'mismatch', remove: { ...f, ext_mismatch: undefined } });
  arr<string>('sig_status', 'Signature', (v) => SIG_LABEL[v as SigStatus] ?? v); arr<string>('deleted_status', 'Deleted', (v) => DEL_LABEL[v as DelStatus] ?? v);
  if (f.metacarved !== undefined) chips.push({ key: 'mc', k: 'Metadata carving', v: f.metacarved ? 'recovered only' : 'hidden', remove: { ...f, metacarved: undefined } });
  if (f.deleted !== undefined) chips.push({ key: 'del', k: 'Deleted', v: f.deleted ? 'only deleted' : 'hidden', remove: { ...f, deleted: undefined } });
  if (f.listed_only !== undefined) chips.push({ key: 'listed', k: 'Listed only', v: f.listed_only ? 'only listed' : 'hidden', remove: { ...f, listed_only: undefined } });
  if (f.key_evidence) chips.push({ key: 'ke', k: 'Key evidence', v: 'starred only', remove: { ...f, key_evidence: undefined } });
  if (f.hide_duplicates) chips.push({ key: 'dup', k: 'Duplicates', v: 'hidden', remove: { ...f, hide_duplicates: undefined } });
  return chips;
}

// ---------------- sort ----------------
const SORT_LABEL: Record<string, string> = {
  'from:asc': 'Sender A–Z', 'from:desc': 'Sender Z–A', 'to:asc': 'Recipient A–Z', 'to:desc': 'Recipient Z–A',
  'score:desc': 'Relevance', 'doc_time:desc': 'Newest first', 'doc_time:asc': 'Oldest first', 'name:asc': 'Name A–Z', 'name:desc': 'Name Z–A',
  'size:desc': 'Largest first', 'size:asc': 'Smallest first', 'category:asc': 'Category', 'hits:desc': 'Most hits', 'mtime:desc': 'Recently modified',
  'ext:asc': 'Extension',
};
function sortOptions(hasQuery: boolean, hasHits: boolean, current: string, email = false) {
  const keys = [...(hasQuery ? ['score:desc'] : []), ...(hasHits ? ['hits:desc'] : []), 'doc_time:desc', 'doc_time:asc', 'mtime:desc', 'name:asc', 'name:desc', 'size:desc', 'size:asc', 'category:asc',
    ...(email ? ['from:asc', 'from:desc', 'to:asc', 'to:desc'] : [])];
  if (!keys.includes(current)) keys.push(current);
  return keys.map((k) => ({ value: k, label: SORT_LABEL[k] ?? k.replace(':', ' ') }));
}

// ---------------- page ----------------
export default function Analyse() {
  const cid = useCaseId();
  const [st, update] = useAnalyseState();
  const [qText, setQText] = useState(st.q);
  useEffect(() => setQText(st.q), [st.q]);
  const [checked, setChecked] = useState<Set<number>>(new Set());
  const [lastCheck, setLastCheck] = useState<number | null>(null);
  const [leftW, startLeft, resetLeft] = usePaneSize('ca.leftW', 256, 200, 460);
  const [detailW, startDetail, resetDetail] = usePaneSize('ca.detailW', 520, 360, 1000);
  const filtersKey = JSON.stringify(cleanFilters(st.filters));
  // fuzzy search: global toggle (persisted) + alternatives the examiner switched off for the current query
  const [fuzzy, setFuzzy] = useLocalStorage<boolean>('ca.fuzzy', false);
  const [excl, setExcl] = useState<string[]>([]);
  // a re-opened saved search restores its excluded alternatives once its query / fuzzy setting is in place
  const restoreExcl = useRef<{ q: string; fuzzy: boolean; excl: string[] } | null>(null);
  useEffect(() => {
    const r = restoreExcl.current;
    restoreExcl.current = null;
    setExcl(r && r.q === st.q && r.fuzzy === fuzzy ? r.excl : []);
  }, [st.q, fuzzy]);
  const searchReq = (p: number, size: number, facets: boolean) => withFuzzy(toSearchRequest(st, p, size, facets), fuzzy, excl);
  const reqKey = `${st.q}|${filtersKey}|${st.sort?.field}:${st.sort?.dir}|${fuzzy ? 'fz' : ''}|${excl.join(',')}`;

  // which pages are needed (random access for the virtual list)
  const [pages, setPages] = useState<number[]>([1]);
  useEffect(() => { setPages([1]); setChecked(new Set()); }, [reqKey]);
  const results = useQueries({
    queries: pages.map((p) => ({
      queryKey: qk.sub(cid, 'search', reqKey, p),
      queryFn: ({ signal }: { signal: AbortSignal }) => api.search(cid, searchReq(p, PAGE, p === 1), signal),
      placeholderData: p === 1 ? (prev: SearchResponse | undefined) => prev : undefined,
      staleTime: 60_000,
    })),
  });
  const first = results[0]?.data as FuzzyResponse | undefined;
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

  const hasHits = !!(st.filters.keyword?.length || st.filters.keyword_list?.length);
  const view = st.view === 'grid' ? 'grid' : 'table';
  const singleCat = st.filters.category?.length === 1 ? st.filters.category[0] : null;

  const facetCounts = useMemo(() => {
    const active = st.q || Object.keys(cleanFilters({ ...st.filters, category: undefined, group: undefined, addr_mode: undefined })).length;
    if (!active || !first?.facets?.category) return null;
    return new Map(first.facets.category.map((f) => [f.value, f.count]));
  }, [first, st.q, st.filters]);

  const setFilters = (f: SearchFilters) => update({ filters: cleanFilters(f) });
  const applyFilter = (f: SearchFilters, q?: string) => update({ filters: cleanFilters(f), q: q ?? '' });
  const L = useChipLabels(cid, st.filters);
  rememberAddressLabels(first?.facets?.sender); rememberAddressLabels(first?.facets?.recipient);
  const chips = buildChips(st.filters, L);
  const emailCtx = !!(first?.facets?.sender?.length || first?.facets?.recipient?.length || singleCat === 'Email' || hasPartyFilter(st.filters));
  const withinReq = useMemo(() => withFuzzy(toSearchRequest(st, 1, 1, false), fuzzy, excl), [st, fuzzy, excl]);

  const select = (id: number) => update({ item: id }, { replace: true });
  const openContainer = (id: number) => update({ filters: { parent_id: id }, q: '', item: null });
  const onOpen = (it: ItemSummary) => { if (it.is_container || it.is_dir) openContainer(it.id); };
  const sortValue = st.sort ? `${st.sort.field}:${st.sort.dir}` : st.q ? 'score:desc' : 'doc_time:desc';
  const onSort = (v: string) => { const [field, dir] = v.split(':'); update({ sort: { field: field as SortField, dir: dir === 'asc' ? 'asc' : 'desc' } }, { replace: true }); };

  // keyboard navigation (list owns ↑/↓/j/k, Enter, Space, Esc, Ctrl+A unless a field/overlay has focus)
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.defaultPrevented || ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(t.tagName) || t.isContentEditable || e.altKey) return;
      if (t.closest('.cm, .modal, .menubar, [role="dialog"], [role="tablist"], [role="tree"], .ui-popover') || overlayOpen()) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a' && !e.shiftKey) {
        if (t.closest('.ax-textview, .dp-body')) return; // let Ctrl+A select text in the viewer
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
        setLastCheck(id);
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
  usePublishStats({ results: first ? total : null, filters: chips.length + (st.q ? 1 : 0), search: searchReq(1, 1000, false), label: 'results' });
  const emailMenu = (it: { id: number; email?: ItemSummary['email'] | { from?: string | null } | null }): MenuItem[] => {
    const em = it.email as ItemSummary['email'] | null | undefined;
    if (!em) return [];
    const from = em.from?.toLowerCase();
    const fromList = st.filters.from || [];
    const recipients = async () => {
      try {
        const d = await api.item(cid, it.id);
        const e = d.email;
        return [...new Set([...(e?.to || em.to || []), ...(e?.cc || []), ...(e?.bcc || [])].map((a) => a.toLowerCase()))];
      } catch { return (em.to || []).map((a) => a.toLowerCase()); }
    };
    return [
      SEP,
      { label: <>Filter by this sender{from ? <> <b>{em.from_name || from}</b></> : null}</>, icon: <AtSign size={14} />, disabled: !from,
        onClick: () => setFilters({ ...st.filters, addr_mode: undefined, participant: undefined, from: [from!] }) },
      { label: 'Filter by these recipients', icon: <Users size={14} />, disabled: !em.to?.length,
        onClick: async () => { const r = await recipients(); if (!r.length) { toast('info', 'No recipients recorded'); return; } setFilters({ ...st.filters, addr_mode: undefined, participant: undefined, to: r }); } },
      { label: fromList.includes(from || '') ? 'Sender already in filter' : 'Add sender to filter', icon: <AtSign size={14} />, disabled: !from || fromList.includes(from),
        onClick: () => setFilters(st.filters.addr_mode === 'participant'
          ? { ...st.filters, participant: [...new Set([...(st.filters.participant || []), from!])] }
          : { ...st.filters, from: [...fromList, from!] }) },
    ];
  };
  const itemMenu = useItemMenu({
    onOpen: (id) => select(id),
    onBrowse: (c, s) => update({ filters: { parent_id: c }, q: '', item: s ?? null }),
    onFilter: (f) => setFilters({ ...st.filters, ...f }),
    extra: emailMenu,
  });

  const loaded = items.filter(Boolean) as ItemSummary[];
  const allChecked = loaded.length > 0 && loaded.every((i) => checked.has(i.id));
  const someChecked = checked.size > 0 && !allChecked;
  const submit = () => update({ q: qText.trim() });

  return (
    <div className="ax-screen" style={{ ['--ax-left' as string]: `${leftW}px`, ['--ax-right' as string]: `${detailW}px` }}>
      <aside className="ax-side" aria-label="Categories and facets">
        <Splitter dir={1} onStart={startLeft} onReset={resetLeft} className="ax-split ax-split--right" />
        <div className="ax-side__scroll ui-scroll">
          <CategoryTree facetCounts={facetCounts} filters={st.filters}
            onPick={(f, add) => setFilters(add ? { ...st.filters, category: [...new Set([...(st.filters.category || []), ...(f.category || [])])], group: [...new Set([...(st.filters.group || []), ...(f.group || [])])] } : { ...st.filters, ...f })} />
          {emailCtx && (
            <EmailPartyFacets cid={cid} facets={{ sender: first?.facets?.sender, recipient: first?.facets?.recipient }} totals={first?.facet_totals}
              filters={st.filters} within={withinReq} aliases={first?.address_aliases} onChange={setFilters} />
          )}
          {first?.facets && <div className="ax-side__label ui-micro">Refine</div>}
          {FACETS.map((fc) => <FacetPanel key={fc.key} k={fc.key} label={fc.label} facets={first?.facets?.[fc.key] || []} filters={st.filters} onChange={setFilters} />)}
        </div>
      </aside>

      <section className="ax-main" aria-label="Results">
        <header className="ax-main__head">
          <form className="ax-qrow" role="search" onSubmit={(e) => { e.preventDefault(); submit(); }}>
            <SearchField data-search-focus className="ax-qfield" value={qText} onChange={setQText} label="Search query" variant="soft"
              placeholder='Search…  "bank transfer"  transf*  from:alice@x.test  ext:pdf  after:2024-01-01'
              onKeyDown={(e) => { if (e.key === 'Escape' && !qText && st.q) update({ q: '' }); }}
              trailing={<span className="ax-qhelp"><QueryHelp onInsert={(s) => setQText((x) => (x ? x + ' ' : '') + s)} /></span>} />
            <Chip tone="outline" size="md" selected={fuzzy} onClick={() => setFuzzy(!fuzzy)} icon={<Sparkles />}
              title={fuzzy ? 'Fuzzy on: every word of 4+ letters also matches misspellings, sound-alike names and Devanagari/Latin spellings (click to turn off)'
                : 'Fuzzy off: words are matched as typed. Turn on to also match misspellings, sound-alike names and Devanagari/Latin spellings. Per word: rajesh~  ~~rajesh'}>Fuzzy</Chip>
            <Button type="submit" variant="primary">Search</Button>
          </form>
          {st.q && (fuzzy || hasFuzzySyntax(st.q) || first?.fuzzy_index) && first && !first.query_error && (
            <FuzzyExpansions cid={cid} res={first} excluded={excl}
              onToggle={(a) => setExcl((x) => (x.includes(a) ? x.filter((y) => y !== a) : [...x, a]))} onReset={() => setExcl([])} />
          )}
          {(chips.length > 0 || st.q) && (
            <div className="ax-chips" aria-label="Active filters">
              {st.q && <Chip tone="lavender" size="sm" onRemove={() => update({ q: '' })} removeLabel="Clear query"><span className="ax-chip-k">Query</span><span className="ui-mono">{st.q}</span></Chip>}
              {chips.map((c) => <Chip key={c.key} tone="lavender" size="sm" onRemove={() => setFilters(c.remove)} removeLabel={`Remove ${c.k} filter`}><span className="ax-chip-k">{c.k}</span>{c.v}</Chip>)}
              <Button size="sm" variant="ghost" onClick={() => update({ q: '', filters: {} })}>Clear all</Button>
            </div>
          )}
          <div className="ax-resbar">
            <Checkbox checked={allChecked} indeterminate={someChecked} disabled={!loaded.length} aria-label="Select all loaded results"
              onChange={(on) => setChecked(on ? new Set(loaded.map((i) => i.id)) : new Set())} />
            <h2 className="ax-resbar__title">{st.filters.parent_id !== undefined ? 'Contents' : singleCat === 'Email' ? 'E-mails' : singleCat ?? 'Items'}</h2>
            <span className="ax-resbar__meta ui-tnum" aria-live="polite">
              {firstLoading ? '…' : <><b>{fmtNum(total)}</b> {total === 1 ? 'result' : 'results'}</>}
              {first && <span className="ax-faint"> · {first.took_ms} ms</span>}
              {firstFetching && !firstLoading && <span className="ax-faint"> · updating…</span>}
            </span>
            {st.filters.parent_id !== undefined && <Badge tone="info" variant="soft" size="sm" icon={<FolderOpen />}>container</Badge>}
            <span className="ax-resbar__tools">
              <Chip tone="outline" size="sm" selected={!!st.filters.hide_duplicates} onClick={() => setFilters({ ...st.filters, hide_duplicates: !st.filters.hide_duplicates })}
                title="Hide exact duplicates (same SHA-256)" icon={st.filters.hide_duplicates ? <Check /> : undefined}>Dedup</Chip>
              <Chip tone="outline" size="sm" selected={!!st.filters.key_evidence} onClick={() => setFilters({ ...st.filters, key_evidence: !st.filters.key_evidence || undefined })}
                title="Key evidence only: starred items, and items with a starred artifact (chat message, call…)" icon={<Star fill={st.filters.key_evidence ? 'currentColor' : 'none'} />}>Key evidence</Chip>
              <PillSelect label="Sort" size="sm" value={sortValue} onChange={onSort} options={sortOptions(!!st.q, hasHits, sortValue, emailCtx)} />
              <PillTabs aria-label="View" size="sm" value={view} onChange={(v) => update({ view: v as 'table' | 'grid' }, { replace: true })}
                items={[{ id: 'table', label: <span className="ui-sr-only">List</span>, icon: <List /> }, { id: 'grid', label: <span className="ui-sr-only">Thumbnails</span>, icon: <LayoutGrid /> }]} className="ax-viewtabs" />
              {total > 0 && <ExportButton variant="ghost" label="Export all" request={() => ({ search: searchReq(1, 1000, false), include_natives: true, include_family: true, format: 'zip' })} />}
              {total > 0 && <DataExportButton cid={cid} search={searchReq(1, 1000, false)} label={searchLabel(st.q, Object.keys(cleanFilters(st.filters)).length)} />}
              {total > 0 && <AnalyseExportMenu cid={cid} search={searchReq(1, 1000, false)} total={total} q={st.q} filters={cleanFilters(st.filters)} />}
              {total > 0 && <AnalyseBulkTagMenu cid={cid} search={searchReq(1, 1000, false)} total={total} />}
              <SavedSearchMenu cid={cid} current={searchReq(1, 1000, false)} onOpen={(q) => {
                const nq = q.q || '';
                const nf = !!q.fuzzy;
                const ex = q.exclude_alts || [];
                if (nq === st.q && nf === fuzzy) setExcl(ex); else restoreExcl.current = { q: nq, fuzzy: nf, excl: ex };
                setFuzzy(nf);
                update({ q: nq, filters: cleanFilters(q.filters || {}), sort: q.sort ?? null, item: null });
              }} />
              {total > 0 && <StarBulkButton cid={cid} variant="ghost" search={searchReq(1, 1000, false)} total={total} />}
            </span>
          </div>
        </header>
        {first?.query_error && <div className="ax-qerror" role="alert"><TriangleAlert size={15} aria-hidden /><span><b>Query error:</b> {first.query_error}</span></div>}
        {firstLoading ? (
          <SkeletonGroup className="ax-listskel">{Array.from({ length: 7 }, (_, i) => (
            <div key={i} className="ax-skelrow"><Skeleton variant="rect" width={30} height={30} style={{ borderRadius: 10 }} /><div className="ax-skelrow__lines"><Skeleton width={`${40 + ((i * 17) % 40)}%`} /><Skeleton width={`${25 + ((i * 13) % 30)}%`} /></div></div>
          ))}</SkeletonGroup>
        ) : total === 0 ? (
          <div className="ax-main__empty">
            <EmptyState icon={<SearchX />} title={first?.query_error ? 'Fix the query to see results' : 'No items match'}
              description={st.q || chips.length ? 'Try removing a filter or broadening the query. Use OR between alternatives and * for prefixes.' : 'This case has no indexed items yet. Add evidence in MIRA Process to get started.'}
              actions={st.q || chips.length ? <Button size="sm" onClick={() => update({ q: '', filters: {} })}>Clear query and filters</Button> : undefined} />
          </div>
        ) : view === 'grid' ? (
          <ThumbGrid cid={cid} items={items} selected={st.item} onSelect={(id) => select(id)} onOpen={onOpen} onContextMenu={(e, it) => itemMenu(e, it)}
            checked={checked} onCheck={onCheck} onNeedMore={() => onNeedRange(0, Math.min(total - 1, pages.length * PAGE + 1))} />
        ) : (
          <>
          {emailCtx && <EmailSortHeader sort={st.sort ?? { field: st.q ? 'score' : 'doc_time', dir: 'desc' }} onSort={(field, dir) => update({ sort: { field, dir } }, { replace: true })} />}
          <ResultsTable items={items} total={total} selected={st.item} checked={checked} onSelect={(id) => select(id)} onOpen={onOpen} onCheck={onCheck}
            showSnippet={!!st.q} onNeedRange={onNeedRange} onContextMenu={(e, it) => itemMenu(e, it)} aria-label="Search results" />
          </>
        )}
        {checked.size > 0 && (
          <div className="ax-bulkbar ui-surface-dark" role="toolbar" aria-label="Checked items">
            <span className="ax-bulkbar__n ui-tnum"><b>{fmtNum(checked.size)}</b> selected</span>
            <TagPicker itemIds={checkedIds} label="Tag" />
            <StarBulkButton cid={cid} itemIds={checkedIds} />
            <ExportButton label="Export" request={() => ({ item_ids: [...checked], include_natives: true, include_family: false, format: 'zip' })} />
            <DataExportButton cid={cid} variant="secondary" scope={{ item_ids: checkedIds }} label={`${fmtNum(checkedIds.length)} checked items`} text="Export data…" />
            <CheckedExportTools cid={cid} ids={checkedIds} />
            <RefineSelection cid={cid} rows={items} checked={checked} />
            <Button size="sm" variant="ghost" onClick={() => setChecked(new Set())}>Clear</Button>
          </div>
        )}
      </section>

      <ReviewShortcuts cid={cid} itemId={st.item} onNext={() => { const i = items.findIndex((x) => x?.id === st.item); const it = items[i + 1]; if (i >= 0 && it) select(it.id); }} />
      <aside className="ax-detail" aria-label="Item detail">
        <Splitter dir={-1} onStart={startDetail} onReset={resetDetail} className="ax-split ax-split--left" />
        <DetailPane itemId={st.item} q={highlightQuery(st.q, first, excl)} onSelect={select} onOpenContainer={openContainer} onFilter={applyFilter}
          onClose={st.item != null ? () => update({ item: null }, { replace: true }) : undefined} />
      </aside>
    </div>
  );
}
