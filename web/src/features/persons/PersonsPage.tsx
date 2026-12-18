// Route /cases/:caseId/persons — person profiles (examiner-controlled entity resolution): persons list, explainable
// suggestions (accept / reject / "not the same"), and the decision history with undo (analyser/features/persons.py).
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Check, History, Link2Off, Plus, Search, Sparkles, Undo2, UserRound, Users, X } from 'lucide-react';
import { Badge, Button, Card, Chip, Dialog, EmptyState, PillSelect, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { useCaseId } from '../../lib/hooks';
import { fmtDate, fmtNum } from '../../lib/format';
import { toast } from '../../components/ui';
import { analyseHref } from '../../lib/searchState';
import { Page, PageHead, Field, TextInput, TextArea, Pager } from '../../pages/screenKit';
import { personsApi, KINDS, type Suggestion, type Node, type Decision } from './api';
import './persons.css';

const STRENGTH_TONE = { strong: 'success', good: 'info', moderate: 'warn', weak: 'neutral' } as const;
const TYPE_LABEL: Record<string, string> = { new: 'New person', add: 'Add to person', merge: 'Merge persons', name: 'Names only (weak)' };
export const invalidatePersons = (qc: ReturnType<typeof useQueryClient>, cid: string) => qc.invalidateQueries({ queryKey: ['case', cid, 'persons'] });

export function IdentChip({ n, onClick }: { n: { kind: string; kind_label: string; display: string; shared?: boolean; person_id?: number }; onClick?: () => void }) {
  return (
    <Chip size="sm" tone={n.kind === 'device' ? 'cyan' : n.kind === 'name' ? 'neutral' : 'lavender'} onClick={onClick}>
      <span className="pp-kind">{n.kind_label}</span> {n.display}
      {n.shared && <span className="pp-warn" title="Recorded under many unrelated names: treated as shared"> · shared</span>}
      {n.person_id != null && <span className="pp-faint"> · #{n.person_id}</span>}
    </Chip>
  );
}

// ------------------------------------------------------------------ identifier editor (used by create + add dialogs)
export function IdentifierPicker({ cid, value, onChange }: { cid: string; value: { kind: string; value: string }[]; onChange: (v: { kind: string; value: string }[]) => void }) {
  const [q, setQ] = useState('');
  const [kind, setKind] = useState('phone');
  const look = useQuery({ queryKey: ['case', cid, 'persons', 'lookup', q], queryFn: () => personsApi.lookup(cid, q), enabled: q.trim().length >= 2, staleTime: 30_000 });
  const add = (k: string, v: string) => { if (v.trim() && !value.some((x) => x.kind === k && x.value === v)) onChange([...value, { kind: k, value: v.trim() }]); };
  return (
    <div className="pp-picker">
      <div className="pp-row">
        <PillSelect label="Kind" size="sm" value={kind} onChange={setKind} options={KINDS.map((k) => ({ value: k.kind, label: k.label }))} />
        <TextInput value={q} onChange={(e) => setQ(e.target.value)} placeholder="Type a number, address, handle… (search the case)" aria-label="Identifier"
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(kind, q); setQ(''); } }} />
        <Button size="sm" leadingIcon={<Plus size={14} />} disabled={!q.trim()} onClick={() => { add(kind, q); setQ(''); }}>Add</Button>
      </div>
      {kind === 'name' && <p className="pp-faint pp-small">Names are not unique: a name identifier matches chat senders recorded only by name. Use it only when the name is distinctive.</p>}
      {(look.data?.matches.length ?? 0) > 0 && (
        <ul className="pp-lookup" aria-label="Matching identifiers in this case">
          {look.data!.matches.slice(0, 12).map((m) => (
            <li key={m.key}>
              <button type="button" onClick={() => { add(m.kind, m.kind === 'device' ? m.value : m.display || m.value); setQ(''); }}>
                <span className="pp-kind">{m.kind_label}</span> {m.display}
                {m.aliases?.length ? <span className="pp-faint"> — {m.aliases.join(', ')}</span> : null}
                <span className="pp-faint ui-tnum"> · {fmtNum(m.activity)} comms</span>
                {m.person_id != null && <Badge size="sm" tone="lavender" variant="soft">person #{m.person_id}</Badge>}
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="pp-chips">
        {value.map((v) => (
          <Chip key={`${v.kind}:${v.value}`} size="sm" tone="lavender" onRemove={() => onChange(value.filter((x) => x !== v))}>
            <span className="pp-kind">{KINDS.find((k) => k.kind === v.kind)?.label ?? v.kind}</span> {v.value}
          </Chip>
        ))}
      </div>
    </div>
  );
}

function NewPersonDialog({ cid, onClose }: { cid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const nav = useNavigate();
  const [name, setName] = useState('');
  const [notes, setNotes] = useState('');
  const [ids, setIds] = useState<{ kind: string; value: string }[]>([]);
  const save = useMutation({
    mutationFn: () => personsApi.create(cid, { name, notes: notes || undefined, identifiers: ids }),
    onSuccess: (p) => { invalidatePersons(qc, cid); toast('success', 'Person created', 'Recorded as a decision in the audit log.'); onClose(); nav(`/cases/${encodeURIComponent(cid)}/persons/${p.id}`); },
    onError: (e) => toast('error', 'Could not create the person', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} size="lg" title="New person"
      description="A person is your decision that these identifiers belong to one individual. It is your work product, not evidence; every change is audited and can be undone."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!name.trim()} loading={save.isPending} onClick={() => save.mutate()}>Create</Button></>}>
      <div className="pp-form">
        <Field label="Name"><TextInput value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Sam Okoro" autoFocus /></Field>
        <Field label="Identifiers"><IdentifierPicker cid={cid} value={ids} onChange={setIds} /></Field>
        <Field label="Notes"><TextArea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------ suggestions
function SuggestionCard({ cid, s, minConf }: { cid: string; s: Suggestion; minConf: number }) {
  const qc = useQueryClient();
  const nav = useNavigate();
  const [name, setName] = useState(s.proposed_name ?? '');
  const [why, setWhy] = useState(false);
  const done = () => invalidatePersons(qc, cid);
  const accept = useMutation({
    mutationFn: () => personsApi.accept(cid, s.sig, s.type === 'new' ? name || undefined : undefined, minConf),
    onSuccess: (r) => { done(); toast('success', s.type === 'merge' ? 'Persons merged' : s.type === 'add' ? 'Identifiers added' : 'Person created', `Decision #${r.decision} — undo it from the history if needed.`); },
    onError: (e) => toast('error', 'Could not apply the suggestion', (e as Error).message),
  });
  const reject = useMutation({
    mutationFn: (b: { sig?: string; title?: string; pair?: [string, string] }) => personsApi.reject(cid, b),
    onSuccess: () => { done(); toast('info', 'Rejected', 'It will not be suggested again (undo from the history).'); },
    onError: (e) => toast('error', 'Could not reject', (e as Error).message),
  });
  const node = (k: string) => s.identifiers.find((n) => n.key === k);
  return (
    <Card padding="md" className={`pp-sug pp-sug--${s.type}`}>
      <div className="pp-sug__head">
        <Badge size="sm" tone="neutral" variant="outline" caps={false}>{TYPE_LABEL[s.type]}</Badge>
        <Badge size="sm" tone={STRENGTH_TONE[s.strength]} variant="soft" dot>{s.strength} · {s.confidence.toFixed(2)}</Badge>
        <b className="pp-sug__title">{s.title}</b>
        {s.activity > 0 && <span className="pp-faint ui-tnum pp-small">{fmtNum(s.activity)} comms</span>}
      </div>
      {s.identifiers.length > 0 && <div className="pp-chips">{s.identifiers.map((n) => <IdentChip key={n.key} n={n} />)}</div>}
      {s.aliases.length > 0 && <p className="pp-small pp-faint">Recorded as: {s.aliases.map((a) => `${a.name} (${a.count})`).join(' · ')}</p>}
      <ul className="pp-explain">{s.explain.map((t, i) => <li key={i}>{t}</li>)}</ul>
      {s.links.length > 0 && (
        <>
          <Button size="sm" variant="ghost" onClick={() => setWhy((w) => !w)}>{why ? 'Hide records' : `Show the ${s.links.reduce((n, l) => n + l.records, 0)} records behind this`}</Button>
          {why && (
            <ul className="pp-links">
              {s.links.map((l) => (
                <li key={`${l.a}|${l.b}`}>
                  <div className="pp-row">
                    <span><b>{node(l.a)?.display}</b> ↔ <b>{node(l.b)?.display}</b> · {l.basis_labels.join('; ')} · {l.conf.toFixed(2)}</span>
                    <Button size="sm" variant="ghost" leadingIcon={<Link2Off size={13} />} onClick={() => reject.mutate({ pair: [l.a, l.b] })}>Not the same</Button>
                  </div>
                  <ul>{l.sources.map((x) => (
                    <li key={`${x.artifact_id}`}><button type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: x.item_id }))}>{x.title || x.type}</button>
                      <span className="pp-faint pp-small"> · artifact {x.artifact_id} · item {x.item_id}</span></li>
                  ))}</ul>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      <div className="pp-sug__actions">
        {s.type === 'new' && <TextInput value={name} onChange={(e) => setName(e.target.value)} placeholder="Name for the new person" aria-label="Name for the new person" />}
        {s.type === 'name' ? (
          s.persons.map((p) => <Button key={p.id} size="sm" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/persons/${p.id}`)}>Open #{p.id}</Button>)
        ) : (
          <Button size="sm" variant="primary" leadingIcon={<Check size={14} />} loading={accept.isPending} onClick={() => accept.mutate()}>
            {s.type === 'merge' ? 'Merge' : s.type === 'add' ? 'Add identifiers' : 'Create person'}
          </Button>
        )}
        <Button size="sm" variant="ghost" leadingIcon={<X size={14} />} onClick={() => reject.mutate({ sig: s.sig, title: s.title })}>{s.type === 'name' ? 'Dismiss' : 'Reject'}</Button>
      </div>
    </Card>
  );
}

function Suggestions({ cid }: { cid: string }) {
  const [type, setType] = useState('');
  const [minConf, setMinConf] = useState(0.6);
  const [q, setQ] = useState('');
  const [page, setPage] = useState(1);
  const { data, isLoading, error } = useQuery({
    queryKey: ['case', cid, 'persons', 'suggestions', type, minConf, q, page],
    queryFn: () => personsApi.suggestions(cid, { type: type || undefined, min_conf: minConf, q: q || undefined, page, page_size: 25 }),
    placeholderData: (p) => p,
  });
  return (
    <div className="pp-col">
      <p className="pp-note">{data?.label ?? 'Suggestions are investigative aids.'} Nothing is merged until you accept it.</p>
      <div className="pp-row pp-filters">
        {(['', 'merge', 'add', 'new', 'name'] as const).map((t) => (
          <Chip key={t || 'all'} size="sm" tone="outline" selected={type === t} onClick={() => { setType(t); setPage(1); }}>
            {t ? TYPE_LABEL[t] : 'All'}{t && data?.counts[t] != null ? <span className="pp-count ui-tnum"> {data.counts[t]}</span> : null}
          </Chip>
        ))}
        <PillSelect label="Minimum confidence" size="sm" value={String(minConf)} onChange={(v) => { setMinConf(Number(v)); setPage(1); }}
          options={[{ value: '0.6', label: '≥ 0.60 (all links)' }, { value: '0.75', label: '≥ 0.75' }, { value: '0.9', label: '≥ 0.90 (strong only)' }]} />
        <TextInput value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} placeholder="Filter by number, address, name…" aria-label="Filter suggestions" />
      </div>
      {error ? <EmptyState title="Could not load suggestions" description={(error as Error).message} /> : isLoading ? (
        <SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} variant="rect" height={110} />)}</SkeletonGroup>
      ) : !data?.items.length ? (
        <Card padding="lg"><EmptyState icon={<Sparkles />} title="No suggestions" description={`Nothing to suggest at this confidence. ${data ? `${fmtNum(data.records)} identity records, ${fmtNum(data.identifiers)} identifiers examined.` : ''}`} /></Card>
      ) : (
        <>
          {data.items.map((s) => <SuggestionCard key={s.sig} cid={cid} s={s} minConf={minConf} />)}
          <Pager page={page} pageSize={data.page_size} total={data.total} onPage={setPage} />
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ decisions
export function DecisionList({ cid, person }: { cid: string; person?: number }) {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({ queryKey: ['case', cid, 'persons', 'decisions', person ?? 0], queryFn: () => personsApi.decisions(cid, person) });
  const undo = useMutation({
    mutationFn: (d: Decision) => personsApi.undo(cid, d.id),
    onSuccess: (r) => { invalidatePersons(qc, cid); toast('info', 'Undone', `Recorded as decision #${r.decision}.`); },
    onError: (e) => toast('error', 'Cannot undo', (e as Error).message),
  });
  if (isLoading) return <SkeletonGroup>{[1, 2].map((i) => <Skeleton key={i} width="70%" />)}</SkeletonGroup>;
  if (!data?.items.length) return <EmptyState icon={<History />} title="No decisions yet" />;
  return (
    <ol className="pp-decisions">
      {data.items.map((d) => (
        <li key={d.id} className={d.undone_at ? 'is-undone' : undefined}>
          <span className="ui-tnum pp-faint">#{d.id}</span>
          <span className="ui-tnum pp-faint">{fmtDate(d.at)}</span>
          <Badge size="sm" tone="neutral" variant="outline" caps={false}>{d.action}</Badge>
          <span className="pp-grow">{d.summary}{d.actor ? <span className="pp-faint"> — {d.actor}</span> : null}{d.undone_at ? <span className="pp-faint"> (undone {fmtDate(d.undone_at)})</span> : null}</span>
          {!d.undone_at && d.action !== 'undo' && <Button size="sm" variant="ghost" leadingIcon={<Undo2 size={13} />} onClick={() => undo.mutate(d)}>Undo</Button>}
        </li>
      ))}
    </ol>
  );
}

// ------------------------------------------------------------------ page
export function PersonsPage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const [sp, setSp] = useSearchParams();
  const tab = sp.get('tab') || 'persons';
  const [q, setQ] = useState('');
  const [creating, setCreating] = useState(false);
  const { data, isLoading, error } = useQuery({ queryKey: ['case', cid, 'persons', 'list', q], queryFn: () => personsApi.list(cid, q || undefined), placeholderData: (p) => p });
  const sugg = useQuery({ queryKey: ['case', cid, 'persons', 'suggestions', 'count'], queryFn: () => personsApi.suggestions(cid, { page_size: 1 }), staleTime: 30_000 });
  return (
    <Page className="pp-page">
      <PageHead title="Persons" subtitle="People in the case as you have resolved them: one profile per person across phone numbers, e-mail addresses, chat accounts, UPI IDs and devices. Suggestions show the records behind them; nothing is merged without your decision."
        badge={data ? <Badge tone="neutral" variant="soft" size="sm">{fmtNum(data.counts.active ?? 0)} persons</Badge> : undefined}
        actions={<>
          <Button variant="secondary" leadingIcon={<Users size={15} />} onClick={() => nav(`/cases/${encodeURIComponent(cid)}/colocation`)}>Co-location</Button>
          <Button variant="primary" leadingIcon={<Plus size={15} />} onClick={() => setCreating(true)}>New person</Button>
        </>} />
      <PillTabs aria-label="Persons view" size="sm" value={tab} onChange={(v) => setSp(v === 'persons' ? {} : { tab: v }, { replace: true })}
        items={[{ id: 'persons', label: 'Persons' }, { id: 'suggestions', label: `Suggestions${sugg.data ? ` (${fmtNum(sugg.data.total)})` : ''}` }, { id: 'history', label: 'Decision history' }]} />
      <div className="pp-body">
        {tab === 'suggestions' ? <Suggestions cid={cid} /> : tab === 'history' ? <Card padding="md"><DecisionList cid={cid} /></Card> : (
          <div className="pp-col">
            <div className="pp-row pp-filters"><Search size={15} aria-hidden /><TextInput value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find a person by name, number, address…" aria-label="Find a person" /></div>
            {error ? <EmptyState title="Could not load persons" description={(error as Error).message} /> : isLoading ? (
              <SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} variant="rect" height={64} />)}</SkeletonGroup>
            ) : !data?.items.length ? (
              <Card padding="lg"><EmptyState icon={<UserRound />} title={q ? 'No person matches' : 'No persons yet'}
                description={q ? 'Try another spelling or identifier.' : 'Start from the suggestions — identifiers recorded together in contact cards, accounts and device records — or create a person by hand.'}
                actions={!q ? <><Button variant="primary" onClick={() => setSp({ tab: 'suggestions' })}>See suggestions</Button><Button onClick={() => setCreating(true)}>New person</Button></> : undefined} /></Card>
            ) : (
              <ul className="pp-list">
                {data.items.map((p) => (
                  <li key={p.id}>
                    <button type="button" className="pp-person" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/persons/${p.id}`)}>
                      <span className="pp-avatar" aria-hidden><UserRound size={18} /></span>
                      <span className="pp-person__main">
                        <b>{p.name}</b> <span className="pp-faint ui-tnum">#{p.id}</span>
                        <span className="pp-chips">{p.sample.map((s, i) => <Chip key={i} size="sm" tone={s.kind === 'device' ? 'cyan' : 'lavender'}>{s.display}</Chip>)}</span>
                      </span>
                      <span className="pp-faint pp-small ui-tnum">{fmtNum(p.n_ident)} identifiers · {fmtNum(p.n_items)} items</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <p className="pp-note">{data?.label}</p>
          </div>
        )}
      </div>
      {creating && <NewPersonDialog cid={cid} onClose={() => setCreating(false)} />}
    </Page>
  );
}

export type { Node };
