// Route /cases/:caseId/app-finder — "Possible app data": SQLite tables in databases no built-in parser claimed that
// look like chats, calls, contacts, locations, web history or transactions (heuristic, like App Genie / Dynamic App
// Finder). Candidates are grouped by database; the detail shows the column profile, the proposed mapping as an
// editable form, a live preview of 50 decoded rows, and Accept (records added as heuristic artifacts, optionally saved
// as a custom artifact definition) / Reject. Backend: analyser/features/app_finder.py. Read-only cases: preview only.
import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Check, CircleHelp, Database, ExternalLink, FlaskConical, Globe, IndianRupee, Lock, MapPin, MessagesSquare, Phone, Puzzle, RefreshCw, RotateCcw,
  TriangleAlert, UserRound, X,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, Chip, Dialog, EmptyState, PillSelect, Skeleton, SkeletonGroup, cx } from '../../ui';
import { api } from '../../api/client';
import { useCaseDetail, useCaseId, useDebounced } from '../../lib/hooks';
import { fmtDate, fmtNum } from '../../lib/format';
import { analyseHref } from '../../lib/searchState';
import { toast } from '../../components/ui';
import { Page, PageHead, Pager, Field, TextInput, TextArea } from '../../pages/screenKit';
import {
  afApi, afKey, colConf, colName, colType, columnsOf, itemName, itemPath, previewOf, reasonText, rowsOfPreview, tablesOf,
  type AfAcceptResult, type AfCandidate, type AfKind, type AfMapping, type AfStatus,
} from './api';
import { MappingEditor } from './MappingEditor';
import { PreviewRows } from './Preview';
import { display } from './decode';
import './appfinder.css';

export const HEURISTIC = 'Heuristic — verify before relying on it';
const PAGE = 100;

export const KIND: Record<AfKind, { label: string; icon: typeof Phone }> = {
  chat: { label: 'Chat messages', icon: MessagesSquare },
  call: { label: 'Calls', icon: Phone },
  contact: { label: 'Contacts', icon: UserRound },
  location: { label: 'Locations', icon: MapPin },
  web: { label: 'Web history', icon: Globe },
  transaction: { label: 'Transactions', icon: IndianRupee },
  other: { label: 'Other records', icon: CircleHelp },
};
const STATUS: Record<AfStatus, { label: string; tone: 'info' | 'success' | 'neutral' }> = {
  new: { label: 'New', tone: 'info' }, accepted: { label: 'Accepted', tone: 'success' }, rejected: { label: 'Rejected', tone: 'neutral' },
};
const CONF_OPTS = [
  { value: '', label: 'Any confidence' }, { value: '0.5', label: '≥ 50 %' }, { value: '0.7', label: '≥ 70 %' }, { value: '0.9', label: '≥ 90 %' },
];

export function KindIcon({ kind, size = 15 }: { kind: AfKind; size?: number }) {
  const K = (KIND[kind] || KIND.other).icon;
  return <span className={`af-kind af-kind--${kind}`} title={(KIND[kind] || KIND.other).label}><K size={size} aria-hidden /></span>;
}
export function ConfidenceBar({ value }: { value: number }) {
  const pct = Math.round(Math.max(0, Math.min(1, value || 0)) * 100);
  const lvl = pct >= 80 ? 'hi' : pct >= 55 ? 'mid' : 'lo';
  return (
    <span className={`af-conf af-conf--${lvl}`} role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label={`Heuristic confidence ${pct} %`} title={`Heuristic confidence ${pct} % — a score of how well the columns fit, not a probability of being right`}>
      <span className="af-conf__track"><span className="af-conf__fill" style={{ width: `${pct}%` }} /></span>
      <span className="ui-tnum af-conf__num">{pct}%</span>
    </span>
  );
}
export function HeuristicNote({ compact }: { compact?: boolean }) {
  return (
    <span className={cx('af-heur', compact && 'af-heur--compact')} role="note">
      <FlaskConical size={13} aria-hidden /> {HEURISTIC}
    </span>
  );
}

// ------------------------------------------------------------------ list
function CandidateRow({ c, active, onOpen }: { c: AfCandidate; active: boolean; onOpen: () => void }) {
  const reasons = (c.reasons || []).slice(0, 2).map(reasonText);
  return (
    <li>
      <button type="button" className={cx('af-cand', active && 'is-active')} onClick={onOpen} aria-current={active || undefined} data-testid="candidate" data-id={c.id}>
        <KindIcon kind={c.kind} />
        <span className="af-cand__main">
          <span className="af-cand__title"><b className="ui-mono">{c.db_table}</b><span className="af-faint"> · {(KIND[c.kind] || KIND.other).label} · {fmtNum(c.row_count)} rows</span></span>
          {reasons.length > 0 && <span className="af-cand__reasons">{reasons.join(' · ')}</span>}
        </span>
        <ConfidenceBar value={c.confidence} />
        <Badge size="sm" tone={STATUS[c.status]?.tone || 'neutral'} variant="soft">{STATUS[c.status]?.label || c.status}</Badge>
      </button>
    </li>
  );
}

// ------------------------------------------------------------------ detail
/** 422 bodies are {message, errors[]}: show them as one readable line. */
function errText(e: unknown): string {
  const m = (e as Error)?.message || String(e);
  try { const j = JSON.parse(m); if (j && typeof j === 'object') return [j.message, ...(Array.isArray(j.errors) ? j.errors : [])].filter(Boolean).join(' — '); } catch { /* plain text */ }
  return m;
}
const sameMapping = (a: AfMapping | undefined, b: AfMapping | undefined) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

function AcceptedLinks({ cid, c, result }: { cid: string; c: AfCandidate; result?: AfAcceptResult | null }) {
  const nav = useNavigate();
  const go = (to: string) => nav(`/cases/${encodeURIComponent(cid)}/${to}`);
  const convs = (result?.conversations || []).map((x) => (typeof x === 'string' ? { key: x, title: x } : { key: x.key, title: x.title || x.key }));
  return (
    <Card padding="md" className="af-accepted" data-testid="accepted-links">
      <div className="af-accepted__head"><Check size={16} aria-hidden /> <b>Accepted{c.decided_by ? ` by ${c.decided_by}` : ''}</b>
        {c.decided_at && <span className="af-faint"> · {fmtDate(c.decided_at)}</span>}
        {result ? <span className="af-faint"> · {fmtNum(result.artifacts_added)} records added</span> : c.artifacts != null ? <span className="af-faint"> · {fmtNum(c.artifacts)} records</span> : null}
      </div>
      <p className="af-faint">The records are artifacts marked <i>heuristic</i> with locator <span className="ui-mono">appfinder:{c.id}:&lt;rowid&gt;</span>; verify them against the source database before relying on them.</p>
      <div className="af-accepted__links">
        <Button size="sm" variant="secondary" leadingIcon={<ExternalLink size={13} />} onClick={() => go(`artifacts?locator=${encodeURIComponent(`appfinder:${c.id}:`)}`)}>Open records</Button>
        {c.kind === 'chat' && (convs.length
          ? convs.slice(0, 6).map((cv) => <Button key={cv.key} size="sm" variant="secondary" leadingIcon={<MessagesSquare size={13} />} onClick={() => go(`conversations/${encodeURIComponent(cv.key)}`)}>{cv.title}</Button>)
          : <Button size="sm" variant="secondary" leadingIcon={<MessagesSquare size={13} />} onClick={() => go('conversations')}>Conversations</Button>)}
        {c.kind === 'location' && <Button size="sm" variant="secondary" leadingIcon={<MapPin size={13} />} onClick={() => go('locations')}>Locations map</Button>}
        {(c.kind === 'call' || c.kind === 'contact') && <Button size="sm" variant="secondary" leadingIcon={<Phone size={13} />} onClick={() => go('communications')}>Communications</Button>}
        {(result?.definition_id ?? c.definition_id) != null && <Button size="sm" variant="ghost" leadingIcon={<Puzzle size={13} />} onClick={() => go('custom-artifacts')} title={`Custom artifact definition ${String(result?.definition_id ?? c.definition_id)}`}>Saved definition (Custom artifacts)</Button>}
        <Button size="sm" variant="ghost" onClick={() => nav(analyseHref(cid, { filters: { ids: [c.item_id] }, item: c.item_id }))}>Source database</Button>
      </div>
    </Card>
  );
}

function CandidateDetail({ cid, id, ro, onDecided }: { cid: string; id: number; ro: boolean; onDecided: () => void }) {
  const qc = useQueryClient();
  const { data: d, isLoading, error } = useQuery({ queryKey: afKey(cid, 'candidate', id), queryFn: () => afApi.get(cid, id) });
  const [mapping, setMapping] = useState<AfMapping | undefined>(undefined);
  const [kindSel, setKindSel] = useState<AfKind | undefined>(undefined);
  const [acceptOpen, setAcceptOpen] = useState(false);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [appName, setAppName] = useState('');
  const [saveDef, setSaveDef] = useState(true);
  const [reason, setReason] = useState('');
  const [result, setResult] = useState<AfAcceptResult | null>(null);
  useEffect(() => { setMapping(d?.mapping ? structuredClone(d.mapping) : undefined); setKindSel(d?.kind); setAppName(String(d?.app_name || d?.app_guess || '')); setResult(null); }, [d?.id, d?.mapping, d?.app_guess, d?.app_name, d?.kind]);
  const kind: AfKind = kindSel || d?.kind || 'other';
  const edited = !!d && ((!!mapping && !sameMapping(mapping, d.mapping)) || kind !== d.kind);
  const dm = useDebounced(mapping, 350);
  const pv = useQuery({
    queryKey: afKey(cid, 'preview', id, kind, JSON.stringify(dm)),
    queryFn: () => afApi.preview(cid, id, dm!, kind),
    enabled: !!d && !!dm && (!sameMapping(dm, d.mapping) || kind !== d.kind), retry: false, placeholderData: (p) => p,
  });
  const rows = edited ? rowsOfPreview(pv.data) : previewOf(d);
  const recovered = edited ? ((pv.data && !Array.isArray(pv.data) ? pv.data.recovered : undefined) || []) : (d?.recovered || []);
  const invalidate = () => qc.invalidateQueries({ queryKey: afKey(cid) });
  const accept = useMutation({
    mutationFn: () => afApi.accept(cid, id, { mapping: edited ? mapping : undefined, kind: d && kind !== d.kind ? kind : undefined, app_name: appName.trim() || undefined, save_definition: saveDef }),
    onSuccess: (r) => {
      setResult(r); setAcceptOpen(false); invalidate(); onDecided();
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && ['artifacts', 'overview', 'conversations'].includes(String(q.queryKey[2])) });
      toast('info', `${fmtNum(r.artifacts_added)} records added as heuristic artifacts`, `Recorded in the audit log${r.definition_id != null ? ' · saved as a definition for future cases' : ''}.`);
    },
    onError: (e) => toast('error', 'Could not accept', errText(e)),
  });
  const reject = useMutation({
    mutationFn: () => afApi.reject(cid, id, reason.trim()),
    onSuccess: () => { setRejectOpen(false); setReason(''); invalidate(); onDecided(); toast('info', 'Candidate rejected', 'Recorded in the audit log.'); },
    onError: (e) => toast('error', 'Could not reject', (e as Error).message),
  });

  if (error) return <Card padding="lg"><EmptyState icon={<TriangleAlert />} title="Could not load the candidate" description={(error as Error).message} /></Card>;
  if (isLoading || !d) return <Card padding="lg"><SkeletonGroup>{[1, 2, 3, 4, 5].map((i) => <Skeleton key={i} variant="rect" height={60} />)}</SkeletonGroup></Card>;
  const cols = columnsOf(d);
  const decided = d.status !== 'new';
  return (
    <div className="af-detail" data-testid="candidate-detail">
      <Card padding="md" className="af-dhead">
        <div className="af-dhead__row">
          <KindIcon kind={d.kind} size={18} />
          <div className="af-dhead__titles">
            <h2 className="af-dhead__title"><span className="ui-mono">{d.db_table}</span> <span className="af-faint">in</span> {itemName(d)}</h2>
            <div className="af-faint ui-mono af-dhead__path" title={itemPath(d)}>{itemPath(d)}</div>
          </div>
          <Badge size="sm" tone={STATUS[d.status]?.tone || 'neutral'} variant="soft">{STATUS[d.status]?.label || d.status}</Badge>
        </div>
        <div className="af-dhead__facts">
          <span>{(KIND[d.kind] || KIND.other).label}</span>
          <ConfidenceBar value={d.confidence} />
          <span className="ui-tnum">{fmtNum(d.row_count)} rows</span>
          {d.app_guess && <span>App guess: <b>{d.app_guess}</b></span>}
          {d.engine_version && <span className="af-faint">engine {d.engine_version}</span>}
          <HeuristicNote compact />
        </div>
        {!!d.reasons?.length && (
          <ul className="af-reasons" aria-label="Why it was detected">
            {d.reasons.map((r, i) => <li key={i}>{reasonText(r)}</li>)}
          </ul>
        )}
        {!!d.notes?.length && (
          <ul className="af-reasons af-notes" aria-label="Caveats">
            {d.notes.map((n, i) => <li key={i}><TriangleAlert size={12} aria-hidden /> {n}</li>)}
          </ul>
        )}
        {d.status === 'rejected' && <p className="af-faint">Rejected{d.decided_by ? ` by ${d.decided_by}` : ''}{d.decided_at ? ` · ${fmtDate(d.decided_at)}` : ''}{(d.decision_note || d.decision_reason) ? ` — ${d.decision_note || d.decision_reason}` : ''}</p>}
      </Card>
      {(d.status === 'accepted' || result) && <AcceptedLinks cid={cid} c={d} result={result} />}

      <Card padding="md">
        <h3 className="af-h3">Column profile</h3>
        <div className="af-scroll">
          <table className="af-table" data-testid="column-profile">
            <thead><tr><th>Column</th><th>Detected type</th><th>Examples</th><th>Confidence</th></tr></thead>
            <tbody>{cols.map((c) => (
              <tr key={colName(c)}>
                <td className="ui-mono">{colName(c)}{(c.declared_type ?? c.decl) ? <span className="af-faint"> {String(c.declared_type ?? c.decl)}</span> : null}</td>
                <td>{colType(c) || <span className="af-faint">—</span>}</td>
                <td className="ui-mono af-cell-wrap">{(c.examples || []).slice(0, 3).map((x) => { const s = display(x); return s.length > 48 ? `${s.slice(0, 48)}…` : s; }).join(' · ')}</td>
                <td>{colConf(c) != null ? <ConfidenceBar value={colConf(c)!} /> : <span className="af-faint">—</span>}</td>
              </tr>
            ))}</tbody>
          </table>
          {!cols.length && <p className="af-faint">No column profile returned.</p>}
        </div>
      </Card>

      <Card padding="md">
        <div className="af-h3row">
          <h3 className="af-h3">Proposed mapping</h3>
          {edited && <Badge size="sm" tone="warn" variant="soft">Edited</Badge>}
          {edited && <Button size="sm" variant="ghost" leadingIcon={<RotateCcw size={13} />} onClick={() => { setMapping(structuredClone(d.mapping)); setKindSel(d.kind); }}>Reset to proposal</Button>}
          <label className="af-kindsel"><span className="af-faint">Treat as</span>
            <select className="xs-input af-select" aria-label="Record kind" value={kind} onChange={(e) => setKindSel(e.target.value as AfKind)}>
              {(Object.keys(KIND) as AfKind[]).map((k) => <option key={k} value={k}>{KIND[k].label}{k === d.kind ? ' (detected)' : ''}</option>)}
            </select>
          </label>
        </div>
        <p className="af-faint">{decided ? 'This candidate has been decided; edits only change the preview.' : ro ? 'Read-only case: edits only change the preview.' : 'Edit the fields and watch the preview; Accept uses the mapping as shown.'}</p>
        {mapping && <MappingEditor kind={kind} mapping={mapping} onChange={setMapping} columns={cols} tables={tablesOf(d, mapping)} formats={d.formats} />}
      </Card>

      <Card padding="md">
        <div className="af-h3row">
          <h3 className="af-h3">Preview</h3>
          <span className="af-faint ui-tnum">{fmtNum(rows.length)} decoded rows{edited ? ' with your edits' : ''} · times in UTC</span>
          {edited && pv.isFetching && <span className="af-faint">updating…</span>}
          <HeuristicNote compact />
        </div>
        {edited && pv.error ? <p className="af-rowerr" role="alert">{errText(pv.error)}</p> : null}
        {!edited && d.preview_error ? <p className="af-rowerr" role="alert">{d.preview_error}</p> : null}
        <PreviewRows kind={kind} rows={rows.slice(0, 50)} />
        {recovered.length > 0 && <>
          <h4 className="af-h4">Recovered records ({fmtNum(recovered.length)}) <span className="af-faint">— deleted rows / free pages of this table, decoded with the same mapping; may be partial</span></h4>
          <PreviewRows kind={kind} rows={recovered.slice(0, 50)} />
        </>}
      </Card>

      {!ro && !decided && (
        <div className="af-actions" data-testid="decide-actions">
          <HeuristicNote />
          <span className="af-actions__sp" />
          <Button variant="ghost" leadingIcon={<X size={15} />} onClick={() => setRejectOpen(true)}>Reject…</Button>
          <Button variant="primary" leadingIcon={<Check size={15} />} onClick={() => setAcceptOpen(true)}>Accept…</Button>
        </div>
      )}
      {ro && <p className="af-faint af-ro"><Lock size={13} aria-hidden /> Read-only case — accept and reject are not available; the preview still works.</p>}

      <Dialog open={acceptOpen} onClose={() => setAcceptOpen(false)} size="md" title="Accept as app data"
        description={`Adds ${fmtNum(d.row_count)} records of ${d.db_table} as ${(KIND[kind] || KIND.other).label.toLowerCase()}, each marked heuristic with this candidate as its source. Audited.`}
        footer={<><Button variant="ghost" onClick={() => setAcceptOpen(false)}>Cancel</Button><Button variant="primary" loading={accept.isPending} onClick={() => accept.mutate()}>Accept</Button></>}>
        <div className="af-form">
          <Field label="App name" hint="Shown as the app / platform of the records."><TextInput value={appName} onChange={(e) => setAppName(e.target.value)} placeholder="e.g. ExampleChat" aria-label="App name" /></Field>
          <Checkbox checked={saveDef} onChange={setSaveDef} label="Save as a definition for future cases (Custom artifacts) — the same database layout is then decoded automatically" />
          {edited && <p className="af-faint">Your edited mapping will be used and recorded in the audit log.</p>}
          <HeuristicNote />
        </div>
      </Dialog>
      <Dialog open={rejectOpen} onClose={() => setRejectOpen(false)} size="sm" title="Reject this candidate?"
        description="It stays listed as rejected; nothing is added to the case. Audited."
        footer={<><Button variant="ghost" onClick={() => setRejectOpen(false)}>Cancel</Button><Button variant="danger" loading={reject.isPending} onClick={() => reject.mutate()}>Reject</Button></>}>
        <Field label="Reason (optional)"><TextArea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. cache table, not user content" aria-label="Reason" /></Field>
      </Dialog>
    </div>
  );
}

// ------------------------------------------------------------------ page
export function AppFinderPage() {
  const cid = useCaseId();
  const qc = useQueryClient();
  const ro = !!useCaseDetail(cid).data?.read_only;
  const [sp, setSp] = useSearchParams();
  const status = sp.get('status') ?? 'new';
  const kind = sp.get('kind') || '';
  const minc = sp.get('min') || '';
  const itemId = sp.get('item') || '';
  const sel = Number(sp.get('candidate')) || null;
  const [page, setPage] = useState(1);
  const setP = (k: string, v?: string | null) => setSp((p) => { const n = new URLSearchParams(p); if (v != null && v !== '') n.set(k, v); else n.delete(k); if (k !== 'candidate') n.delete('candidate'); return n; }, { replace: k !== 'candidate' });
  useEffect(() => { setPage(1); }, [status, kind, minc, itemId]);
  const q = { status: status === 'all' ? undefined : status, kind: kind || undefined, min_confidence: minc || undefined, item_id: itemId || undefined, page, page_size: PAGE };
  const { data, isLoading, error } = useQuery({ queryKey: afKey(cid, 'list', q), queryFn: () => afApi.list(cid, q), placeholderData: (p) => p });
  const groups = useMemo(() => {
    const m = new Map<number, AfCandidate[]>();
    for (const c of data?.items || []) { if (!m.has(c.item_id)) m.set(c.item_id, []); m.get(c.item_id)!.push(c); }
    return Array.from(m.entries()).map(([iid, cs]) => ({ iid, cs: [...cs].sort((a, b) => b.confidence - a.confidence) }));
  }, [data]);
  const newCount = useQuery({ queryKey: afKey(cid, 'new-count'), queryFn: () => afApi.list(cid, { status: 'new', page_size: 1 }), retry: false, meta: { silent: true } }).data?.total;
  const run = useMutation({
    mutationFn: () => afApi.run(cid, itemId ? [Number(itemId)] : undefined),
    onSuccess: async (r) => {
      const jid = Number(r.job_id ?? r.id);
      toast('info', 'Detection started', 'Unknown databases are being profiled again. Recorded in the audit log.');
      if (jid) {
        for (let i = 0; i < 600; i++) {
          await new Promise((res) => setTimeout(res, 1000));
          try { const j = await api.job(cid, jid); if (['done', 'failed', 'cancelled', 'error'].includes(j.status)) { if (j.status !== 'done') toast('error', 'Detection did not finish', j.message || j.status); break; } } catch { break; }
        }
      }
      qc.invalidateQueries({ queryKey: afKey(cid) });
    },
    onError: (e) => toast('error', 'Could not start detection', (e as Error).message),
  });
  const kinds = (Object.keys(KIND) as AfKind[]);
  return (
    <Page className="af-page">
      <PageHead title="Possible app data"
        subtitle="Tables in databases that no built-in parser recognised, which look like messages, calls, contacts, locations, web history or payments. These are heuristic guesses — check each one against the source before accepting; accepted records stay marked as heuristic."
        badge={newCount ? <Badge tone="info" variant="soft" size="sm" data-testid="new-badge">{fmtNum(newCount)} new</Badge> : undefined}
        actions={!ro ? <Button variant="secondary" leadingIcon={<RefreshCw size={15} />} loading={run.isPending} onClick={() => run.mutate()}>{itemId ? 'Re-detect this database' : 'Re-detect'}</Button> : <Badge tone="neutral" variant="outline" size="sm" icon={<Lock size={12} aria-hidden />}>Read-only</Badge>} />
      <div className="af-banner" role="note"><TriangleAlert size={15} aria-hidden /> <span><b>{HEURISTIC}.</b> Column names, value shapes and table structure suggest what a table holds; they do not prove it. The decoder can mis-read times, directions or senders — verify against the raw database (Hex / SQLite viewer) and say so in your report.</span></div>
      <div className="af-layout">
        <aside className="af-side" aria-label="Candidates">
          <Card padding="md" className="af-filters">
            <div className="ui-micro af-faint">Status</div>
            <div className="af-chips">
              {(['new', 'accepted', 'rejected', 'all'] as const).map((s) => (
                <Chip key={s} size="sm" tone="outline" selected={status === s} onClick={() => setP('status', s === 'new' ? null : s)}>{s === 'all' ? 'All' : STATUS[s].label}</Chip>
              ))}
            </div>
            <div className="ui-micro af-faint">Kind</div>
            <div className="af-chips">
              {kinds.map((k) => <Chip key={k} size="sm" tone="outline" selected={kind === k} onClick={() => setP('kind', kind === k ? null : k)} aria-label={KIND[k].label}><KindIcon kind={k} size={12} /> {KIND[k].label}</Chip>)}
            </div>
            <div className="af-filters__row">
              <PillSelect size="sm" label="Minimum confidence" value={minc} onChange={(v) => setP('min', v)} options={CONF_OPTS} />
              {itemId && <Chip size="sm" tone="lavender" onRemove={() => setP('item', null)} removeLabel="Show all databases">Database #{itemId}</Chip>}
            </div>
          </Card>
          {error ? <Card padding="lg"><EmptyState icon={<TriangleAlert />} title="Could not load candidates" description={(error as Error).message} /></Card>
            : isLoading ? <SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} variant="rect" height={120} />)}</SkeletonGroup>
            : !groups.length ? (
              <Card padding="lg"><EmptyState icon={<Database />} title={status === 'new' && !kind && !minc ? 'No new candidates' : 'No candidates match'}
                description={status === 'new' && !kind && !minc ? 'Every unknown SQLite table found so far has been decided, or none looked like app records. Re-detect after adding evidence.' : 'Change the filters to see more.'} /></Card>
            ) : (
              <>
                <ul className="af-groups">
                  {groups.map((g) => (
                    <li key={g.iid}>
                      <Card padding="sm" className="af-group" data-testid="db-group">
                        <div className="af-group__head" title={itemPath(g.cs[0])}>
                          <Database size={15} aria-hidden />
                          <span className="af-group__name">{itemName(g.cs[0])}</span>
                          {g.cs[0].app_guess && <Badge size="sm" tone="lavender" variant="soft" caps={false} title="App guess (heuristic)">{g.cs[0].app_guess}?</Badge>}
                        </div>
                        <div className="af-faint ui-mono af-group__path">{itemPath(g.cs[0])}</div>
                        <ul className="af-cands">
                          {g.cs.map((c) => <CandidateRow key={c.id} c={c} active={sel === c.id} onOpen={() => setP('candidate', String(c.id))} />)}
                        </ul>
                      </Card>
                    </li>
                  ))}
                </ul>
                {(data?.total ?? 0) > PAGE && <Pager page={page} pageSize={PAGE} total={data!.total} onPage={setPage} />}
              </>
            )}
        </aside>
        <section className="af-main" aria-label="Candidate">
          {sel ? <CandidateDetail key={sel} cid={cid} id={sel} ro={ro} onDecided={() => undefined} />
            : <Card padding="lg"><EmptyState icon={<FlaskConical />} title="Select a candidate" description="Pick a table on the left to see its columns, the proposed mapping and a decoded preview." /></Card>}
        </section>
      </div>
    </Page>
  );
}
