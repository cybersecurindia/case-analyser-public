// Step 3 — options and filters that matter for the chosen mode, with a category picker (counts for this scope).
import { useMemo, useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Lock } from 'lucide-react';
import { Checkbox, Chip, PillSelect } from '../../../ui';
import { api } from '../../../api/client';
import { qk, useCaseDetail, useDebounced } from '../../../lib/hooks';
import { fmtBytes, fmtNum } from '../../../lib/format';
import { Field, TextInput } from '../../../pages/screenKit';
import { dxApi, type DxOptions } from '../api';
import { buildRequest, type WizState } from '../state';

/** Like Field but a <div>: a <label> around several buttons would forward clicks to the first one. */
function Grp({ label, children }: { label: string; children: ReactNode }) {
  return <div className="xs-field" role="group" aria-label={label}><span className="xs-field__label" aria-hidden>{label}</span>{children}</div>;
}

interface CatRow { group: string; category: string; files: number; bytes: number }

/** Counts per category for the chosen scope + mode (a dry-run plan without the category filter); falls back to case-wide counts. */
function useCategoryCounts(cid: string, s: WizState) {
  const reqNoCat = useMemo(() => { const r = buildRequest(s); const { categories: _c, ...f } = r.filters; void _c; return { ...r, filters: f, output: { kind: 'folder' as const, dest: '', split_gb: null, password: null } }; }, [s]);
  const key = useDebounced(JSON.stringify({ m: reqNoCat.mode, sc: reqNoCat.scope, f: reqNoCat.filters, o: reqNoCat.options }), 400);
  const plan = useQuery({ queryKey: qk.sub(cid, 'dx-cat-counts', key), queryFn: () => dxApi.plan(cid, reqNoCat), retry: false, staleTime: 60_000, meta: { silent: true } });
  const cats = useQuery({ queryKey: qk.sub(cid, 'categories'), queryFn: () => api.categories(cid), staleTime: 60_000 });
  const groupOf = useMemo(() => { const m = new Map<string, string>(); for (const g of cats.data ?? []) for (const c of g.categories) m.set(c.category, g.group); return m; }, [cats.data]);
  return useMemo(() => {
    if (plan.data) {
      const agg = new Map<string, CatRow>();
      for (const c of plan.data.counts) {
        if (c.status === 'skip') continue;
        const k = c.category || 'Other';
        const r = agg.get(k) ?? { group: c.group || groupOf.get(k) || '', category: k, files: 0, bytes: 0 };
        r.files += c.files; r.bytes += c.bytes; agg.set(k, r);
      }
      return { rows: [...agg.values()].sort((a, b) => a.group.localeCompare(b.group) || b.files - a.files), basis: 'scope' as const, loading: false };
    }
    if (plan.isFetching && !plan.isError) return { rows: [], basis: 'scope' as const, loading: true };
    const rows: CatRow[] = [];
    for (const g of cats.data ?? []) for (const c of g.categories) if (c.count && c.category !== 'Folder') rows.push({ group: g.group, category: c.category, files: c.count, bytes: c.bytes });
    return { rows, basis: 'case' as const, loading: cats.isLoading };
  }, [plan.data, plan.isFetching, plan.isError, cats.data, cats.isLoading, groupOf]);
}

function CategoryPicker({ cid, s, set }: { cid: string; s: WizState; set: (p: Partial<WizState>) => void }) {
  const { rows, basis, loading } = useCategoryCounts(cid, s);
  const picked = s.filters.categories ?? [];
  const all = !picked.length;
  const setCats = (c: string[]) => set({ filters: { ...s.filters, categories: c } });
  const groups = useMemo(() => { const m = new Map<string, CatRow[]>(); for (const r of rows) { const g = r.group || 'Other'; m.set(g, [...(m.get(g) ?? []), r]); } return [...m.entries()]; }, [rows]);
  return (
    <fieldset className="dx-cats" aria-describedby="dx-cats-basis">
      <legend className="ui-micro">Categories</legend>
      <div className="dx-row">
        <Chip size="sm" tone="outline" selected={all} onClick={() => setCats([])}>All categories</Chip>
        <span className="dx-faint" id="dx-cats-basis">{loading ? 'Counting…' : basis === 'scope' ? 'Counts for this scope and mode' : 'Counts for the whole case (scope counts appear on Review)'}</span>
      </div>
      {!loading && !rows.length && <p className="dx-faint">Nothing to export in this scope for this mode.</p>}
      <div className="dx-cats__groups">
        {groups.map(([g, rs]) => (
          <div key={g} className="dx-cats__group" role="group" aria-label={g}>
            <span className="dx-cats__gname">{g}</span>
            {rs.map((r) => (
              <Checkbox key={r.category} checked={all || picked.includes(r.category)}
                onChange={(v) => {
                  const base = all ? rows.map((x) => x.category) : picked;
                  const next = v ? [...new Set([...base, r.category])] : base.filter((x) => x !== r.category);
                  setCats(next.length === rows.length ? [] : next);
                }}
                label={<span className="dx-pick__row"><span>{r.category}</span><span className="dx-faint ui-tnum">{fmtNum(r.files)}{r.bytes ? ` · ${fmtBytes(r.bytes)}` : ''}</span></span>} />
            ))}
          </div>
        ))}
      </div>
    </fieldset>
  );
}

function Filters({ cid, s, set }: { cid: string; s: WizState; set: (p: Partial<WizState>) => void }) {
  const cs = useCaseDetail(cid).data;
  const custodians = [...new Set((cs?.evidence ?? []).map((e) => e.custodian).filter((c): c is string => !!c))];
  const f = s.filters;
  const setF = (p: Partial<typeof f>) => set({ filters: { ...f, ...p } });
  const [exts, setExts] = useState((f.exts ?? []).join(', '));
  const mb = (v: number | undefined) => (v == null ? '' : String(Math.round((v / 1048576) * 100) / 100));
  const toBytes = (v: string) => (v.trim() === '' || Number.isNaN(Number(v)) ? undefined : Math.round(Number(v) * 1048576));
  const [smin, setSmin] = useState(mb(f.size_min));
  const [smax, setSmax] = useState(mb(f.size_max));
  return (
    <details className="dx-filters" open={!!(f.date_from || f.date_to || f.size_min || f.size_max || f.exts?.length || f.custodians?.length || f.exclude_known || f.dedupe === 'hash')}>
      <summary>Filters <span className="dx-faint">(optional)</span></summary>
      <div className="dx-grid2">
        <Field label="Modified from"><TextInput type="date" value={f.date_from ?? ''} onChange={(e) => setF({ date_from: e.target.value || undefined })} /></Field>
        <Field label="Modified to"><TextInput type="date" value={f.date_to ?? ''} onChange={(e) => setF({ date_to: e.target.value || undefined })} /></Field>
        <Field label="Minimum size (MB)"><TextInput inputMode="decimal" value={smin} aria-invalid={smin !== '' && Number.isNaN(Number(smin))} onChange={(e) => { setSmin(e.target.value); setF({ size_min: toBytes(e.target.value) }); }} /></Field>
        <Field label="Maximum size (MB)"><TextInput inputMode="decimal" value={smax} aria-invalid={smax !== '' && Number.isNaN(Number(smax))} onChange={(e) => { setSmax(e.target.value); setF({ size_max: toBytes(e.target.value) }); }} /></Field>
        <Field label="Extensions" hint="Comma separated, e.g. jpg, pdf, docx">
          <TextInput value={exts} onChange={(e) => { setExts(e.target.value); setF({ exts: e.target.value.split(/[\s,;]+/).map((x) => x.replace(/^\./, '').toLowerCase()).filter(Boolean) }); }} />
        </Field>
        {custodians.length > 0 && (
          <Grp label="Custodians">
            <span className="dx-row">{custodians.map((c) => {
              const on = (f.custodians ?? []).includes(c);
              return <Chip key={c} size="sm" tone="outline" selected={on} onClick={() => setF({ custodians: on ? (f.custodians ?? []).filter((x) => x !== c) : [...(f.custodians ?? []), c] })}>{c}</Chip>;
            })}</span>
          </Grp>
        )}
      </div>
      <div className="dx-checks">
        <Checkbox checked={!!f.exclude_known} onChange={(v) => setF({ exclude_known: v })} label="Leave out known files (NSRL / known-good hash sets)" />
        <Checkbox checked={f.dedupe === 'hash'} onChange={(v) => setF({ dedupe: v ? 'hash' : 'none' })} label="Export each identical file once (same SHA-256); duplicates are listed in the manifest" />
      </div>
    </details>
  );
}

export function OptionsStep({ cid, s, set }: { cid: string; s: WizState; set: (p: Partial<WizState>) => void }) {
  const o = s.options;
  const setO = (p: Partial<DxOptions>) => set({ options: { ...o, ...p } });
  const fmts = o.app_data_formats ?? [];
  const toggleFmt = (x: 'csv' | 'xlsx' | 'html') => setO({ app_data_formats: fmts.includes(x) ? fmts.filter((y) => y !== x) : [...fmts, x] });
  const FmtChips = () => (
    <span className="dx-row" role="group" aria-label="Formats of app data">
      {(['csv', 'xlsx', 'html'] as const).map((x) => <Chip key={x} size="sm" tone="outline" selected={fmts.includes(x)} onClick={() => toggleFmt(x)}>{x === 'xlsx' ? 'Excel' : x.toUpperCase()}</Chip>)}
    </span>
  );
  const byPicker = (
    <Grp label="Category by">
      <PillSelect label="Category by" size="sm" value={o.category_by ?? 'signature'} onChange={(v) => setO({ category_by: v as 'signature' | 'extension' })}
        options={[{ value: 'signature', label: 'File signature (content)' }, { value: 'extension', label: 'File extension' }]} />
    </Grp>
  );
  const layoutPicker = (
    <Grp label="Inside each category">
      <PillSelect label="Inside each category" size="sm" value={o.category_layout ?? 'flat'} onChange={(v) => setO({ category_layout: v as 'flat' | 'keep_path' })}
        options={[{ value: 'flat', label: 'Files side by side (unique names)' }, { value: 'keep_path', label: 'Keep the original sub-folders' }]} />
    </Grp>
  );
  return (
    <div className="dx-step">
      <h2 tabIndex={-1} className="dx-step__title">Options</h2>
      {s.mode === 'tree' && (
        <div className="dx-checks">
          <Checkbox checked={!!o.include_deleted} onChange={(v) => setO({ include_deleted: v })} label="Deleted files (into [Deleted] next to the live folder)" />
          <Checkbox checked={!!o.include_recovered} onChange={(v) => setO({ include_recovered: v })} label="Files recovered by metadata carving ([Recovered by metadata carving])" />
          <Checkbox checked={!!o.include_carved} onChange={(v) => setO({ include_carved: v })} label="Carved files ([Carved files] per partition)" />
          <Checkbox checked={!!o.include_slack} onChange={(v) => setO({ include_slack: v })} label="File slack ([File slack])" />
          <Checkbox checked={!!o.expand_containers} onChange={(v) => setO({ expand_containers: v })} label="Also expand archives and containers into “<name> [expanded]” folders (the container file itself is always exported)" />
        </div>
      )}
      {s.mode === 'category' && (
        <>
          <div className="dx-grid2">{byPicker}{layoutPicker}</div>
          <CategoryPicker cid={cid} s={s} set={set} />
          <div className="dx-checks">
            <Checkbox checked={!!o.include_deleted} onChange={(v) => setO({ include_deleted: v })} label="Include deleted files" />
            <Checkbox checked={!!o.include_recovered} onChange={(v) => setO({ include_recovered: v })} label="Include files recovered by metadata carving" />
            <Checkbox checked={!!o.include_carved} onChange={(v) => setO({ include_carved: v })} label="Include carved files" />
            <Checkbox checked={!!o.expand_containers} onChange={(v) => setO({ expand_containers: v })} label="Export archive members as separate files too" />
            <Checkbox checked={!!o.app_data} onChange={(v) => setO({ app_data: v })} label="App data: chats, calls, contacts, locations, web history, transactions and other records" />
            {o.app_data && <div className="dx-indent"><FmtChips /><span className="dx-faint">One file per app / conversation; the HTML chat view works offline and links attachments inside the export.</span></div>}
          </div>
        </>
      )}
      {s.mode === 'deleted' && (
        <>
          <p className="dx-fixed" role="note"><Lock size={14} aria-hidden /> <span><b>Overwritten files are listed in the manifest only.</b> Their content no longer exists on the media, so nothing is written for them. Partially overwritten files are exported with the overwritten ranges noted in the manifest.</span></p>
          <div className="dx-grid2">{byPicker}{layoutPicker}</div>
          <CategoryPicker cid={cid} s={s} set={set} />
          <div className="dx-checks">
            <Checkbox checked={!!o.include_recovered} onChange={(v) => setO({ include_recovered: v })} label="Include files recovered by metadata carving" />
            <Checkbox checked={!!o.deleted_db_records} onChange={(v) => setO({ deleted_db_records: v })} label="Deleted database records (chats, calls, contacts… recovered from app databases) per app and table" />
            {o.deleted_db_records && <div className="dx-indent"><FmtChips /></div>}
          </div>
        </>
      )}
      {s.mode === 'carved' && (
        <>
          <CategoryPicker cid={cid} s={s} set={set} />
          <div className="dx-checks">
            <Checkbox checked={!!o.carved_split_partial} onChange={(v) => setO({ carved_split_partial: v })} label="Put partial (incomplete) carved files into [Partial]" />
            <Checkbox checked={!!o.include_slack} onChange={(v) => setO({ include_slack: v })} label="Include data carved from file slack ([File slack])" />
          </div>
          <Grp label="Carved file identical to an allocated file">
            <PillSelect label="Carved duplicates" size="sm" value={o.carved_duplicates ?? 'mark'} onChange={(v) => setO({ carved_duplicates: v as 'skip' | 'mark' })}
              options={[{ value: 'mark', label: 'Export and mark it in the manifest' }, { value: 'skip', label: 'Skip it (listed in the manifest)' }]} />
          </Grp>
        </>
      )}
      <div className="dx-checks">
        <Checkbox checked={!!o.restore_timestamps} onChange={(v) => setO({ restore_timestamps: v })} label="Restore original modified / accessed times on the exported files (and created time on Windows)" />
        <Checkbox checked disabled onChange={() => undefined} label="Re-hash every written file and compare with the case hash (always on)" />
      </div>
      <Field label="Time zone of dates in the manifest and app-data files" hint="IANA name such as Asia/Kolkata. The JSON manifest also keeps UTC.">
        <TextInput value={o.timezone ?? ''} onChange={(e) => setO({ timezone: e.target.value })} aria-label="Time zone" />
      </Field>
      <Filters cid={cid} s={s} set={set} />
    </div>
  );
}
