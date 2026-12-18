import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { FileBarChart2, KeyRound, LoaderCircle, Play, Plus, Trash2 } from 'lucide-react';
import { api } from '../api/client';
import type { KeywordList } from '../api/types';
import { fmtDate, fmtNum, pct } from '../lib/format';
import { qk, useCaseId, useTrackJob } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { heatLevel, useTip } from '../components/charts';
import { useToast } from '../components/ui';
import {
  Badge, Button, Card, Dialog, EmptyState, IconButton, ProgressLine, Skeleton, SkeletonGroup, StatNumber, StripedProgress, cx,
} from '../ui';
import { Field, Page, PageHead, TextArea, TextInput } from './screenKit';
import { XlsxButton } from '../features/exports';
import './Keywords.css';

function ListEditor({ initial, onClose, onSaved }: { initial?: KeywordList; onClose: () => void; onSaved: (jobId?: number) => void }) {
  const cid = useCaseId();
  const [name, setName] = useState(initial?.name ?? '');
  const [terms, setTerms] = useState(initial ? initial.terms.map((t) => `${t.case_sensitive ? 'case:' : ''}${t.is_regex ? `/${t.term}/` : t.term}`).join('\n') : '');
  const m = useMutation({
    mutationFn: () => (initial ? api.updateKeywordList(cid, initial.id, { name, terms }) : api.createKeywordList(cid, { name, terms })),
    onSuccess: (l) => onSaved(l.job_id),
  });
  const n = terms.split('\n').filter((s) => s.trim()).length;
  return (
    <Dialog open size="lg" onClose={onClose} title={initial ? `Edit “${initial.name}”` : 'New keyword list'}
      description="Every item in the case is scanned for these terms; hits are counted per term and category."
      footer={<>
        <span className="kw-ed__count ui-tnum">{n} term{n === 1 ? '' : 's'}</span>
        <Button variant="secondary" onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={m.isPending} disabled={!name.trim() || !n || m.isPending} onClick={() => m.mutate()}>{m.isPending ? 'Saving…' : 'Save & run'}</Button>
      </>}>
      <Field label="List name"><TextInput autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Drugs & logistics" /></Field>
      <Field label="Terms — one per line">
        <TextArea rows={10} value={terms} onChange={(e) => setTerms(e.target.value)} spellCheck={false}
          placeholder={'cocaine\nshipment\n"bank transfer"\npallet*\n/bc1q[a-z0-9]{20,}/\ncase:HLX'} />
      </Field>
      <div className="kw-syntax">
        <code>word</code><span>case-insensitive word match</span>
        <code>"two words"</code><span>exact phrase</span>
        <code>transf*</code><span>prefix</span>
        <code>/regex/</code><span>regular expression, e.g. <code>/\b\d{'{'}4{'}'}[ -]?\d{'{'}4{'}'}\b/</code></span>
        <code>case:Term</code><span>case-sensitive match</span>
      </div>
    </Dialog>
  );
}

/** Keyword × category matrix as rounded heat tiles (lavender ramp) with row and column totals. */
function Matrix({ listId }: { listId: number | null }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const { node, show, hide } = useTip();
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'keyword-matrix', listId), queryFn: () => api.keywordMatrix(cid, listId ?? undefined) });
  if (isLoading) return <SkeletonGroup><Skeleton variant="rect" height={220} /></SkeletonGroup>;
  if (!data || !data.terms.length) return <EmptyState size="sm" title="No hits yet" description="Run a keyword list to populate the matrix." />;
  if (!data.columns.length) return <EmptyState size="sm" title="No hits" description="None of the terms matched any item." />;
  const max = Math.max(1, ...data.cells.flat());
  const cols = `minmax(150px, 220px) repeat(${data.columns.length}, minmax(58px, 1fr)) 72px`;
  return (
    <div className="kw-matrix-wrap ui-scroll">
      <div className="kw-matrix" role="table" aria-label="Keyword by category matrix: distinct items per term and category" style={{ gridTemplateColumns: cols }}>
        <div role="row" className="kw-matrix__row kw-matrix__head">
          <span role="columnheader" className="kw-matrix__corner ui-micro">Term</span>
          {data.columns.map((c) => <span role="columnheader" key={c} className="kw-matrix__colh" title={c}>{c}</span>)}
          <span role="columnheader" className="kw-matrix__colh kw-matrix__tot ui-micro">Total</span>
        </div>
        {data.terms.map((t, ri) => (
          <div role="row" key={t.id} className="kw-matrix__row">
            <span role="rowheader" className="kw-matrix__term ui-mono" title={t.term}>{t.term}</span>
            {data.columns.map((c, ci) => {
              const v = data.cells[ri]?.[ci] ?? 0;
              const lvl = heatLevel(v, max);
              return (
                <span role="cell" key={c} className="kw-matrix__cell">
                  {v ? (
                    <button type="button" className={`kw-tile kw-tile--l${lvl}`} aria-label={`${t.term} in ${c}: ${v} items — open`}
                      onMouseMove={(e) => show(e, <><b className="ui-mono">{t.term}</b> in <b>{c}</b><div className="xs-tip__sub">{fmtNum(v)} item{v === 1 ? '' : 's'} · click to open</div></>)} onMouseLeave={hide}
                      onClick={() => nav(analyseHref(cid, { filters: { keyword: [t.id], category: [c] } }))}>{fmtNum(v)}</button>
                  ) : <span className="kw-tile kw-tile--empty" aria-label={`${t.term} in ${c}: 0 items`}>·</span>}
                </span>
              );
            })}
            <span role="cell" className="kw-matrix__cell">
              <button type="button" className="kw-total" disabled={!data.row_totals[ri]} title="Open every item hit by this term"
                onClick={() => nav(analyseHref(cid, { filters: { keyword: [t.id] } }))}>{fmtNum(data.row_totals[ri] ?? 0)}</button>
            </span>
          </div>
        ))}
        <div role="row" className="kw-matrix__row kw-matrix__foot">
          <span role="rowheader" className="kw-matrix__term ui-micro">Total</span>
          {data.col_totals.map((v, i) => <span role="cell" key={i} className="kw-matrix__colsum ui-tnum">{fmtNum(v)}</span>)}
          <span role="cell" />
        </div>
      </div>
      <div className="kw-matrix__legend">
        <span>Tiles = distinct items with ≥1 hit for the term in that category. Click a tile to open those items.</span>
        <span className="kw-ramp" aria-hidden="true">fewer{[1, 2, 3, 4, 5].map((l) => <i key={l} className={`kw-tile--l${l}`} />)}more</span>
      </div>
      {node}
    </div>
  );
}

export default function Keywords() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const { data: lists, isLoading } = useQuery({ queryKey: qk.sub(cid, 'keyword-lists'), queryFn: () => api.keywordLists(cid) });
  const { data: cs } = useQuery({ queryKey: qk.sub(cid, 'detail'), queryFn: () => api.getCase(cid) });
  const [sel, setSel] = useState<number | null>(null);
  const [editing, setEditing] = useState<KeywordList | 'new' | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useTrackJob(jobId);
  useEffect(() => { if (sel == null && lists?.length) setSel(lists[0].id); }, [lists, sel]);
  const refresh = () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && ['keyword-lists', 'keyword-matrix', 'search', 'overview'].includes(String(q.queryKey[2])) });
  useEffect(() => { if (job.data && job.data.status !== 'running' && job.data.status !== 'queued') { refresh(); if (job.data.status === 'done') toast('success', 'Keyword scan complete'); setJobId(null); } }, [job.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = useMutation({ mutationFn: (id: number) => api.runKeywordList(cid, id), onSuccess: (r) => setJobId(r.job_id) });
  const del = useMutation({ mutationFn: (id: number) => api.deleteKeywordList(cid, id), onSuccess: () => { setSel(null); refresh(); } });
  const cur = lists?.find((l) => l.id === sel) ?? null;
  const running = !!jobId && !!job.data && (job.data.status === 'running' || job.data.status === 'queued');
  const maxItems = useMemo(() => Math.max(1, ...(cur?.terms.map((t) => t.items) ?? [0])), [cur]);
  const caseItems = cs?.items ?? 0;

  return (
    <Page className="kw-page">
      <PageHead title="Keyword lists" subtitle="Scan every item for watch-list terms; see where they hit."
        actions={<Button variant="primary" leadingIcon={<Plus />} onClick={() => setEditing('new')}>New list</Button>} />

      {running && job.data && (
        <Card padding="sm" className="kw-job" aria-live="polite">
          <div className="xs-row">
            <LoaderCircle size={16} className="xs-spin" aria-hidden="true" />
            <b>Scanning keywords</b>
            <span className="xs-muted xs-grow ui-ellipsis">{job.data.message}</span>
            <span className="ui-tnum xs-muted">{fmtNum(job.data.done)} / {fmtNum(job.data.total)}</span>
          </div>
          <StripedProgress tone="lavender" height={14} animated label="Keyword scan progress"
            value={job.data.total ? pct(job.data.done, job.data.total) : undefined} />
        </Card>
      )}

      {isLoading ? (
        <SkeletonGroup className="kw-lists"><Skeleton variant="card" height={180} /><Skeleton variant="card" height={180} /></SkeletonGroup>
      ) : !lists?.length ? (
        <Card>
          <EmptyState icon={<KeyRound />} title="No keyword lists"
            description="Create a list of terms (words, phrases, prefixes or regular expressions). Every item is scanned and hits are counted per term and category."
            actions={<Button variant="primary" leadingIcon={<Plus />} onClick={() => setEditing('new')}>Create a list</Button>} />
        </Card>
      ) : (
        <>
          <div className="kw-lists" role="listbox" aria-label="Keyword lists" aria-orientation="horizontal">
            {lists.map((l) => {
              const hits = l.terms.reduce((s, t) => s + t.hits, 0);
              const on = l.id === sel;
              return (
                <Card key={l.id} as="div" role="option" aria-selected={on} tabIndex={0} interactive
                  className={cx('kw-listcard', on && 'is-selected')} onClick={() => setSel(l.id)}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setSel(l.id); } }}
                  eyebrow={`${l.terms.length} term${l.terms.length === 1 ? '' : 's'} · last run ${fmtDate(l.last_run, { seconds: false })}`}
                  title={l.name}>
                  <div className="kw-listcard__stats">
                    <StatNumber size="l" value={fmtNum(l.items)} label="items hit" />
                    <StatNumber size="m" value={fmtNum(hits)} label="total hits" />
                  </div>
                  {caseItems > 0 && (
                    <ProgressLine tone="lavender" value={l.items} max={caseItems} label="Share of case items"
                      valueText={`${Math.round(pct(l.items, caseItems))}% of ${fmtNum(caseItems)}`} />
                  )}
                </Card>
              );
            })}
          </div>

          {cur && (
            <Card className="kw-terms" title={cur.name}
              subtitle={`${cur.terms.length} terms · ${fmtNum(cur.items)} distinct items hit · last run ${fmtDate(cur.last_run, { seconds: false })}`}
              action={<>
                <Button size="sm" variant="secondary" onClick={() => nav(analyseHref(cid, { filters: { keyword_list: [cur.id] }, sort: { field: 'hits', dir: 'desc' } }))}>Open all hits</Button>
                <Button size="sm" variant="secondary" leadingIcon={<FileBarChart2 />}
                  onClick={() => nav(`/cases/${encodeURIComponent(cid)}/search-terms?list_id=${cur.id}`)}>Search term report</Button>
                <XlsxButton cid={cid} kind="search_terms" variant="secondary" label="Excel" params={{ list_id: cur.id }}
                  title="Search term report for this list (items, hits, unique, family, by custodian and category) to Excel" />
                <IconButton label={running ? 'Scan running…' : 'Run list again'} variant="soft" size="sm" disabled={running}
                  icon={running ? <LoaderCircle size={16} className="xs-spin" /> : <Play size={16} strokeWidth={1.75} />} onClick={() => run.mutate(cur.id)} />
                <IconButton glyph="edit" label="Edit list" size="sm" onClick={() => setEditing(cur)} />
                <IconButton label="Delete list" size="sm" icon={<Trash2 size={16} strokeWidth={1.75} />} className="kw-del"
                  onClick={() => confirm(`Delete keyword list “${cur.name}”?`) && del.mutate(cur.id)} />
              </>}>
              <div className="kw-termhead ui-micro" aria-hidden="true">
                <span>Term</span><span>Items with a hit</span><span className="kw-num">Items</span><span className="kw-num">Hits</span>
              </div>
              <div className="kw-termlist" role="list">
                {cur.terms.map((t) => (
                  <button type="button" role="listitem" key={t.id} className="kw-term"
                    title={`Open the ${fmtNum(t.items)} items that hit “${t.term}”`}
                    onClick={() => nav(analyseHref(cid, { filters: { keyword: [t.id] }, sort: { field: 'hits', dir: 'desc' } }))}>
                    <span className="kw-term__name">
                      <span className="ui-mono ui-ellipsis">{t.term}</span>
                      {t.is_regex && <Badge size="sm" tone="lavender" variant="soft">regex</Badge>}
                      {t.case_sensitive && <Badge size="sm" tone="neutral" variant="soft">case</Badge>}
                    </span>
                    {t.items > 0
                      ? <StripedProgress tone="lavender" height={10} showValue={false} value={t.items} max={maxItems} label={`${t.term}: ${t.items} items`} />
                      : <span className="kw-term__none">no hits</span>}
                    <span className="kw-num ui-tnum">{fmtNum(t.items)}</span>
                    <span className="kw-num ui-tnum kw-term__hits">{fmtNum(t.hits)}</span>
                  </button>
                ))}
              </div>
            </Card>
          )}

          <Card title="Keyword × category matrix" subtitle={cur ? cur.name : 'all lists'}>
            <Matrix listId={sel} />
          </Card>
        </>
      )}
      {editing && <ListEditor initial={editing === 'new' ? undefined : editing} onClose={() => setEditing(null)}
        onSaved={(j) => { setEditing(null); refresh(); if (j) setJobId(j); toast('success', 'Keyword list saved', 'Scanning all items…'); }} />}
    </Page>
  );
}
