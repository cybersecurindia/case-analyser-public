// Route /cases/:caseId/intel — cross-case intelligence (analyser/features/intel.py): this case's share setting for
// the workstation index, identifiers also seen in other cases, and a global identifier search across every case
// registered on this workstation. Other cases are never opened automatically.
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowUpRight, Radar, RefreshCw, Search, ShieldCheck, Siren } from 'lucide-react';
import { Badge, Button, Card, EmptyState, IconButton, Skeleton, SkeletonGroup, SearchField, StatNumber, Toggle } from '../../ui';
import { fmtDate, fmtDay, fmtNum } from '../../lib/format';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { PageHeader, useNotify } from '../extra/shared';
import { intelApi, type CrossHit, type SearchResponse } from './api';
import { OtherCaseCell } from './parts';
import '../extra/extra.css';
import './intel.css';

const d = (iso: string | null | undefined) => fmtDate(iso, { seconds: false, zone: false });

function ShareCard({ cid }: { cid: string }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const st = useQuery({ queryKey: qk.sub(cid, 'intel', 'status'), queryFn: () => intelApi.status(cid) });
  const refresh = () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && q.queryKey[2] === 'intel' });
  const share = useMutation({
    mutationFn: (on: boolean) => intelApi.share(cid, on),
    onSuccess: (r) => {
      notify('success', r.share ? 'Case shared with the intelligence index' : 'Case removed from the intelligence index',
        r.share ? `${r.index?.identifiers ?? 0} identifiers registered.` : `${r.identifiers_removed} identifiers deleted from the index.`);
      refresh();
    },
    onError: (e) => notify('alert', 'Could not change the setting', (e as Error).message),
  });
  const reindex = useMutation({
    mutationFn: () => intelApi.reindex(cid),
    onSuccess: (r) => { notify('success', 'Index updated', `${r.identifiers} identifiers registered.`); refresh(); },
    onError: (e) => notify('alert', 'Re-index failed', (e as Error).message),
  });
  const s = st.data;
  return (
    <Card title="This case in the intelligence index" subtitle="Shared store on this workstation — identifiers only, never evidence content" gap={12}>
      {!s ? <SkeletonGroup label="Loading"><Skeleton lines={3} /></SkeletonGroup> : (
        <>
          <Toggle checked={s.shared} disabled={share.isPending} onChange={(on) => share.mutate(on)}
            label="Share identifiers with this workstation's intelligence index"
            description={s.read_only || s.portable
              ? 'Read-only / portable case: not shared unless you switch this on. Nothing in the case changes.'
              : `Default ${s.default ? 'on' : 'off'} for this case. Switching off deletes its identifiers from the index at once.`} />
          <dl className="in-kv">
            <div><dt>Status</dt><dd>{s.shared ? <Badge tone="success" variant="soft" size="sm">Shared</Badge> : <Badge tone="neutral" variant="soft" size="sm">Not shared</Badge>}
              {s.explicit ? <span className="ui-small ui-muted"> set by {s.set_by} · {d(s.set_at)}</span> : <span className="ui-small ui-muted"> default</span>}</dd></div>
            <div><dt>Identifiers</dt><dd className="ui-tnum">{fmtNum(s.identifiers)} {s.indexed_at ? <span className="ui-small ui-muted">· indexed {d(s.indexed_at)}</span> : null}</dd></div>
            <div><dt>Protected</dt><dd className="ui-small">Card and Aadhaar numbers: keyed hash + last 4 digits only</dd></div>
          </dl>
          {s.shared && <div><Button size="sm" variant="secondary" leadingIcon={<RefreshCw size={14} />} loading={reindex.isPending} onClick={() => reindex.mutate()}>Re-index now</Button></div>}
        </>
      )}
    </Card>
  );
}

function HitsTable({ hits, cid }: { hits: CrossHit[]; cid: string }) {
  const nav = useNavigate();
  return (
    <div className="xa-tablewrap">
      <table className="xa-table in-table" data-testid="intel-hits">
        <thead><tr><th>Identifier</th><th className="is-num">Items here</th><th>Seen here</th><th>Other cases</th><th aria-label="Actions" /></tr></thead>
        <tbody>
          {hits.map((h) => (
            <tr key={`${h.type}:${h.value}`}>
              <td>
                <div className="in-ident">
                  <Badge tone="lavender" variant="soft" size="sm">{h.label}</Badge>
                  <span className="ui-mono in-ident__v">{h.value}</span>
                </div>
              </td>
              <td className="is-num">{fmtNum(h.items)}</td>
              <td className="ui-small ui-tnum in-nowrap">{h.first_seen ? fmtDay(h.first_seen) : '—'}{h.last_seen && fmtDay(h.last_seen) !== fmtDay(h.first_seen) ? <><br />{fmtDay(h.last_seen)}</> : null}</td>
              <td>
                <div className="in-others">
                  <span className="in-count"><Siren size={13} aria-hidden /> {h.other_cases.length} other case{h.other_cases.length === 1 ? '' : 's'}</span>
                  {h.other_cases.map((o) => <OtherCaseCell key={o.case_key} o={o} />)}
                </div>
              </td>
              <td className="in-actions">
                {h.entity_id != null && (
                  <IconButton size="sm" variant="ghost" label="Show items in Analyse" icon={<ArrowUpRight size={15} />}
                    onClick={() => nav(analyseHref(cid, { filters: { entity: [h.entity_id!] } }))} />
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SearchCard({ cid }: { cid: string }) {
  const notify = useNotify();
  const [q, setQ] = useState('');
  const [res, setRes] = useState<SearchResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (v: string) => {
    const s = v.trim();
    if (s.length < 3) { notify('info', 'Enter at least 3 characters'); return; }
    setBusy(true);
    try { setRes(await intelApi.search(s, cid)); } catch (e) { notify('alert', 'Search failed', (e as Error).message); } finally { setBusy(false); }
  };
  return (
    <Card title="Where else have we seen…?" subtitle="Search every case registered on this workstation — phone, e-mail, IBAN, card, UPI, wallet, IMEI, Aadhaar, PAN, vehicle, serial" gap={12}>
      <div className="in-search">
        <SearchField variant="soft" size="md" label="Identifier to look up" placeholder="+91 98765 43210, name@bank, GB82 WEST…, MH12AB1234" value={q} onChange={setQ} onSubmit={run} />
        <Button variant="primary" leadingIcon={<Search size={15} />} loading={busy} onClick={() => run(q)}>Search</Button>
      </div>
      {res && (res.results.length === 0 ? (
        <EmptyState size="sm" icon={<Radar />} title="Not seen in any registered case" description={`${res.cases_registered} case(s) are shared with this workstation's index.`} />
      ) : (
        <ul className="in-results" data-testid="intel-search-results">
          {res.results.map((r) => (
            <li key={`${r.type}:${r.value}`} className="in-result">
              <div className="in-ident">
                <Badge tone="lavender" variant="soft" size="sm">{r.label ?? r.type}</Badge>
                <span className="ui-mono in-ident__v">{r.value}</span>
                {r.match !== 'exact' && <Badge tone="neutral" variant="outline" size="sm">{r.match === 'last4' ? 'last 4 digits' : 'partial match'}</Badge>}
                <span className="ui-small ui-muted">{r.cases.length} case{r.cases.length === 1 ? '' : 's'}</span>
              </div>
              <div className="in-others">{r.cases.map((o) => <OtherCaseCell key={o.case_key} o={o} />)}</div>
            </li>
          ))}
        </ul>
      ))}
    </Card>
  );
}

export function IntelPage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const notify = useNotify();
  const q = useQuery({ queryKey: qk.sub(cid, 'intel', 'hits'), queryFn: ({ signal }) => intelApi.hits(cid, signal) });
  const match = useMutation({
    mutationFn: () => intelApi.match(cid),
    onSuccess: (r) => {
      qc.setQueryData(qk.sub(cid, 'intel', 'hits'), r);
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'intel', 'seen') });
      notify('success', 'Cross-case match complete', `${r.hits.length} identifier(s) seen in ${r.cases.length} other case(s). Recorded in the audit log.`);
    },
    onError: (e) => notify('alert', 'Match failed', (e as Error).message),
  });
  const data = q.data;
  return (
    <div className="xa-page in-page ui-scroll">
      <PageHeader eyebrow="Cross-case intelligence" title="Cross-case hits"
        subtitle="Strong identifiers of this case (phones, e-mails, IBANs, cards, UPI IDs, wallets, IMEI, Aadhaar, PAN, vehicles, device serials) that also occur in other cases processed or opened on this workstation."
        actions={<>
          <Button variant="secondary" leadingIcon={<ShieldCheck size={15} />} onClick={() => nav(`/cases/${encodeURIComponent(cid)}/watchlists`)}>Watch lists</Button>
          <Button variant="primary" leadingIcon={<RefreshCw size={15} />} loading={match.isPending} onClick={() => match.mutate()}>Match now</Button>
        </>} />
      <div className="in-top">
        <div className="in-col">
        <Card gap={10} className="in-stats">
          <div className="in-statrow">
            <StatNumber size="l" value={data ? fmtNum(data.hits.length) : '—'} label="identifiers seen elsewhere" labelPosition="below" />
            <StatNumber size="l" value={data ? fmtNum(data.cases.length) : '—'} label="other cases" labelPosition="below" />
            <StatNumber size="l" value={data ? fmtNum(data.identifiers) : '—'} label="identifiers in this case" labelPosition="below" />
          </div>
          {data && data.cases.length > 0 && (
            <div className="in-caselist">
              {data.cases.map((c) => (
                <span key={c.case_key} className="in-casechip">
                  <b>{c.name}</b><span className="ui-small ui-muted ui-tnum">{c.identifiers} shared identifier{c.identifiers === 1 ? '' : 's'}</span>
                </span>
              ))}
            </div>
          )}
        </Card>
        <SearchCard cid={cid} />
        </div>
        <ShareCard cid={cid} />
      </div>
      <Card padding="none" className="in-card">
        <div className="in-card__head">
          <div><h3 className="ui-title">Identifiers also seen in other cases</h3><div className="ui-small ui-muted">Derived · same normalised identifier — not proof that it is the same person or that the cases are connected</div></div>
        </div>
        {q.isLoading ? <SkeletonGroup label="Loading"><div className="in-pad"><Skeleton lines={4} /></div></SkeletonGroup>
          : q.isError ? <EmptyState title="Could not load" description={(q.error as Error).message} actions={<Button size="sm" onClick={() => q.refetch()}>Retry</Button>} />
            : !data?.hits.length ? (
              <EmptyState icon={<Radar />} title="No cross-case hits"
                description="None of this case's identifiers occurs in another case registered on this workstation. Cases register when they are processed (or when you switch sharing on)." />
            ) : <HitsTable hits={data.hits} cid={cid} />}
      </Card>
    </div>
  );
}
