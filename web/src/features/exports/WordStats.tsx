// Term statistics / word cloud for a selection (analyser/features/wordstats.py): top terms, n-grams, English + Hindi
// stop-words. Clicking a term searches for it within the same selection in Analyse.
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Cloud, List } from 'lucide-react';
import { Checkbox, Dialog, EmptyState, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { fmtNum } from '../../lib/format';
import { analyseHref } from '../../lib/searchState';
import type { SearchFilters } from '../../api/types';
import { exportsApi, type WordStatsRequest, type WordStatsTerm } from './api';
import './exports.css';

const quote = (t: string) => (/\s/.test(t) ? `"${t}"` : t);

export function WordCloud({ terms, onPick }: { terms: WordStatsTerm[]; onPick?: (t: string) => void }) {
  const max = Math.max(1, ...terms.map((t) => t.count));
  const min = Math.min(max, ...terms.map((t) => t.count));
  // alphabetical layout reads calmer than size-sorted; size + weight carry the frequency
  const sorted = [...terms].sort((a, b) => a.term.localeCompare(b.term));
  return (
    <div className="xe-cloud" role="list" aria-label="Word cloud">
      {sorted.map((t) => {
        const r = max === min ? 0.5 : (Math.log(t.count) - Math.log(min)) / (Math.log(max) - Math.log(min));
        const lvl = Math.min(5, Math.round(r * 5));
        return (
          <button type="button" role="listitem" key={t.term} className={`xe-cloud__w xe-cloud__w--${lvl}`}
            style={{ fontSize: `calc(${(0.8 + r * 1.5).toFixed(2)}rem * var(--dz-t2, 1))` }}
            title={`${t.term}: ${fmtNum(t.count)} occurrences in ${fmtNum(t.items)} items`} onClick={() => onPick?.(t.term)}>
            {t.term}
          </button>
        );
      })}
    </div>
  );
}

export function WordStatsPanel({ cid, request, baseQ = '', baseFilters, compact }: {
  cid: string; request: WordStatsRequest; baseQ?: string; baseFilters?: SearchFilters; compact?: boolean;
}) {
  const nav = useNavigate();
  const [ngram, setNgram] = useState<1 | 2 | 3>(1);
  const [view, setView] = useState<'cloud' | 'table'>('cloud');
  const [en, setEn] = useState(true);
  const [hi, setHi] = useState(true);
  const body = useMemo(() => ({ ...request, ngram, top: compact ? 60 : 100, stopwords: [...(en ? ['en'] : []), ...(hi ? ['hi'] : [])] }), [request, ngram, en, hi, compact]);
  const { data, isLoading, error } = useQuery({ queryKey: ['case', cid, 'wordstats', JSON.stringify(body)], queryFn: () => exportsApi.wordstats(cid, body), staleTime: 60_000 });
  const pick = (t: string) => {
    const q = baseQ.trim() ? `(${baseQ.trim()}) ${quote(t)}` : quote(t);
    nav(analyseHref(cid, { q, filters: baseFilters ?? (request.entity_id != null ? { entity: [request.entity_id] } : request.item_ids ? { ids: request.item_ids } as SearchFilters : {}) }));
  };
  const maxCount = Math.max(1, ...(data?.terms || []).map((t) => t.count));
  return (
    <div className="xe-ws">
      <div className="xe-row xe-row--wrap">
        <PillTabs aria-label="Term length" size="sm" value={String(ngram)} onChange={(v) => setNgram(Number(v) as 1 | 2 | 3)}
          items={[{ id: '1', label: 'Words' }, { id: '2', label: '2-word phrases' }, { id: '3', label: '3-word phrases' }]} />
        <PillTabs aria-label="View" size="sm" value={view} onChange={(v) => setView(v as 'cloud' | 'table')}
          items={[{ id: 'cloud', label: <span className="ui-sr-only">Cloud</span>, icon: <Cloud /> }, { id: 'table', label: <span className="ui-sr-only">Table</span>, icon: <List /> }]} />
        <span className="xe-stop">
          <span className="ui-micro">Stop-words</span>
          <Checkbox checked={en} onChange={() => setEn(!en)} label="English" />
          <Checkbox checked={hi} onChange={() => setHi(!hi)} label="Hindi / Hinglish" />
        </span>
      </div>
      {error ? <div className="xe-error" role="alert">{(error as Error).message}</div> : isLoading || !data ? (
        <SkeletonGroup className="xe-skel">{Array.from({ length: 5 }, (_, i) => <Skeleton key={i} width={`${50 + i * 9}%`} />)}</SkeletonGroup>
      ) : !data.terms.length ? <EmptyState title="No terms" description="The selected items have no indexed text (or only stop-words)." /> : view === 'cloud' ? (
        <WordCloud terms={data.terms} onPick={pick} />
      ) : (
        <table className="xe-table">
          <thead><tr><th>{ngram === 1 ? 'Term' : 'Phrase'}</th><th className="xe-num">Occurrences</th><th className="xe-num">Items</th><th aria-hidden /></tr></thead>
          <tbody>
            {data.terms.map((t) => (
              <tr key={t.term} onClick={() => pick(t.term)} tabIndex={0} onKeyDown={(e) => { if (e.key === 'Enter') pick(t.term); }}>
                <td>{t.term}</td><td className="xe-num ui-tnum">{fmtNum(t.count)}</td><td className="xe-num ui-tnum">{fmtNum(t.items)}</td>
                <td className="xe-barcell"><span className="xe-bar" style={{ width: `${(t.count / maxCount) * 100}%` }} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {data && (
        <p className="xe-foot">
          {fmtNum(data.items_analysed)} of {fmtNum(data.items_selected)} {data.selection} analysed · {fmtNum(data.tokens)} words · {fmtNum(data.distinct)} distinct
          {data.truncated.items > 0 && ` · first ${fmtNum(data.items_analysed)} items only`}
          {data.truncated.long_items > 0 && ` · ${fmtNum(data.truncated.long_items)} long items cut at 200,000 characters`}
          . {data.basis} Click a term to search for it.
        </p>
      )}
    </div>
  );
}

export function WordStatsDialog({ open, onClose, cid, request, title = 'Term statistics', baseQ, baseFilters }: {
  open: boolean; onClose: () => void; cid: string; request: WordStatsRequest; title?: string; baseQ?: string; baseFilters?: SearchFilters;
}) {
  return (
    <Dialog open={open} onClose={onClose} size="lg" title={title} description="Most frequent words and phrases in the indexed text of the selection (stop-words removed).">
      {open && <WordStatsPanel cid={cid} request={request} baseQ={baseQ} baseFilters={baseFilters} />}
    </Dialog>
  );
}
