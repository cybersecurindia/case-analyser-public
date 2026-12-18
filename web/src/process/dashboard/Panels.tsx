// Dashboard panels (v2): one accurate item-status breakdown, problems grouped by reason (+ retry with new
// settings), compact evidence rows, compact categories with an "Unknown" breakdown.
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CircleCheck, FileCheck2, FileQuestion, RotateCw, ScrollText, TriangleAlert } from 'lucide-react';
import { Avatar, Badge, Button, Card, Checkbox, Dialog, EmptyState, IconButton, Menu } from '../../ui';
import { iconFor } from '../../components/CategoryIcon';
import { displayPath, fmtBytes, fmtNum } from '../../lib/format';
import { papi, type ProblemGroup, type ProcEvidence, type ProcStatus, type ProcTotals, type RetryOptions, type StatusKey } from '../api';
import { ItemStatusBadge, NumField, RunBadge, STATUS_HELP, STATUS_LABEL, TextArea, fmtSecs, jobState, problemCount } from '../bits';
import { useNotify } from '../notify';
import { exportExceptionReport } from '../report';
import type { ExceptionFormat } from '../api';

export type IssueFilter = { status?: string; evidence_id?: number; reason?: string };

/** Percentage that never rounds a non-zero share to 0 % and never shows 100 % while anything else exists. */
export function pctText(n: number, total: number): string {
  if (!total || !n) return '0%';
  if (n >= total) return '100%';
  const v = (n / total) * 100;
  if (v < 0.1) return '<0.1%';
  if (v >= 99.95) return '99.9%';
  return `${v.toFixed(1)}%`;
}

// ------------------------------------------------------------------ status breakdown
const SEG_ORDER: (StatusKey | 'pending')[] = ['ok', 'limit', 'encrypted', 'corrupt', 'unsupported', 'error', 'pending'];
const SEG_LABEL: Record<string, string> = { ...STATUS_LABEL, corrupt: 'Damaged / corrupt', pending: 'Not processed yet' };

export function StatusBreakdown({ totals, scopeLabel, onPick }: {
  totals: ProcTotals; scopeLabel: string; onPick: (f: IssueFilter) => void;
}) {
  const by = totals.by_status;
  const vals: Record<string, number> = { ...by, pending: totals.pending || 0 };
  const total = SEG_ORDER.reduce((a, k) => a + (vals[k] || 0), 0);
  const problems = problemCount(by);
  const shown = SEG_ORDER.filter((k) => k !== 'pending' || vals.pending > 0);
  return (
    <Card padding="md" className="pp-sb" title="Item status"
      subtitle={<>{scopeLabel} · {fmtNum(total)} files{problems ? <> · <b className="pp-warntext">{fmtNum(problems)} not fully examined</b></> : ' · all processed normally'}</>}>
      <div className="pp-sb__bar" role="img" aria-label={shown.map((k) => `${SEG_LABEL[k]} ${fmtNum(vals[k] || 0)} (${pctText(vals[k] || 0, total)})`).join(', ')}>
        {total === 0 ? <span className="pp-sb__seg is-empty" style={{ flex: '1 0 0' }} /> : shown.filter((k) => vals[k] > 0).map((k) => (
          <span key={k} className={`pp-sb__seg is-${k}`} style={{ flex: `${vals[k]} 0 0` }} title={`${SEG_LABEL[k]}: ${fmtNum(vals[k])} (${pctText(vals[k], total)})`} />
        ))}
      </div>
      <div className="pp-sb__legend">
        {shown.map((k) => {
          const n = vals[k] || 0;
          const clickable = k !== 'ok' && k !== 'pending' && n > 0;
          const inner = (
            <>
              <span className={`pp-sb__sw is-${k}`} aria-hidden="true" />
              <span className="pp-sb__lab">{SEG_LABEL[k]}</span>
              <b className="pp-sb__n ui-tnum">{fmtNum(n)}</b>
              <span className="pp-sb__pct ui-tnum">{pctText(n, total)}</span>
            </>
          );
          return clickable
            ? <button key={k} type="button" className={`pp-sb__item is-${k} is-click`} onClick={() => onPick({ status: k })} title={`${STATUS_HELP[k]} — click to list these items`}>{inner}</button>
            : <div key={k} className={`pp-sb__item is-${k} ${n ? '' : 'is-zero'}`} title={STATUS_HELP[k] || ''}>{inner}</div>;
        })}
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ problems by reason
export function ProblemsSummary({ cid, scopeIds, scopeLabel, active, evidence, onIssues }: {
  cid: string; scopeIds: number[] | null; scopeLabel: string; active: boolean; evidence: ProcEvidence[];
  onIssues: (f: IssueFilter) => void;
}) {
  const q = useQuery({
    queryKey: ['psummary', cid, scopeIds?.join(',') ?? 'all'],
    queryFn: () => papi.problemSummary(cid, scopeIds),
    refetchInterval: active ? 5000 : false,
    meta: { silent: true },
  });
  const [all, setAll] = useState(false);
  const [retry, setRetry] = useState<{ groups: ProblemGroup[]; fixed: boolean } | null>(null);
  const groups = q.data?.groups || [];
  const retryable = groups.filter((g) => g.retry.length > 0);
  const visible = all ? groups : groups.slice(0, 5);
  const evName = (id: number) => evidence.find((e) => e.id === id)?.label || `#${id}`;
  return (
    <Card padding="md" className="pp-ps" title="Problems by reason"
      subtitle={q.data ? (q.data.total ? `${scopeLabel} · ${fmtNum(q.data.total)} items in ${groups.length} reason${groups.length === 1 ? '' : 's'} — recorded in the case, not skipped` : `${scopeLabel} · no problem items`) : 'Loading…'}
      action={<span className="pp-ps__acts">
        <ExceptionReportButton cid={cid} active={active} />
        {retryable.length > 0 && (
          <Button variant="secondary" size="sm" leadingIcon={<RotateCw size={14} />} disabled={active} title={active ? 'Available when processing has finished' : 'Re-process problem items in place with higher limits or passwords'}
            onClick={() => setRetry({ groups: retryable, fixed: false })}>Retry with new settings…</Button>
        )}
      </span>}>
      {q.isLoading ? <div className="ui-small ui-muted">Loading…</div> : groups.length === 0 ? (
        <div className="pp-okline"><CircleCheck size={18} className="pp-ok" /><span>No limit-reached, encrypted, damaged, unsupported or failed items.</span></div>
      ) : (
        <div className="pp-ps__list">
          {visible.map((g) => (
            <div key={g.key} className={`pp-ps__row is-${g.status}`}>
              <div className="pp-ps__head">
                <ItemStatusBadge status={g.status} />
                <span className="pp-ps__title" title={g.title}>{g.title}</span>
                <span className="pp-ps__count ui-tnum">{fmtNum(g.count)}<span className="ui-muted"> item{g.count === 1 ? '' : 's'}{g.bytes ? ` · ${fmtBytes(g.bytes)}` : ''}</span></span>
                <span className="pp-ps__actions">
                  <Button variant="ghost" size="sm" onClick={() => onIssues({ reason: g.key })} title="List these items">Show items</Button>
                  {g.retry.length > 0 && (
                    <Button variant="ghost" size="sm" leadingIcon={<RotateCw size={13} />} disabled={active} onClick={() => setRetry({ groups: [g], fixed: true })}
                      title={g.retry.includes('analyse') ? 'Analyse these items again' : `Retry with a different ${g.retry.includes('passwords') ? 'password' : 'limit'}`}>Retry</Button>
                  )}
                </span>
              </div>
              <div className="pp-ps__explain" title={`${g.explain}\nWhat to do: ${g.action}`}>{g.explain} <span className="pp-ps__todo"><b>What to do:</b> {g.action}</span></div>
              <div className="pp-ps__ex">
                {g.examples.slice(0, 1).map((x) => (
                  <span key={x.id} className="ui-mono ui-ellipsis" title={`${x.vpath}\n${x.detail || ''}`}>{displayPath(x.vpath)}</span>
                ))}
                {g.count > 1 && <span className="ui-small ui-muted pp-ps__more-n">{g.evidence.length > 1 ? g.evidence.map((e) => `${evName(e.evidence_id)}: ${fmtNum(e.count)}`).join(' · ') : `+ ${fmtNum(g.count - 1)} more`}</span>}
              </div>
            </div>
          ))}
          {groups.length > 5 && (
            <Button variant="ghost" size="sm" className="pp-ps__more" onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${groups.length} reasons`}</Button>
          )}
        </div>
      )}
      {retry && <RetryDialog cid={cid} groups={retry.groups} fixed={retry.fixed} scopeIds={scopeIds} evidence={evidence} onClose={() => setRetry(null)} />}
    </Card>
  );
}

// ------------------------------------------------------------------ exception report
/** "Exception report" (PDF / Excel / CSV): formal list of every item not fully processed + source reconciliation. */
export function ExceptionReportButton({ cid, active }: { cid: string; active: boolean }) {
  const toast = useNotify();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (f: ExceptionFormat) => {
    setBusy(true);
    try { await exportExceptionReport(cid, f, toast); } catch (e) { toast('error', 'Exception report failed', (e as Error).message); } finally { setBusy(false); }
  };
  return (
    <>
      <Button variant="secondary" size="sm" leadingIcon={<FileCheck2 size={14} />} loading={busy} disabled={active}
        title={active ? 'Available when processing has finished' : 'Formal report of every item not fully processed, with a reconciliation of every source file'}
        onClick={(e) => setAnchor(e.currentTarget)} aria-haspopup="menu">Exception report</Button>
      <Menu open={!!anchor} anchor={anchor} onClose={() => setAnchor(null)} placement="bottom-end" aria-label="Exception report format"
        onAction={(id) => { setAnchor(null); void run(id as ExceptionFormat); }}
        items={[
          { id: 'pdf', label: 'PDF report', description: 'Printable, for the case file' },
          { id: 'xlsx', label: 'Excel workbook', description: 'Exception list + reconciliation sheets' },
          { id: 'csv', label: 'CSV list', description: 'One row per exception item' },
        ]} />
    </>
  );
}

// ------------------------------------------------------------------ retry dialog
const MiB = 1024 * 1024;
const GiB = 1024 * MiB;
const DEF = { max_ratio: 200, ratio_min_bytes: 256 * MiB, max_depth: 12, max_members: 100_000, max_expand_bytes: 20 * GiB };
const RETRY_STATUSES: StatusKey[] = ['limit', 'encrypted', 'error', 'corrupt', 'unsupported'];

function current(evidence: ProcEvidence[], k: keyof typeof DEF): number {
  const vals = evidence.map((e) => Number((e.options as Record<string, unknown>)[k] ?? DEF[k])).filter((v) => isFinite(v));
  return vals.length ? Math.max(...vals) : DEF[k];
}

function RetryDialog({ cid, groups, fixed, scopeIds, evidence, onClose }: {
  cid: string; groups: ProblemGroup[]; fixed: boolean; scopeIds: number[] | null; evidence: ProcEvidence[]; onClose: () => void;
}) {
  const qc = useQueryClient();
  const toast = useNotify();
  const evs = scopeIds ? evidence.filter((e) => scopeIds.includes(e.id)) : evidence;
  const statuses = useMemo(() => RETRY_STATUSES.filter((s) => groups.some((g) => g.status === s)), [groups]);
  const [sel, setSel] = useState<Set<string>>(() => new Set(statuses));
  const keysOn = groups.filter((g) => sel.has(g.status));
  const needs = new Set(keysOn.flatMap((g) => g.retry));
  const hint = groups.reduce((a, g) => ({ ratio: Math.max(a.ratio, g.hints.ratio_max || 0), exp: Math.max(a.exp, g.hints.expanded_max || 0) }), { ratio: 0, exp: 0 });
  const cur = { max_ratio: current(evs, 'max_ratio'), ratio_min_bytes: current(evs, 'ratio_min_bytes'), max_depth: current(evs, 'max_depth'),
    max_members: current(evs, 'max_members'), max_expand_bytes: current(evs, 'max_expand_bytes') };
  const [o, setO] = useState(() => ({
    max_ratio: Math.max(cur.max_ratio * 5, Math.ceil((hint.ratio * 1.5) / 100) * 100),
    ratio_min_mb: Math.max(Math.round(cur.ratio_min_bytes / MiB), hint.exp ? Math.ceil((hint.exp * 2) / MiB) : 0),
    max_depth: Math.min(64, cur.max_depth + 8),
    max_members: cur.max_members * 10,
    max_expand_gb: Math.round((cur.max_expand_bytes * 2) / GiB),
  }));
  const [pw, setPw] = useState('');
  const n = keysOn.reduce((a, g) => a + g.count, 0);
  const passwords = pw.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
  const run = useMutation({
    mutationFn: () => {
      const options: RetryOptions = {};
      if (needs.has('max_ratio') || needs.has('ratio_min_bytes')) { options.max_ratio = o.max_ratio; options.ratio_min_bytes = o.ratio_min_mb * MiB; }
      if (needs.has('max_depth')) options.max_depth = o.max_depth;
      if (needs.has('max_members')) options.max_members = o.max_members;
      if (needs.has('max_expand_bytes')) options.max_expand_bytes = o.max_expand_gb * GiB;
      if (passwords.length) options.passwords = passwords;
      return papi.retry(cid, {
        statuses: [...sel] as StatusKey[], reasons: fixed ? keysOn.map((g) => g.key) : undefined,
        evidence_ids: scopeIds || undefined, options,
      });
    },
    onSuccess: (r) => {
      toast('info', `Retry started — ${fmtNum(r.items)} item${r.items === 1 ? '' : 's'}`, r.queued ? 'It will start when the running job of this case finishes.' : 'Progress is shown on this dashboard; every change is recorded in the audit log.');
      qc.invalidateQueries({ queryKey: ['pstatus', cid] });
      qc.invalidateQueries({ queryKey: ['psummary', cid] });
      onClose();
    },
    onError: (e) => toast('error', 'Retry failed to start', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} size="md" title={fixed && groups.length === 1 ? `Retry: ${groups[0].title}` : 'Retry problem items with new settings'}
      description="Only these items are re-processed, in place: items already examined are not duplicated, newly found members are added with the usual paths and families, and every change is recorded in the audit log and on the item."
      footer={<>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" leadingIcon={<RotateCw size={15} />} disabled={!n || (needs.has('passwords') && !needs.has('analyse') && keysOn.every((g) => g.status === 'encrypted') && !passwords.length)}
          loading={run.isPending} onClick={() => run.mutate()}>Retry {fmtNum(n)} item{n === 1 ? '' : 's'}</Button>
      </>}>
      <div className="pp-rd">
        {!fixed && (
          <div className="pp-rd__sts" role="group" aria-label="Statuses to retry">
            {statuses.map((s) => {
              const c = groups.filter((g) => g.status === s).reduce((a, g) => a + g.count, 0);
              return <Checkbox key={s} checked={sel.has(s)} label={<>{STATUS_LABEL[s]} <span className="ui-muted ui-tnum">{fmtNum(c)}</span></>}
                onChange={(v) => setSel((p) => { const x = new Set(p); if (v) x.add(s); else x.delete(s); return x; })} />;
            })}
          </div>
        )}
        <ul className="pp-rd__keys">
          {keysOn.map((g) => <li key={g.key}><ItemStatusBadge status={g.status} /> {g.title} <span className="ui-muted ui-tnum">· {fmtNum(g.count)}</span></li>)}
        </ul>
        {(needs.has('max_ratio') || needs.has('max_depth') || needs.has('max_members') || needs.has('max_expand_bytes')) && (
          <div className="pp-rd__limits">
            <div className="ui-micro ui-muted">Safety limits for this retry (the evidence's own settings stay unchanged)</div>
            <div className="pp-rd__grid">
              {needs.has('max_ratio') && <NumField label={`Max compression ratio (was ${fmtNum(cur.max_ratio)})`} value={o.max_ratio} min={10} suffix=": 1" width={210} onChange={(v) => setO({ ...o, max_ratio: Math.max(10, v) })} />}
              {needs.has('ratio_min_bytes') && <NumField label={`Ratio applies above (was ${fmtBytes(cur.ratio_min_bytes)})`} value={o.ratio_min_mb} min={0} suffix="MB" width={210} onChange={(v) => setO({ ...o, ratio_min_mb: Math.max(0, v) })} />}
              {needs.has('max_depth') && <NumField label={`Max nesting depth (was ${cur.max_depth})`} value={o.max_depth} min={1} max={64} width={210} onChange={(v) => setO({ ...o, max_depth: Math.max(1, Math.min(64, v)) })} />}
              {needs.has('max_members') && <NumField label={`Max members / container (was ${fmtNum(cur.max_members)})`} value={o.max_members} min={100} step={1000} width={210} onChange={(v) => setO({ ...o, max_members: Math.max(100, v) })} />}
              {needs.has('max_expand_bytes') && <NumField label={`Max expanded / file (was ${fmtBytes(cur.max_expand_bytes)})`} value={o.max_expand_gb} min={1} suffix="GB" width={210} onChange={(v) => setO({ ...o, max_expand_gb: Math.max(1, v) })} />}
            </div>
            {hint.ratio > 0 && <div className="ui-small ui-muted">Highest ratio seen: {fmtNum(hint.ratio)}:1{hint.exp ? ` · largest member ${fmtBytes(hint.exp)}` : ''}.</div>}
          </div>
        )}
        {needs.has('passwords') && (
          <div className="pp-rd__pw">
            <label className="pp-field__label" htmlFor="pp-rd-pw">Passwords to try (one per line)</label>
            <TextArea id="pp-rd-pw" mono rows={3} value={pw} onChange={(e) => setPw(e.target.value)} placeholder="e.g. Harbour2024!" autoComplete="off" spellCheck={false} />
            <div className="ui-small ui-muted">Added to this evidence's password list (stored in the case like the passwords given when it was added; never shown again).</div>
          </div>
        )}
        {needs.has('analyse') && <div className="ui-small ui-muted">Damaged, failed and unsupported items are analysed again with the current software and tools.</div>}
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------ evidence rows
export function EvidenceRows({ status, evidence, scopeLabel, onIssues, onLog, onOpen }: {
  status: ProcStatus; evidence: ProcEvidence[]; scopeLabel: string;
  onIssues: (f: IssueFilter) => void; onLog: (jobId: number | null) => void; onOpen: (id: number) => void;
}) {
  const [all, setAll] = useState(false);
  const jobs = new Map(status.jobs.map((j) => [j.id, j]));
  const max = Math.max(1, ...evidence.map((e) => e.item_count || e.stats?.items || 0));
  const bars = evidence.length > 5;
  const list = all ? evidence : evidence.slice(0, 8);
  const items = evidence.reduce((a, e) => a + (e.item_count || e.stats?.items || 0), 0);
  return (
    <Card padding="md" className="pp-er" title="Evidence sources" subtitle={`${scopeLabel} · ${evidence.length} source${evidence.length === 1 ? '' : 's'} · ${fmtNum(items)} items`}>
      <div className="pp-er__list" role="list">
        {list.map((e) => {
          const j = e.job_id != null ? jobs.get(e.job_id) : undefined;
          const n = e.item_count || e.stats?.items || 0;
          const pr = problemCount(e.stats?.by_status);
          const st = jobState(j, status.jobs);
          const retry = !!(j?.params as { retry?: unknown } | undefined)?.retry;
          return (
            <div key={e.id} className="pp-er__row" role="listitem">
              <Avatar name={e.custodian || e.label} size="sm" />
              <button type="button" className="pp-er__name" onClick={() => onOpen(e.id)} title={`${e.label}\n${e.source_root}`}>
                <span className="pp-er__label ui-ellipsis">{e.label}</span>
                <span className="pp-er__cust ui-ellipsis ui-tnum">{e.custodian || 'No custodian'} · {fmtBytes(e.total_bytes)} · {j?.elapsed != null ? fmtSecs(j.elapsed) : '—'}{retry ? ' · last job: retry' : ''}</span>
              </button>
              <span className="pp-er__num ui-tnum"><b>{fmtNum(n)}</b><span className="ui-muted"> items</span></span>
              {pr > 0
                ? <button type="button" className="pp-linkbtn is-warn pp-er__pr" onClick={() => onIssues({ evidence_id: e.id })} title="Problem items of this source"><TriangleAlert size={13} aria-hidden="true" /> {fmtNum(pr)}</button>
                : <span className="pp-oktext pp-er__pr" title="No problem items"><CircleCheck size={13} aria-hidden="true" /> 0</span>}
              <span className="pp-er__st"><RunBadge state={st} /></span>
              <span className="pp-er__log">{j && <IconButton label={`Processing log of ${e.label}`} variant="ghost" size="sm" icon={<ScrollText size={15} />} onClick={() => onLog(j.id)} />}</span>
              {bars && <span className="pp-er__bar" aria-hidden="true"><span style={{ width: `${(n / max) * 100}%` }} /></span>}
            </div>
          );
        })}
      </div>
      {evidence.length > 8 && <Button variant="ghost" size="sm" onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${evidence.length} sources`}</Button>}
    </Card>
  );
}

// ------------------------------------------------------------------ categories
export function CategoryList({ cid, cats, scopeIds, scopeLabel, pending }: {
  cid: string; cats: ProcStatus['by_category']; scopeIds: number[] | null; scopeLabel: string; pending: number;
}) {
  const [all, setAll] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const list = cats.filter((c) => c.category !== 'Folder');
  const files = list.reduce((a, c) => a + c.count, 0);
  const max = Math.max(1, ...list.map((c) => c.count));
  const shown = all ? list : list.slice(0, 8);
  return (
    <Card padding="md" className="pp-cl" title="Items by category"
      subtitle={`${scopeLabel} · ${fmtNum(files)} files${pending ? ` · ${fmtNum(pending)} still to categorise` : ''}`}>
      {list.length === 0 ? <div className="ui-small ui-muted">Categories appear as items are processed.</div> : (
        <div className="pp-cl__grid">
          {shown.map((c) => {
            const I = iconFor(c.category);
            const isU = c.category === 'Unknown';
            const body = (
              <>
                <span className="pp-cl__name"><I size={14} aria-hidden="true" /><span className="ui-ellipsis">{c.category}</span></span>
                <span className="pp-cl__n ui-tnum">{fmtNum(c.count)}</span>
                <span className="pp-cl__b ui-tnum">{fmtBytes(c.bytes)}</span>
                <span className="pp-cl__bar" aria-hidden="true"><span style={{ width: `${Math.max(1.5, (c.count / max) * 100)}%` }} /></span>
              </>
            );
            return isU
              ? <button key={c.category} type="button" className="pp-cl__row is-click" onClick={() => setUnknown(true)} title="What is in 'Unknown'? Show the breakdown by extension">{body}</button>
              : <div key={c.category} className="pp-cl__row">{body}</div>;
          })}
        </div>
      )}
      {list.length > 8 && <Button variant="ghost" size="sm" className="pp-cl__more" onClick={() => setAll(!all)}>{all ? 'Show top 8' : `Show all ${list.length} categories`}</Button>}
      {unknown && <UnknownDialog cid={cid} scopeIds={scopeIds} onClose={() => setUnknown(false)} />}
    </Card>
  );
}

function UnknownDialog({ cid, scopeIds, onClose }: { cid: string; scopeIds: number[] | null; onClose: () => void }) {
  const q = useQuery({ queryKey: ['punknown', cid, scopeIds?.join(',') ?? 'all'], queryFn: () => papi.unknownBreakdown(cid, scopeIds) });
  const d = q.data;
  const probs = d ? Object.entries(d.by_status).filter(([k]) => k !== 'ok').reduce((a, [, v]) => a + v, 0) : 0;
  return (
    <Dialog open onClose={onClose} size="lg" title="What is in “Unknown”?"
      description={d ? `${fmtNum(d.total)} files · ${fmtBytes(d.bytes)} whose type could not be recognised from their content or name${probs ? ` (${fmtNum(probs)} of them are problem items without readable content)` : ''}.` : 'Loading…'}
      footer={<Button variant="primary" onClick={onClose}>Close</Button>}>
      {q.isLoading ? <div className="ui-small ui-muted">Loading…</div> : !d || d.total === 0 ? (
        <EmptyState icon={<FileQuestion size={22} />} title="No unknown files" description="Every file was recognised." />
      ) : (
        <div className="pp-ub">
          <div className="pp-ub__head ui-micro ui-muted"><span>Extension</span><span>Files</span><span>Size</span><span>Detected as</span><span>Examples</span></div>
          {d.extensions.map((x) => (
            <div key={x.ext || '(none)'} className="pp-ub__row">
              <span className="pp-ub__ext"><b className="ui-mono">{x.ext ? `.${x.ext}` : '(none)'}</b>{x.hint && <span className="ui-small ui-muted">{x.hint}</span>}</span>
              <span className="ui-tnum">{fmtNum(x.count)}</span>
              <span className="ui-tnum ui-muted">{fmtBytes(x.bytes)}</span>
              <span className="ui-small">{x.mimes.map((m) => <span key={m.mime} className="pp-ub__mime">{m.mime || '—'} <span className="ui-muted">{fmtNum(m.count)}</span></span>)}
                {Object.entries(x.status).filter(([k]) => k !== 'ok').map(([k, v]) => <Badge key={k} size="sm" tone="warn">{STATUS_LABEL[k] || k} {fmtNum(v)}</Badge>)}</span>
              <span className="pp-ub__ex">{x.samples.map((s) => <span key={s.id} className="ui-mono ui-ellipsis" title={s.vpath}>{s.name}</span>)}</span>
            </div>
          ))}
        </div>
      )}
    </Dialog>
  );
}

// ------------------------------------------------------------------ throughput & timing (after processing)
export function ThroughputCard({ status, evidence, scopeLabel }: { status: ProcStatus; evidence: ProcEvidence[]; scopeLabel: string }) {
  const ids = new Set(evidence.map((e) => e.id));
  const jobs = status.jobs.filter((j) => j.evidence_id != null && ids.has(j.evidence_id) && j.status === 'done');
  const phases = { scan: 0, process: 0, finalise: 0 };
  let items = 0; let bytes = 0; let secs = 0; let first: number | null = null; let last: number | null = null;
  for (const j of jobs) {
    for (const k of Object.keys(phases) as (keyof typeof phases)[]) phases[k] += j.phases?.[k] || 0;
    const r = (j.result || {}) as { items?: number; retry?: unknown };
    if (!r.retry) { items += r.items || 0; bytes += j.bytes_total || 0; }
    secs += j.elapsed || 0;
    if (j.started_at) { const t = Date.parse(j.started_at); first = first === null ? t : Math.min(first, t); }
    if (j.finished_at) { const t = Date.parse(j.finished_at); last = last === null ? t : Math.max(last, t); }
  }
  const rate = phases.process > 0 ? items / phases.process : secs > 0 ? items / secs : null;
  const when = (t: number | null) => (t === null ? '—' : new Date(t).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }));
  const [r, rUnit] = rate == null ? ['—', undefined] : [rate >= 100 ? fmtNum(Math.round(rate)) : rate.toFixed(1), '/s'];
  return (
    <Card padding="md" className="pp-tp" title="Throughput & timing" subtitle={`${scopeLabel} · ${jobs.length} completed job${jobs.length === 1 ? '' : 's'}`}>
      <div className="pp-tp__top">
        <div className="pp-tp__big"><span className="pp-tp__num ui-tnum">{r}</span>{rUnit && <span className="pp-tp__unit">{rUnit}</span>}<div className="ui-small ui-muted">items per second (processing phase)</div></div>
        <div className="pp-tp__big"><span className="pp-tp__num ui-tnum">{fmtSecs(secs)}</span><div className="ui-small ui-muted">processing time · {secs > 0 && bytes ? `${fmtBytes(bytes / secs)}/s` : '—'}</div></div>
      </div>
      <div className="pp-tp__phases" aria-label="Time per phase">
        {(['scan', 'process', 'finalise'] as const).map((k) => {
          const tot = phases.scan + phases.process + phases.finalise || 1;
          return (
            <div key={k} className="pp-tp__ph">
              <span className="ui-small">{k === 'scan' ? 'Scan' : k === 'process' ? 'Process' : 'Finalise'}</span>
              <span className="pp-tp__phbar"><span className={`is-${k}`} style={{ width: `${Math.max(1, (phases[k] / tot) * 100)}%` }} /></span>
              <span className="ui-small ui-tnum ui-muted">{fmtSecs(phases[k])}</span>
            </div>
          );
        })}
      </div>
      <div className="pp-tp__when ui-small ui-muted ui-tnum">Started {when(first)} · finished {when(last)}</div>
    </Card>
  );
}
