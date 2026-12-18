// Step 1 — what to export: whole case, evidence sources, the current search, checked items, tags, key evidence.
import { useRef, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Briefcase, FolderTree, HardDrive, ListChecks, Search, Star, Tags } from 'lucide-react';
import { Checkbox, rovingKeyDown } from '../../../ui';
import { api } from '../../../api/client';
import { qk, useCaseDetail } from '../../../lib/hooks';
import { fmtBytes, fmtNum } from '../../../lib/format';
import { keApi } from '../../keyevidence/api';
import type { ScopeKind, WizState } from '../state';

interface Opt { id: ScopeKind; icon: ReactNode; label: string; count: ReactNode; hint: string; disabled?: boolean }

export function ScopeStep({ cid, s, set }: { cid: string; s: WizState; set: (p: Partial<WizState>) => void }) {
  const cs = useCaseDetail(cid).data;
  const ov = useQuery({ queryKey: qk.sub(cid, 'overview'), queryFn: () => api.overview(cid) });
  const tags = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const ke = useQuery({ queryKey: qk.sub(cid, 'key-evidence', 'dx-count'), queryFn: () => keApi.list(cid, { page_size: 1 }), retry: false, meta: { silent: true } });
  const presetSearch = s.preset && 'search' in s.preset ? s.preset.search : null;
  const sr = useQuery({
    queryKey: qk.sub(cid, 'dx-scope-count', JSON.stringify(presetSearch)),
    queryFn: () => api.search(cid, { ...presetSearch!, page: 1, page_size: 1, facets: false }),
    enabled: !!presetSearch,
  });
  const ref = useRef<HTMLDivElement>(null);
  const evidence = cs?.evidence ?? [];
  const evSel = evidence.filter((e) => s.evidenceIds.includes(e.id));
  const tagSel = (tags.data ?? []).filter((t) => s.tagIds.includes(t.id));
  const loading = <span className="dx-faint">…</span>;

  const opts: Opt[] = [
    { id: 'all', icon: <Briefcase size={18} />, label: 'Whole case', hint: 'Every evidence source in the case',
      count: ov.data ? <>{fmtNum(ov.data.totals.files)} files · {fmtBytes(ov.data.totals.bytes)}</> : loading },
    { id: 'evidence', icon: <HardDrive size={18} />, label: 'Evidence sources', hint: 'One or more images / extractions / folders',
      count: <>{fmtNum(evSel.length)} of {fmtNum(evidence.length)} selected · {fmtNum(evSel.reduce((n, e) => n + e.item_count, 0))} items</> },
  ];
  if (s.preset && 'search' in s.preset) opts.push({ id: 'search', icon: <Search size={18} />, label: 'Current search results', hint: s.presetLabel || 'The query and filters from Analyse', count: sr.data ? <>{fmtNum(sr.data.total)} results</> : loading });
  if (s.preset && 'item_ids' in s.preset) opts.push({ id: 'items', icon: <ListChecks size={18} />, label: 'Checked items', hint: s.presetLabel || 'The items checked in Analyse', count: <>{fmtNum(s.preset.item_ids.length)} items</> });
  if (s.preset && 'vpath_prefixes' in s.preset) opts.push({ id: 'vpath', icon: <FolderTree size={18} />, label: 'Folders', hint: s.preset.vpath_prefixes.join(' · '), count: <>{fmtNum(s.preset.vpath_prefixes.length)} folder(s)</> });
  opts.push(
    { id: 'tags', icon: <Tags size={18} />, label: 'Tagged items', hint: 'Items carrying any of the chosen tags', count: <>{fmtNum(tagSel.length)} tag(s) · {fmtNum(tagSel.reduce((n, t) => n + t.count, 0))} items</> },
    { id: 'key_evidence', icon: <Star size={18} />, label: 'Key evidence', hint: 'Starred items, and the source items of starred records', count: ke.data ? <>{fmtNum(ke.data.total)} entries</> : ke.isError ? <span className="dx-faint">not available</span> : loading, disabled: ke.isError },
  );

  const toggle = (arr: number[], id: number) => (arr.includes(id) ? arr.filter((x) => x !== id) : [...arr, id]);

  return (
    <div className="dx-step">
      <h2 tabIndex={-1} className="dx-step__title" id="dx-scope-h">What do you want to export?</h2>
      <div className="dx-scope" role="radiogroup" aria-labelledby="dx-scope-h" ref={ref} onKeyDown={(e) => { if (rovingKeyDown(e, ref.current, '[role="radio"]', 'both')) (document.activeElement as HTMLElement | null)?.click(); }}>
        {opts.map((o) => (
          <button key={o.id} type="button" role="radio" aria-checked={s.scopeKind === o.id} tabIndex={s.scopeKind === o.id ? 0 : -1} disabled={o.disabled}
            className={`dx-choice${s.scopeKind === o.id ? ' is-on' : ''}`} data-scope={o.id} onClick={() => set({ scopeKind: o.id })}>
            <span className="dx-choice__icon" aria-hidden>{o.icon}</span>
            <span className="dx-choice__body">
              <span className="dx-choice__label">{o.label}</span>
              <span className="dx-choice__hint">{o.hint}</span>
              <span className="dx-choice__count ui-tnum">{o.count}</span>
            </span>
          </button>
        ))}
      </div>

      {s.scopeKind === 'evidence' && (
        <fieldset className="dx-pick">
          <legend className="ui-micro">Evidence sources</legend>
          {!evidence.length && <p className="dx-faint">This case has no evidence yet.</p>}
          {evidence.map((e) => (
            <Checkbox key={e.id} checked={s.evidenceIds.includes(e.id)} onChange={() => set({ evidenceIds: toggle(s.evidenceIds, e.id) })}
              label={<span className="dx-pick__row"><span className="dx-pick__name">{e.label}</span><span className="dx-faint ui-tnum">#{e.id} · {e.custodian || 'no custodian'} · {fmtNum(e.item_count)} items · {fmtBytes(e.total_bytes)}</span></span>} />
          ))}
        </fieldset>
      )}
      {s.scopeKind === 'tags' && (
        <fieldset className="dx-pick">
          <legend className="ui-micro">Tags</legend>
          {!tags.data?.length && <p className="dx-faint">No tags in this case.</p>}
          {(tags.data ?? []).map((t) => (
            <Checkbox key={t.id} checked={s.tagIds.includes(t.id)} disabled={!t.count} onChange={() => set({ tagIds: toggle(s.tagIds, t.id) })}
              label={<span className="dx-pick__row"><span className="dx-pick__name"><span className="dx-dot" style={{ background: t.color || 'var(--ink-3)' }} aria-hidden />{t.name}</span><span className="dx-faint ui-tnum">{fmtNum(t.count)} items</span></span>} />
          ))}
        </fieldset>
      )}
    </div>
  );
}

export function scopeReady(s: WizState): string | null {
  if (s.scopeKind === 'evidence' && !s.evidenceIds.length) return 'Choose at least one evidence source.';
  if (s.scopeKind === 'tags' && !s.tagIds.length) return 'Choose at least one tag.';
  return null;
}
