// File-tree helpers for disk-image items: deleted / listed-only / ADS / orphan / volume recognition, filter
// toggles, and row styling for the shared results list (scoped CSS by row id — no change to ResultsTable).
import { useMemo, useState } from 'react';
import { Database, FolderX, HardDrive, Trash2, Waves } from 'lucide-react';
import { Toggle } from '../../ui';
import './images.css';

/** Optional fields image ingest adds to tree nodes and item summaries (absent on older servers). */
export interface FsFlags { deleted?: boolean | number | null; listed_only?: boolean | number | null }
type Named = { id: number; name: string; is_dir?: boolean } & FsFlags;

export const ORPHAN_NAME = '[Orphaned files]';
const VOL_RE = /^(Partition|VSS|Volume) \d+ \(/;
export const isVolumeName = (name: string) => VOL_RE.test(name);
export const isOrphanFolder = (name: string) => name === ORPHAN_NAME;
/** NTFS alternate data stream entry: "file.txt:Zone.Identifier" (Windows names cannot contain ':'). */
export const isAdsName = (name: string) => /^[^:\\/]+:[^:\\/]+$/.test(name) && !/^[a-z]:$/i.test(name.slice(0, 2));
export const isDeleted = (n: FsFlags) => !!n.deleted;
export const isListedOnly = (n: FsFlags) => !!n.listed_only;
export const hasFsFlags = (n: object) => 'deleted' in n || 'listed_only' in n;

/** Icon override for a tree node (null = default icon). */
export function fsNodeIcon(n: Named): JSX.Element | null {
  if (isVolumeName(n.name)) return n.name.startsWith('VSS') ? <Database /> : <HardDrive />;
  if (isOrphanFolder(n.name)) return <FolderX />;
  if (!n.is_dir && isAdsName(n.name)) return <Waves />;
  return null;
}

/** Tree label decorations: strike-through + "Deleted" badge, listed-only marker, orphan folder styling. */
export function FsNodeLabel({ n, children }: { n: Named; children: React.ReactNode }) {
  const del = isDeleted(n);
  return (
    <span className={['img-tnode', del && 'is-deleted', isOrphanFolder(n.name) && 'is-orphan', isListedOnly(n) && 'is-listed'].filter(Boolean).join(' ')}>
      {children}
      {del && <span className="img-delbadge" role="img" aria-label="Deleted" title="Deleted (recovered from file-system metadata)"><Trash2 size={10} strokeWidth={2.5} /></span>}
    </span>
  );
}

const LS = 'ca.tree.fsfilters';
export interface FsFilters { deleted: boolean; listed: boolean }
export function useFsFilters(): [FsFilters, (f: FsFilters) => void] {
  const [f, setF] = useState<FsFilters>(() => {
    try { return { deleted: true, listed: true, ...JSON.parse(localStorage.getItem(LS) || '{}') }; } catch { return { deleted: true, listed: true }; }
  });
  return [f, (n) => { setF(n); try { localStorage.setItem(LS, JSON.stringify(n)); } catch { /* ignore */ } }];
}
export const passesFsFilters = (n: FsFlags, f: FsFilters) => (f.deleted || !isDeleted(n)) && (f.listed || !isListedOnly(n));

export function FsFilterToggles({ value, onChange, counts }: { value: FsFilters; onChange: (f: FsFilters) => void; counts?: { deleted: number; listed: number } }) {
  return (
    <span className="img-fsfilters" role="group" aria-label="File-system filters">
      <Toggle size="sm" checked={value.deleted} onChange={(v) => onChange({ ...value, deleted: v })}
        label={<>Show deleted{counts?.deleted ? <span className="ui-muted ui-tnum"> · {counts.deleted}</span> : null}</>} />
      <Toggle size="sm" checked={value.listed} onChange={(v) => onChange({ ...value, listed: v })}
        label={<>Show system files (listed only){counts?.listed ? <span className="ui-muted ui-tnum"> · {counts.listed}</span> : null}</>} />
    </span>
  );
}

const cssList = (ids: number[], suffix: string) => ids.map((id) => `#ax-opt-${id} ${suffix}`).join(',\n');

/** Scoped styles for rows of the shared results list (ids from ResultsTable: #ax-opt-{id}). */
export function FsRowStyles({ items }: { items: (Named | undefined)[] }) {
  const css = useMemo(() => {
    const del: number[] = [], ads: number[] = [], orphan: number[] = [], listed: number[] = [];
    for (const it of items) {
      if (!it) continue;
      if (isDeleted(it)) del.push(it.id);
      if (!it.is_dir && isAdsName(it.name)) ads.push(it.id);
      if (isOrphanFolder(it.name)) orphan.push(it.id);
      if (isListedOnly(it)) listed.push(it.id);
    }
    const out: string[] = [];
    if (del.length) {
      out.push(`${cssList(del, '.ui-row__title > span')} { text-decoration: line-through; text-decoration-color: var(--red); color: var(--red-text); }`);
      out.push(`${cssList(del, '.ui-row__title::after')} { content: 'Deleted'; }`);
      out.push(`${cssList(del, '.ui-row__title')} { display: inline-flex; align-items: center; gap: 6px; }`);
      out.push(`${cssList(del, '.ui-row__title::after')} { font: 600 10px/1 var(--font-ui); letter-spacing: .06em; text-transform: uppercase; color: var(--red-text); border: 1px solid color-mix(in srgb, var(--red) 45%, transparent); background: color-mix(in srgb, var(--red) 10%, transparent); border-radius: 999px; padding: 3px 7px; text-decoration: none; flex: none; }`);
    }
    if (ads.length) out.push(`${cssList(ads, '.ui-row__title::before')} { content: ''; width: 14px; height: 14px; flex: none; background: var(--cyan-text); -webkit-mask: var(--img-ads-icon) center/contain no-repeat; mask: var(--img-ads-icon) center/contain no-repeat; }`,
      `${cssList(ads, '.ui-row__title')} { display: inline-flex; align-items: center; gap: 6px; }`);
    if (orphan.length) out.push(`${cssList(orphan, '.ui-row__title > span')} { font-style: italic; color: var(--orange-text); }`);
    if (listed.length) out.push(`${cssList(listed, '.ui-row__metrics::before')} { content: 'Listed only'; font: 500 11px/1 var(--font-ui); color: var(--ink-3); border: 1px dashed var(--line-strong); border-radius: 999px; padding: 3px 7px; margin-right: 6px; }`);
    return out.join('\n');
  }, [items]);
  return css ? <style data-fs-rows>{css}</style> : null;
}

// ---------------------------------------------------------------- Analyse facets (backend: search filters
// `deleted` / `listed_only` (bool), facets `deleted` [{value:'deleted'}] and `processing` [{value:'listed_only'|…}])
type BoolFilters = { deleted?: boolean; listed_only?: boolean };
export const FS_FACETS = [{ key: 'deleted', label: 'Deleted' }, { key: 'processing', label: 'Processing' }] as const;
export type FsFacetKey = typeof FS_FACETS[number]['key'];
export const isFsFacet = (k: string): k is FsFacetKey => k === 'deleted' || k === 'processing';
/** facet value → boolean filter: 'deleted' / 'not_deleted', 'listed_only' / 'processed'. */
export function fsFacetChecked(key: FsFacetKey, v: string, f: BoolFilters): boolean {
  if (key === 'deleted') return v === 'deleted' ? f.deleted === true : f.deleted === false;
  return v === 'listed_only' ? f.listed_only === true : f.listed_only === false;
}
export function fsFacetToggle<F extends BoolFilters>(key: FsFacetKey, v: string, f: F): F {
  const on = fsFacetChecked(key, v, f);
  const val = key === 'deleted' ? v === 'deleted' : v === 'listed_only';
  return { ...f, [key === 'deleted' ? 'deleted' : 'listed_only']: on ? undefined : val };
}
