import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { KeyRound, Play, Plus, Trash2, Pencil, LoaderCircle } from 'lucide-react';
import { api } from '../api/client';
import type { KeywordList } from '../api/types';
import { fmtDate, fmtNum, pct } from '../lib/format';
import { qk, useCaseId, useTrackJob } from '../lib/hooks';
import { analyseHref } from '../lib/searchState';
import { useTip } from '../components/charts';
import { Empty, Modal, Progress, SkeletonRows, useToast } from '../components/ui';

function ListEditor({ initial, onClose, onSaved }: { initial?: KeywordList; onClose: () => void; onSaved: (jobId?: number) => void }) {
  const cid = useCaseId();
  const [name, setName] = useState(initial?.name ?? '');
  const [terms, setTerms] = useState(initial ? initial.terms.map((t) => (t.case_sensitive ? `case:${t.term}` : t.term)).join('\n') : '');
  const m = useMutation({
    mutationFn: () => (initial ? api.updateKeywordList(cid, initial.id, { name, terms }) : api.createKeywordList(cid, { name, terms })),
    onSuccess: (l) => onSaved(l.job_id),
  });
  const n = terms.split('\n').filter((s) => s.trim()).length;
  return (
    <Modal title={initial ? `Edit “${initial.name}”` : 'New keyword list'} onClose={onClose} width={620}
      footer={<><span className="faint small" style={{ marginRight: 'auto' }}>{n} term{n === 1 ? '' : 's'} · the list is scanned against all items automatically</span>
        <button className="btn" onClick={onClose}>Cancel</button>
        <button className="btn primary" disabled={!name.trim() || !n || m.isPending} onClick={() => m.mutate()}>{m.isPending ? 'Saving…' : 'Save & run'}</button></>}>
      <label className="field">List name<input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Drugs & logistics" /></label>
      <label className="field">Terms — one per line
        <textarea className="textarea" rows={10} value={terms} onChange={(e) => setTerms(e.target.value)} placeholder={'cocaine\nshipment\n"bank transfer"\npallet*\n/bc1q[a-z0-9]{20,}/\ncase:HLX'} />
      </label>
      <div className="small muted" style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: '4px 14px', background: 'var(--panel-2)', padding: 10, borderRadius: 8, border: '1px solid var(--border)' }}>
        <code>word</code><span>case-insensitive word match</span>
        <code>"two words"</code><span>exact phrase</span>
        <code>transf*</code><span>prefix</span>
        <code>/regex/</code><span>regular expression, e.g. <code>/\b\d{'{'}4{'}'}[ -]?\d{'{'}4{'}'}\b/</code></span>
        <code>case:Term</code><span>case-sensitive match</span>
      </div>
    </Modal>
  );
}

function Matrix({ listId }: { listId: number | null }) {
  const cid = useCaseId();
  const nav = useNavigate();
  const { node, show, hide } = useTip();
  const { data, isLoading } = useQuery({ queryKey: qk.sub(cid, 'keyword-matrix', listId), queryFn: () => api.keywordMatrix(cid, listId ?? undefined) });
  if (isLoading) return <SkeletonRows n={6} />;
  if (!data || !data.terms.length) return <Empty title="No hits yet">Run a keyword list to populate the matrix.</Empty>;
  if (!data.columns.length) return <Empty title="No hits">None of the terms matched any item.</Empty>;
  const max = Math.max(1, ...data.cells.flat());
  return (
    <div style={{ overflow: 'auto' }}>
      <table className="matrix">
        <thead>
          <tr><th />{data.columns.map((c) => <th key={c} className="colh"><div>{c}</div></th>)}<th className="colh"><div>Total</div></th></tr>
        </thead>
        <tbody>
          {data.terms.map((t, ri) => (
            <tr key={t.id}>
              <th style={{ textAlign: 'right' }} className="mono">{t.term}</th>
              {data.columns.map((c, ci) => {
                const v = data.cells[ri]?.[ci] ?? 0;
                const k = v / max;
                return (
                  <td key={c} className={`cell ${v ? '' : 'z'}`}
                    style={v ? { background: `color-mix(in srgb, var(--s1) ${Math.round(18 + k * 72)}%, var(--panel-2))`, color: k > 0.5 ? '#fff' : 'var(--text)' } : { background: 'var(--panel-2)' }}
                    onMouseMove={(e) => show(e, <><b className="mono">{t.term}</b> in <b>{c}</b>: {fmtNum(v)} items{v ? ' — click to open' : ''}</>)} onMouseLeave={hide}
                    onClick={() => v && nav(analyseHref(cid, { filters: { keyword: [t.id], category: [c] } }))}>{v || '·'}</td>
                );
              })}
              <td className="tot"><a href="#" onClick={(e) => { e.preventDefault(); nav(analyseHref(cid, { filters: { keyword: [t.id] } })); }}>{fmtNum(data.row_totals[ri] ?? 0)}</a></td>
            </tr>
          ))}
          <tr><th style={{ textAlign: 'right' }} className="faint">Total</th>{data.col_totals.map((v, i) => <td key={i} className="tot">{fmtNum(v)}</td>)}<td /></tr>
        </tbody>
      </table>
      <div className="faint small" style={{ marginTop: 8 }}>Cells = distinct items with ≥1 hit for the term in that category. Darker = more items. Click a cell to open those items.</div>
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
  const running = !!jobId && job.data && (job.data.status === 'running' || job.data.status === 'queued');

  return (
    <div className="page">
      <div className="page-h"><h1>Keyword lists</h1><span className="sub">Scan every item for watch-list terms; see where they hit.</span>
        <div style={{ flex: 1 }} /><button className="btn primary" onClick={() => setEditing('new')}><Plus size={14} /> New list</button></div>
      {running && job.data && (
        <div className="card" style={{ padding: 12, marginBottom: 12 }}>
          <div className="row small"><LoaderCircle size={14} className="spin" color="var(--accent)" /> <b>Scanning keywords</b> <span className="muted">{job.data.message}</span><span style={{ marginLeft: 'auto' }}>{fmtNum(job.data.done)} / {fmtNum(job.data.total)}</span></div>
          <div style={{ marginTop: 8 }}><Progress value={pct(job.data.done, job.data.total)} indeterminate={!job.data.total} /></div>
        </div>
      )}
      {isLoading ? <SkeletonRows /> : !lists?.length ? (
        <div className="card"><Empty icon={<KeyRound size={22} />} title="No keyword lists" action={<button className="btn primary" onClick={() => setEditing('new')}><Plus size={14} /> Create a list</button>}>
          Create a list of terms (words, phrases, prefixes or regular expressions). Every item is scanned and hits are counted per term and category.
        </Empty></div>
      ) : (
        <div className="kw-layout">
          <div className="card" style={{ overflow: 'hidden' }}>
            {lists.map((l) => (
              <div key={l.id} className={`kw-list ${l.id === sel ? 'active' : ''}`} onClick={() => setSel(l.id)}>
                <div className="row"><b className="grow">{l.name}</b><span className="badge info">{fmtNum(l.items)} items</span></div>
                <div className="faint tiny" style={{ marginTop: 2 }}>{l.terms.length} terms · last run {fmtDate(l.last_run, { seconds: false })}</div>
              </div>
            ))}
          </div>
          <div className="col" style={{ gap: 14 }}>
            {cur && (
              <div className="card">
                <div className="card-h">{cur.name}
                  <div style={{ flex: 1 }} />
                  <button className="btn sm" onClick={() => nav(analyseHref(cid, { filters: { keyword_list: [cur.id] }, sort: { field: 'hits', dir: 'desc' } }))}>Open all hits</button>
                  <button className="btn sm" disabled={!!running} onClick={() => run.mutate(cur.id)}><Play size={12} /> Run</button>
                  <button className="btn sm icon" title="Edit" onClick={() => setEditing(cur)}><Pencil size={12} /></button>
                  <button className="btn sm icon danger" title="Delete" onClick={() => confirm(`Delete keyword list “${cur.name}”?`) && del.mutate(cur.id)}><Trash2 size={12} /></button>
                </div>
                <div className="card-b" style={{ padding: '8px 0 4px' }}>
                  <table className="tbl">
                    <thead><tr><th>Term</th><th>Type</th><th className="num">Items</th><th className="num">Hits</th><th style={{ width: '35%' }} /></tr></thead>
                    <tbody>{cur.terms.map((t) => {
                      const mx = Math.max(1, ...cur.terms.map((x) => x.items));
                      return (
                        <tr key={t.id} className="click" onClick={() => nav(analyseHref(cid, { filters: { keyword: [t.id] }, sort: { field: 'hits', dir: 'desc' } }))}>
                          <td className="mono">{t.term}</td>
                          <td>{t.is_regex ? <span className="badge">regex</span> : t.case_sensitive ? <span className="badge">case</span> : <span className="faint small">text</span>}</td>
                          <td className="num">{fmtNum(t.items)}</td><td className="num">{fmtNum(t.hits)}</td>
                          <td><div style={{ height: 8, width: `${(t.items / mx) * 100}%`, background: 'var(--s1)', borderRadius: '0 4px 4px 0', minWidth: t.items ? 2 : 0 }} /></td>
                        </tr>
                      );
                    })}</tbody>
                  </table>
                </div>
              </div>
            )}
            <div className="card">
              <div className="card-h">Keyword × category matrix <span className="sub">{cur ? cur.name : 'all lists'}</span></div>
              <div className="card-b"><Matrix listId={sel} /></div>
            </div>
          </div>
        </div>
      )}
      {editing && <ListEditor initial={editing === 'new' ? undefined : editing} onClose={() => setEditing(null)}
        onSaved={(j) => { setEditing(null); refresh(); if (j) setJobId(j); toast('success', 'Keyword list saved', 'Scanning all items…'); }} />}
    </div>
  );
}
