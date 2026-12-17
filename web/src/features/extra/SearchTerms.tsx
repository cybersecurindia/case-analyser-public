// Route /cases/:caseId/search-terms[?q=&f=] — search term report (docs/FEATURES_B1.md §6).
// ?q= / ?f= (same encoding as Analyse) pre-set the scope, so Analyse can link here with its current query.
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Download, FileText, Play, Sigma } from 'lucide-react';
import { Button, Card, EmptyState, PillSelect, PillTabs, Skeleton, SkeletonGroup, StatNumber, Tooltip, cx } from '../../ui';
import { api } from '../../api/client';
import type { SearchFilters, SearchRequest } from '../../api/types';
import { qk, useCaseDetail, useCaseId } from '../../lib/hooks';
import { analyseHref, cleanFilters } from '../../lib/searchState';
import { bridge } from '../../lib/desktop';
import { fmtNum } from '../../lib/format';
import { xapi, type StrReport, type StrRequest, type StrRow } from './api';
import { PageHeader, fmtDate, saveApiFile, stampedName, useNotify, useTz } from './shared';

const FALLBACK_DEFS: { column: string; definition: string }[] = [
  { column: 'Items', definition: 'Distinct items with at least one match of the term.' },
  { column: 'Hits', definition: 'Total number of matches across those items.' },
  { column: 'Unique items', definition: 'Items matched by this term and by no other term in the report.' },
  { column: 'Items incl. family', definition: 'Matched items plus all members of their families, each counted once.' },
];

function parseF(raw: string | null): SearchFilters {
  if (!raw) return {};
  try { const v = JSON.parse(raw); return v && typeof v === 'object' ? (v as SearchFilters) : {}; } catch { return {}; }
}

function CustodianBars({ rows, custodians, max }: { rows: { name: string; items: number }[]; custodians: string[]; max: number }) {
  return (
    <div className="xa-cbars" role="img" aria-label={rows.map((r) => `${r.name} ${r.items}`).join(', ') || 'No items'}>
      {custodians.map((c, i) => {
        const v = rows.find((r) => r.name === c)?.items ?? 0;
        return (
          <Tooltip key={c} content={`${c}: ${fmtNum(v)} ${v === 1 ? 'item' : 'items'}`}>
            <span className="xa-cbars__row" tabIndex={-1}>
              <span className="xa-cbars__track"><span className="xa-cbars__fill" style={{ width: `${max ? (v / max) * 100 : 0}%`, background: `var(--series-${(i % 8) + 1})` }} /></span>
              <span className="xa-cbars__v ui-tnum">{v || ''}</span>
            </span>
          </Tooltip>
        );
      })}
    </div>
  );
}

export function SearchTermReportPage() {
  useTz();
  const cid = useCaseId();
  const nav = useNavigate();
  const notify = useNotify();
  const [sp] = useSearchParams();
  const { data: cs } = useCaseDetail();
  const lists = useQuery({ queryKey: qk.sub(cid, 'keywordLists'), queryFn: () => api.keywordLists(cid) });

  const urlQ = sp.get('q') || '';
  const urlF = useMemo(() => cleanFilters(parseF(sp.get('f'))), [sp]);
  const hasUrlScope = !!urlQ || Object.keys(urlF).length > 0;

  const [source, setSource] = useState<'list' | 'terms'>('list');
  const [listId, setListId] = useState('');
  const [terms, setTerms] = useState('');
  const [scopeMode, setScopeMode] = useState<'case' | 'query'>(hasUrlScope ? 'query' : 'case');
  const [scopeQ, setScopeQ] = useState(urlQ);
  const [scopeF, setScopeF] = useState<SearchFilters>(urlF);
  const [req, setReq] = useState<StrRequest | null>(null);

  useEffect(() => {
    if (!lists.data) return;
    if (!lists.data.length) setSource('terms');
    else if (!listId) setListId(String(lists.data[0].id));
  }, [lists.data]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (hasUrlScope) { setScopeMode('query'); setScopeQ(urlQ); setScopeF(urlF); } }, [urlQ, urlF, hasUrlScope]);

  const termList = useMemo(() => terms.split(/\r?\n/).map((t) => t.trim()).filter(Boolean), [terms]);
  const scope: SearchRequest | undefined = scopeMode === 'query' && (scopeQ.trim() || Object.keys(scopeF).length)
    ? { q: scopeQ.trim() || undefined, filters: scopeF } : undefined;
  const draft: StrRequest | null = source === 'list' ? (listId ? { list_id: Number(listId), scope } : null) : termList.length ? { terms: termList, scope } : null;

  const report = useQuery({
    queryKey: qk.sub(cid, 'x-str', req),
    queryFn: () => xapi.searchTermReport(cid, req!),
    enabled: !!req,
    staleTime: 0,
  });
  const rep: StrReport | undefined = report.data;
  const rows: StrRow[] = rep?.terms ?? [];
  const custodians = useMemo(() => {
    const s = new Map<string, number>();
    (rep?.totals.by_custodian ?? []).forEach((c) => s.set(c.name, c.items));
    rows.forEach((r) => r.by_custodian.forEach((c) => { if (!s.has(c.name)) s.set(c.name, 0); }));
    return [...s.keys()];
  }, [rep, rows]);
  const maxCust = Math.max(1, ...rows.flatMap((r) => r.by_custodian.map((c) => c.items)));
  const maxItems = Math.max(1, ...rows.map((r) => r.items));

  const exportFile = async (fmt: 'csv' | 'html') => {
    if (!req) return;
    const name = stampedName('search-term-report', fmt, cs?.name);
    const url = xapi.searchTermReportUrl(cid, fmt, req);
    if (fmt === 'html' && !bridge()) { window.open(url, '_blank', 'noopener'); return; }
    await saveApiFile(fmt === 'html' ? `${url}${url.includes('?') ? '&' : '?'}download=1` : url, name, fmt === 'csv' ? 'CSV file (*.csv)' : 'HTML document (*.html)', notify);
  };

  const defs = rep?.definitions?.length ? rep.definitions : FALLBACK_DEFS;
  const listName = (rep?.source as { name?: string } | undefined)?.name;

  return (
    <div className="xa-page ui-scroll">
      <PageHeader
        title="Search term report"
        subtitle="Items, hits, unique items and family counts per search term — for disclosure negotiations and court reports."
        actions={
          <>
            <Button leadingIcon={<Download size={15} />} onClick={() => exportFile('csv')} disabled={!rep}>Export CSV</Button>
            <Button leadingIcon={<FileText size={15} />} onClick={() => exportFile('html')} disabled={!rep}>Export HTML</Button>
          </>
        }
      />

      <Card className="xa-str-setup" padding="md">
        <div className="xa-str-setup__grid">
          <div className="xa-field">
            <span className="xa-field__label">Terms</span>
            <PillTabs aria-label="Term source" size="sm" value={source} onChange={(v) => setSource(v as 'list' | 'terms')}
              items={[{ id: 'list', label: 'Keyword list', count: lists.data?.length ?? undefined, disabled: !lists.data?.length }, { id: 'terms', label: 'Ad-hoc terms' }]} />
            {source === 'list' ? (
              lists.data?.length ? (
                <div className="xa-field__row">
                  <PillSelect label="Keyword list" value={listId} onChange={setListId}
                    options={lists.data.map((l) => ({ value: String(l.id), label: `${l.name} · ${l.terms.length} terms` }))} />
                  <span className="xa-field__help">Uses the hits stored when the list was last run{(() => { const l = lists.data.find((x) => String(x.id) === listId); return l?.last_run ? ` (${fmtDate(l.last_run, { seconds: false })})` : ''; })()}.</span>
                </div>
              ) : <span className="xa-field__help">No keyword lists in this case — use ad-hoc terms or create a list on the Keywords page.</span>
            ) : (
              <>
                <textarea className="xa-input xa-textarea ui-mono" rows={5} value={terms} onChange={(e) => setTerms(e.target.value)}
                  placeholder={'invoice\nKPCU*\n"Jebel Ali"\n/AULU\\d{7}/'} aria-label="Search terms, one per line" spellCheck={false} />
                <span className="xa-field__help">One term per line. <span className="ui-mono">*</span> for prefix/suffix, <span className="ui-mono">/…/</span> for a regular expression. Evaluated now, not stored.</span>
              </>
            )}
          </div>
          <div className="xa-field">
            <span className="xa-field__label">Scope</span>
            <PillTabs aria-label="Scope" size="sm" value={scopeMode} onChange={(v) => setScopeMode(v as 'case' | 'query')}
              items={[{ id: 'case', label: 'Entire case' }, { id: 'query', label: 'Search query' }]} />
            {scopeMode === 'query' ? (
              <>
                <input className="xa-input ui-mono" value={scopeQ} onChange={(e) => setScopeQ(e.target.value)} placeholder='custodian:"Ravi Mehta" ext:pdf' aria-label="Scope query" spellCheck={false} />
                <span className="xa-field__help">
                  Only items matching this Analyse query are counted.{Object.keys(scopeF).length ? <> Filters from Analyse: <b>{Object.keys(scopeF).join(', ')}</b> <button type="button" className="xa-linkbtn" onClick={() => setScopeF({})}>remove</button></> : null}
                </span>
              </>
            ) : <span className="xa-field__help">All items of the case except folders.</span>}
          </div>
          <div className="xa-str-setup__run">
            <Button variant="primary" leadingIcon={<Play size={15} />} disabled={!draft} loading={report.isFetching} onClick={() => setReq(draft ? { ...draft } : null)}>Run report</Button>
          </div>
        </div>
      </Card>

      {!req ? (
        <Card><EmptyState icon={<Sigma size={22} />} title="Choose terms and run the report" description="Pick a keyword list or type ad-hoc terms. The report can be exported as CSV or as a printable HTML page with the case header." /></Card>
      ) : report.isLoading ? (
        <Card><SkeletonGroup label="Computing report"><Skeleton lines={6} /></SkeletonGroup></Card>
      ) : report.isError ? (
        <Card><EmptyState icon={<Sigma size={22} />} title="The report could not be computed" description={(report.error as Error).message} /></Card>
      ) : rep ? (
        <>
          <div className="xa-str-stats">
            <Card padding="md"><StatNumber value={fmtNum(rep.totals.items_any)} size="l" label="items hit by any term" labelPosition="below" /></Card>
            <Card padding="md"><StatNumber value={fmtNum(rep.totals.with_family)} size="l" label="items incl. family" labelPosition="below" /></Card>
            <Card padding="md"><StatNumber value={fmtNum(rep.totals.hits ?? rows.reduce((n, r) => n + r.hits, 0))} size="l" label="hits" labelPosition="below" /></Card>
            <Card padding="md"><StatNumber value={fmtNum(rep.items_in_scope ?? 0)} size="l" label="items in scope" labelPosition="below" /></Card>
          </div>
          <Card
            title={listName ? `Keyword list “${listName}”` : `${rows.length} ad-hoc ${rows.length === 1 ? 'term' : 'terms'}`}
            subtitle={<>{rep.scope_description ?? 'Entire case'} · generated {fmtDate(rep.generated_at)}{rep.tool ? ` · ${rep.tool.name} ${rep.tool.version}` : ''}</>}
            padding="md"
          >
            <div className="xa-tablewrap ui-scroll">
              <table className="xa-table">
                <thead>
                  <tr>
                    <th scope="col">Term</th>
                    <th scope="col" className="is-num">Items</th>
                    <th scope="col" className="is-num">Hits</th>
                    <th scope="col" className="is-num">Unique items</th>
                    <th scope="col" className="is-num">Items incl. family</th>
                    <th scope="col" className="xa-col-cust">
                      By custodian
                      <span className="xa-cust-legend">{custodians.map((c, i) => <span key={c}><i style={{ background: `var(--series-${(i % 8) + 1})` }} />{c}</span>)}</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.term} className={cx(r.error && 'has-error')}>
                      <th scope="row">
                        <button type="button" className="xa-termbtn ui-mono" title="Open the items in Analyse"
                          onClick={() => nav(analyseHref(cid, r.keyword_id ? { filters: { keyword: [r.keyword_id] } } : { q: r.is_regex ? '' : r.term }))}>
                          {r.display ?? r.term}
                        </button>
                        {r.case_sensitive && <span className="xa-termflag">Aa</span>}
                        {r.error && <div className="xa-error-text ui-small">{r.error}</div>}
                      </th>
                      <td className="is-num">
                        <span className="xa-numbar"><span style={{ width: `${(r.items / maxItems) * 100}%` }} /></span>
                        {fmtNum(r.items)}
                      </td>
                      <td className="is-num">{fmtNum(r.hits)}</td>
                      <td className="is-num">{fmtNum(r.unique_items)}</td>
                      <td className="is-num">{fmtNum(r.items_with_family)}</td>
                      <td><CustodianBars rows={r.by_custodian} custodians={custodians} max={maxCust} /></td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr>
                    <th scope="row">Total (any term)</th>
                    <td className="is-num">{fmtNum(rep.totals.items_any)}</td>
                    <td className="is-num">{fmtNum(rep.totals.hits ?? rows.reduce((n, r) => n + r.hits, 0))}</td>
                    <td className="is-num ui-muted">—</td>
                    <td className="is-num">{fmtNum(rep.totals.with_family)}</td>
                    <td><CustodianBars rows={rep.totals.by_custodian ?? []} custodians={custodians} max={Math.max(1, ...(rep.totals.by_custodian ?? []).map((c) => c.items))} /></td>
                  </tr>
                </tfoot>
              </table>
            </div>
            <dl className="xa-defs">
              {defs.map((d) => (<div key={d.column}><dt>{d.column}</dt><dd>{d.definition}</dd></div>))}
            </dl>
          </Card>
        </>
      ) : null}
    </div>
  );
}
