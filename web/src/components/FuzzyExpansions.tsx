import { useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ChevronDown, Sparkles } from 'lucide-react';
import { API_BASE, getExaminer } from '../api/client';
import type { SearchRequest, SearchResponse } from '../api/types';
import { fmtNum } from '../lib/format';
import { useLocalStorage } from '../lib/hooks';
import { Button, Chip, cx } from '../ui';
import './FuzzyExpansions.css';

/** Fuzzy search additions to the search request / response (docs/API.md "Fuzzy search"). */
export interface FuzzyRequest extends SearchRequest { fuzzy?: boolean; exclude_alts?: string[] }
export interface FuzzyAlt { term: string; why: 'edit' | 'phonetic' | 'metaphone' | 'transliteration'; distance: number; df: number; excluded: boolean }
export interface FuzzyIndexState { built: boolean; terms?: number; stale?: boolean; built_at?: number; error?: string; job?: { id: number; status: string } }
export interface FuzzyResponse extends SearchResponse {
  expansions?: Record<string, string[]>;
  expansion_info?: Record<string, FuzzyAlt[]>;
  fuzzy_index?: FuzzyIndexState;
}

const WHY: Record<FuzzyAlt['why'], string> = {
  edit: 'spelling (edit distance {d})', phonetic: 'sounds like (Indian-name phonetics)', metaphone: 'sounds like (Double Metaphone)',
  transliteration: 'transliteration (Devanagari ↔ Latin)',
};

const DEVA = /[\u0900-\u097F]/;
/** Words of a query that use fuzzy syntax (term~, ~~term, sounds:term) - for the search-bar hint. */
export const hasFuzzySyntax = (q: string) => /(^|[\s("])(~~\S|sounds:\S)|\w~[0-2]?(?=$|[\s)"])/.test(q);

/** Query used for highlighting in the detail pane: the user's query plus every alternative that was searched. */
export function highlightQuery(q: string, res?: FuzzyResponse, excluded: string[] = []): string {
  const alts = Object.values(res?.expansions || {}).flat().filter((a) => !excluded.includes(a));
  if (!alts.length) return q;
  return `${q} ${[...new Set(alts)].map((a) => `"${a}"`).join(' ')}`;
}

async function startIndex(cid: string): Promise<number> {
  const ex = getExaminer();
  const res = await fetch(`${API_BASE}/cases/${encodeURIComponent(cid)}/fuzzy/index`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json', ...(ex ? { 'X-Examiner': ex } : {}) }, body: '{}',
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof j.detail === 'string' ? j.detail : `${res.status}`);
  return j.job_id as number;
}

function IndexNotice({ cid, state }: { cid: string; state: FuzzyIndexState }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(state.job?.status === 'running' || state.job?.status === 'queued');
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!busy) return undefined;
    const t = window.setInterval(async () => {
      try {
        const r = await fetch(`${API_BASE}/cases/${encodeURIComponent(cid)}/fuzzy/status`);
        const s = (await r.json()) as FuzzyIndexState;
        if (s.job && (s.job.status === 'done' || s.job.status === 'failed')) {
          setBusy(false);
          if (s.job.status === 'failed') setErr('Building the fuzzy index failed (see Jobs).');
          qc.invalidateQueries({ predicate: (q) => JSON.stringify(q.queryKey).includes('"search"') });
        }
      } catch { /* keep polling */ }
    }, 1500);
    return () => window.clearInterval(t);
  }, [busy, cid, qc]);
  const build = async () => {
    setErr(null);
    try { await startIndex(cid); setBusy(true); } catch (e) { setErr((e as Error).message); }
  };
  const stale = state.built && state.stale;
  return (
    <div className="fz-notice" role="status">
      <Sparkles size={14} aria-hidden />
      <span>
        {stale ? 'The fuzzy-search vocabulary is older than the case contents — new items may be missed.'
          : 'Fuzzy search needs the case vocabulary index. Terms are searched literally until it is built.'}
        {err && <b className="fz-notice__err"> {err}</b>}
      </span>
      <Button size="sm" variant="secondary" onClick={build} disabled={busy}>{busy ? 'Building…' : stale ? 'Rebuild index' : 'Build index'}</Button>
    </div>
  );
}

/** "Also matched: rajes, rajeshh, राजेश…" - every alternative a fuzzy term expanded to; untick to exclude it. */
export default function FuzzyExpansions({ cid, res, excluded, onToggle, onReset }: {
  cid: string; res?: FuzzyResponse; excluded: string[]; onToggle: (alt: string) => void; onReset: () => void;
}) {
  const [open, setOpen] = useLocalStorage<boolean>('ca.fuzzyOpen', false);   // survives result refreshes
  const info = res?.expansion_info || {};
  const terms = Object.keys(info).filter((k) => info[k].length);
  const idx = res?.fuzzy_index;
  if (idx && (!idx.built || idx.stale)) return <IndexNotice cid={cid} state={idx} />;
  if (!res?.fuzzy_index) return null;
  const all = terms.flatMap((t) => info[t]);
  const on = all.filter((a) => !excluded.includes(a.term));
  if (!terms.length) {
    return <div className="fz-line fz-line--empty ui-small"><Sparkles size={14} aria-hidden /> Fuzzy: no similar terms in this case — searched as typed.</div>;
  }
  const preview = [...new Set(on.map((a) => a.term))];
  return (
    <div className={cx('fz-line', open && 'is-open')}>
      <button type="button" className="fz-line__head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Sparkles size={14} aria-hidden />
        <span className="fz-line__label">Also matched</span>
        <span className="fz-line__preview">
          {preview.slice(0, 8).map((t, i) => <span key={t} className={cx(DEVA.test(t) && 'fz-deva')}>{i ? ', ' : ''}{t}</span>)}
          {preview.length > 8 && <span className="ax-faint"> +{preview.length - 8} more</span>}
          {!preview.length && <span className="ax-faint">all alternatives switched off</span>}
        </span>
        <span className="fz-line__count ui-tnum">{on.length}/{all.length}</span>
        <ChevronDown size={15} className={cx('fz-line__chev', open && 'is-open')} aria-hidden />
      </button>
      {open && (
        <div className="fz-line__body">
          {terms.map((t) => (
            <div key={t} className="fz-term" role="group" aria-label={`Alternatives for ${t}`}>
              <span className="fz-term__k ui-mono">{t}</span>
              <span className="fz-term__alts">
                {info[t].map((a) => {
                  const sel = !excluded.includes(a.term);
                  const why = WHY[a.why].replace('{d}', String(a.distance));
                  return (
                    <Chip key={a.term} tone="outline" size="sm" selected={sel} onClick={() => onToggle(a.term)} role="checkbox" aria-checked={sel}
                      title={`${a.term}: ${why}; in ${fmtNum(a.df)} item(s). Click to ${sel ? 'exclude' : 'include'}.`}>
                      <span className={cx(DEVA.test(a.term) && 'fz-deva', !sel && 'fz-off')}>{a.term}</span>
                      <span className="fz-why">{a.why === 'edit' ? `±${a.distance}` : a.why === 'transliteration' ? 'अ↔a' : '♪'}</span>
                      <span className="ax-pill-n ui-tnum">{fmtNum(a.df)}</span>
                    </Chip>
                  );
                })}
              </span>
            </div>
          ))}
          <div className="fz-line__foot ui-small ui-muted">
            ±n = spelling distance · ♪ = sounds alike · अ↔a = other script. Counts are items containing the term. Derived from this case's vocabulary.
            {excluded.length > 0 && <Button size="sm" variant="ghost" onClick={onReset}>Include all</Button>}
          </div>
        </div>
      )}
    </div>
  );
}

export type { SearchRequest };
export const withFuzzy = (req: SearchRequest, fuzzy: boolean, excluded: string[]): FuzzyRequest =>
  ({ ...req, ...(fuzzy ? { fuzzy: true } : {}), ...(excluded.length ? { exclude_alts: excluded } : {}) });
