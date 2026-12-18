// Route /cases/:caseId/persons/:personId — one person's profile: identifiers (with the evidence each was attached on),
// aliases, devices, communications, e-mails, money, locations, watch-list / other-case hits, findings, timeline and the
// decision history. Export to Word / PDF / Excel (analyser/features/persons_profile.py).
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, FileDown, FileSpreadsheet, FileText, Filter, MapPin, Pencil, Plus, Scissors, Trash2, UserRound, Users } from 'lucide-react';
import { api } from '../../api/client';
import { Badge, Button, Card, Checkbox, Chip, Dialog, EmptyState, Menu, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { useCaseDetail, useCaseId } from '../../lib/hooks';
import { fmtDate, fmtNum, useCaseTz } from '../../lib/format';
import { toast } from '../../components/ui';
import { analyseHref } from '../../lib/searchState';
import { Page, PageHead, Field, TextInput, TextArea, Pager } from '../../pages/screenKit';
import { saveCaseExport } from '../exports/save';
import { personsApi, type Profile } from './api';
import { DecisionList, IdentifierPicker, invalidatePersons } from './PersonsPage';
import './persons.css';

function ExportMenu({ cid, pid }: { cid: string; pid: number }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const cs = useCaseDetail(cid).data;
  const tz = useCaseTz();
  const run = async (f: 'docx' | 'pdf' | 'xlsx') => {
    try {
      const r = await personsApi.export(cid, pid, f, tz);
      toast('info', 'Profile exported', `${r.file} · SHA-256 ${r.sha256.slice(0, 16)}… recorded in the audit log`);
      await saveCaseExport(cid, cs?.path, r.file, r.sha256, r.bytes);
    } catch (e) { toast('error', 'Export failed', (e as Error).message); }
  };
  return (
    <>
      <Button ref={setAnchor} variant="secondary" leadingIcon={<FileDown size={15} />} onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open}>Export</Button>
      <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} placement="bottom-end" aria-label="Export profile" items={[
        { id: 'docx', label: 'Word', icon: <FileText size={14} />, description: 'Identifiers with how each was linked, comms, money, locations, decisions', onSelect: () => run('docx') },
        { id: 'pdf', label: 'PDF', icon: <FileText size={14} />, onSelect: () => run('pdf') },
        { id: 'xlsx', label: 'Excel', icon: <FileSpreadsheet size={14} />, description: 'One sheet per section + source & integrity sheet', onSelect: () => run('xlsx') },
      ]} />
    </>
  );
}

function EditDialog({ cid, p, onClose }: { cid: string; p: Profile['person']; onClose: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState(p.name);
  const [notes, setNotes] = useState(p.notes ?? '');
  const [photo, setPhoto] = useState(p.photo_item_id ? String(p.photo_item_id) : '');
  const save = useMutation({
    mutationFn: () => personsApi.update(cid, p.id, { name, notes: notes || null, photo_item_id: photo ? Number(photo) : null }),
    onSuccess: () => { invalidatePersons(qc, cid); onClose(); },
    onError: (e) => toast('error', 'Could not save', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} size="md" title={`Edit person #${p.id}`}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} disabled={!name.trim()} onClick={() => save.mutate()}>Save</Button></>}>
      <div className="pp-form">
        <Field label="Name"><TextInput value={name} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Photo (item ID of a picture)" hint="Any picture item of the case; shown on the profile"><TextInput value={photo} onChange={(e) => setPhoto(e.target.value.replace(/\D/g, ''))} className="ui-mono" /></Field>
        <Field label="Notes"><TextArea rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
      </div>
    </Dialog>
  );
}

function Section({ title, count, children, actions, wide }: { title: string; count?: number; children: React.ReactNode; actions?: React.ReactNode; wide?: boolean }) {
  return (
    <Card padding="md" className={`pp-section${wide ? ' pp-section--wide' : ''}`}>
      <div className="pp-section__head"><h2>{title}{count != null && <span className="pp-faint ui-tnum"> · {fmtNum(count)}</span>}</h2>{actions}</div>
      {children}
    </Card>
  );
}

function CommsList({ cid, pid }: { cid: string; pid: number }) {
  const nav = useNavigate();
  const [page, setPage] = useState(1);
  const [channel, setChannel] = useState('');
  const { data } = useQuery({ queryKey: ['case', cid, 'persons', 'comms', pid, channel, page], queryFn: () => personsApi.comms(cid, pid, { channel: channel || undefined, page, page_size: 50 }), placeholderData: (p) => p });
  return (
    <>
      <div className="pp-row">{['', 'chat', 'sms', 'call', 'email'].map((c) => <Chip key={c || 'all'} size="sm" tone="outline" selected={channel === c} onClick={() => { setChannel(c); setPage(1); }}>{c || 'All'}</Chip>)}</div>
      <table className="pp-table">
        <thead><tr><th>Time</th><th>Channel</th><th /><th>From</th><th>To</th><th>Record</th></tr></thead>
        <tbody>{(data?.items ?? []).map((r) => (
          <tr key={r.id}>
            <td className="ui-tnum">{fmtDate(r.ts)}</td><td>{r.channel}</td><td>{r.direction === 'out' ? '→' : '←'}</td>
            <td>{r.sender}</td><td>{r.recipient}</td>
            <td>{r.item_id ? <button type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: r.item_id! }))}>{r.title || r.item_name}</button> : r.title}</td>
          </tr>
        ))}</tbody>
      </table>
      {data && <Pager page={page} pageSize={50} total={data.total} onPage={setPage} />}
    </>
  );
}

function Timeline({ cid, pid }: { cid: string; pid: number }) {
  const nav = useNavigate();
  const [page, setPage] = useState(1);
  const { data } = useQuery({ queryKey: ['case', cid, 'persons', 'timeline', pid, page], queryFn: () => personsApi.timeline(cid, pid, page), placeholderData: (p) => p });
  if (!data?.items.length) return <EmptyState title="No dated events" />;
  return (
    <>
      <ol className="pp-timeline">{data.items.map((e, i) => (
        <li key={i}><span className="ui-tnum pp-faint">{fmtDate(e.ts)}</span><Badge size="sm" tone="neutral" variant="outline" caps={false}>{e.kind}</Badge>
          {e.item_id ? <button type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: e.item_id! }))}>{e.text}</button> : <span>{e.text}</span>}</li>
      ))}</ol>
      <Pager page={page} pageSize={data.page_size} total={data.total} onPage={setPage} />
    </>
  );
}

export function PersonProfilePage() {
  const cid = useCaseId();
  const { personId } = useParams();
  const pid = Number(personId);
  const nav = useNavigate();
  const qc = useQueryClient();
  const [tab, setTab] = useState('overview');
  const [edit, setEdit] = useState(false);
  const [adding, setAdding] = useState(false);
  const [newIds, setNewIds] = useState<{ kind: string; value: string }[]>([]);
  const [splitSel, setSplitSel] = useState<number[]>([]);
  const [splitName, setSplitName] = useState('');
  const [mergeOpen, setMergeOpen] = useState(false);
  const [mergeIds, setMergeIds] = useState<number[]>([]);
  const [delOpen, setDelOpen] = useState(false);
  const { data: p, isLoading, error } = useQuery({ queryKey: ['case', cid, 'persons', 'profile', pid], queryFn: () => personsApi.profile(cid, pid), enabled: pid > 0 });
  const others = useQuery({ queryKey: ['case', cid, 'persons', 'list', ''], queryFn: () => personsApi.list(cid), enabled: mergeOpen });
  const done = (msg: string) => { invalidatePersons(qc, cid); toast('success', msg, 'Recorded as a decision (undo from the history).'); };
  const fail = (e: unknown) => toast('error', 'Not changed', (e as Error).message);
  const addM = useMutation({ mutationFn: (move: boolean) => personsApi.addIdentifiers(cid, pid, newIds, move), onSuccess: () => { setAdding(false); setNewIds([]); done('Identifiers added'); }, onError: fail });
  const rmM = useMutation({ mutationFn: (iid: number) => personsApi.removeIdentifier(cid, pid, iid), onSuccess: () => done('Identifier removed'), onError: fail });
  const splitM = useMutation({ mutationFn: () => personsApi.split(cid, pid, splitSel, splitName), onSuccess: (np) => { setSplitSel([]); setSplitName(''); done('Split into a new person'); nav(`/cases/${encodeURIComponent(cid)}/persons/${np.id}`); }, onError: fail });
  const mergeM = useMutation({ mutationFn: () => personsApi.merge(cid, pid, mergeIds), onSuccess: () => { setMergeOpen(false); setMergeIds([]); done('Persons merged'); }, onError: fail });
  const delM = useMutation({ mutationFn: () => personsApi.remove(cid, pid), onSuccess: () => { setDelOpen(false); done('Person deleted'); nav(`/cases/${encodeURIComponent(cid)}/persons`); }, onError: fail });

  if (error) return <Page><EmptyState title="Could not load the person" description={(error as Error).message} /></Page>;
  if (isLoading || !p) return <Page><SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} variant="rect" height={120} />)}</SkeletonGroup></Page>;
  const per = p.person;
  const active = per.status === 'active';
  const go = (to: string) => nav(`/cases/${encodeURIComponent(cid)}/${to}`);
  return (
    <Page className="pp-page">
      <PageHead
        title={<span className="pp-title">
          {p.photo_item_id ? <img className="pp-photo" src={api.thumbUrl(cid, p.photo_item_id)} alt="" title={p.photo_basis} /> : <span className="pp-avatar pp-avatar--lg" aria-hidden><UserRound size={26} /></span>}
          {per.name}<span className="pp-faint ui-tnum"> #{per.id}</span></span>}
        subtitle={<>{p.label}{per.notes ? <><br /><i>{per.notes}</i></> : null}</>}
        badge={per.status !== 'active' ? <Badge tone="warn" variant="soft" size="sm">{per.status}{per.merged_into ? ` into #${per.merged_into}` : ''}</Badge> : undefined}
        actions={<>
          <Button variant="ghost" leadingIcon={<ArrowLeft size={15} />} onClick={() => go('persons')}>Persons</Button>
          <Button variant="secondary" leadingIcon={<Filter size={15} />} disabled={!p.items} onClick={() => nav(analyseHref(cid, { filters: { person: [pid] } }))}>Items in Analyse ({fmtNum(p.items)})</Button>
          <Button variant="secondary" leadingIcon={<Users size={15} />} onClick={() => go(`colocation?a=person:${pid}`)}>Co-location</Button>
          {active && <Button variant="ghost" leadingIcon={<Pencil size={15} />} onClick={() => setEdit(true)}>Edit</Button>}
          <ExportMenu cid={cid} pid={pid} />
        </>} />
      <PillTabs aria-label="Profile sections" size="sm" value={tab} onChange={setTab} items={[
        { id: 'overview', label: 'Overview' }, { id: 'comms', label: `Communications (${fmtNum(p.comms.total)})` },
        { id: 'money', label: `Money (${fmtNum(p.money.items.length)})` }, { id: 'locations', label: `Locations (${fmtNum(p.locations.total)})` },
        { id: 'timeline', label: 'Timeline' }, { id: 'history', label: 'Decisions' }]} />
      <div className="pp-grid">
        {tab === 'overview' && <>
          <Section wide title="Identifiers" count={p.identifiers.length} actions={active ? <span className="pp-row">
            <Button size="sm" leadingIcon={<Plus size={14} />} onClick={() => setAdding(true)}>Add</Button>
            <Button size="sm" variant="ghost" onClick={() => setMergeOpen(true)}>Merge another person in…</Button>
            <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={14} />} onClick={() => setDelOpen(true)} aria-label="Delete person" />
          </span> : undefined}>
            <table className="pp-table">
              <thead><tr>{active && <th aria-label="Select" />}<th>Kind</th><th>Identifier</th><th>Recorded as</th><th>How it was linked</th><th>Records</th><th>Comms</th>{active && <th />}</tr></thead>
              <tbody>{p.identifiers.map((i) => (
                <tr key={i.id}>
                  {active && <td><Checkbox checked={splitSel.includes(i.id)} onChange={() => setSplitSel((s) => (s.includes(i.id) ? s.filter((x) => x !== i.id) : [...s, i.id]))} aria-label={`Select ${i.display}`} /></td>}
                  <td className="pp-nowrap">{i.kind_label}</td><td className="ui-mono" title={i.display && i.display !== i.value ? `as recorded: ${i.display}` : undefined}>{i.kind === 'device' ? i.display : i.value}{i.shared && <Badge size="sm" tone="warn" variant="soft">shared</Badge>}</td>
                  <td>{(i.aliases ?? []).join(', ')}</td>
                  <td className="pp-small">{i.source === 'suggestion' ? (i.basis?.links ?? []).slice(0, 2).flatMap((l) => l.explain.slice(0, 1)).join(' · ') || 'suggestion' : `added by ${i.added_by || 'examiner'}`}</td>
                  <td className="ui-tnum">{fmtNum(i.records ?? 0)}</td><td className="ui-tnum">{fmtNum(i.activity ?? 0)}</td>
                  {active && <td><Button size="sm" variant="ghost" leadingIcon={<Trash2 size={13} />} onClick={() => rmM.mutate(i.id)} aria-label={`Remove ${i.display}`} /></td>}
                </tr>
              ))}</tbody>
            </table>
            {active && splitSel.length > 0 && (
              <div className="pp-row pp-split">
                <Scissors size={15} aria-hidden /> Split {splitSel.length} identifier(s) into a new person:
                <TextInput value={splitName} onChange={(e) => setSplitName(e.target.value)} placeholder="Name of the new person" aria-label="Name of the new person" />
                <Button size="sm" variant="primary" disabled={!splitName.trim()} loading={splitM.isPending} onClick={() => splitM.mutate()}>Split</Button>
              </div>
            )}
          </Section>
          <Section title="Names recorded for these identifiers" count={p.aliases.length}>
            {p.aliases.length ? <div className="pp-chips">{p.aliases.map((a) => <Chip key={a.name} size="sm" tone="neutral">{a.name} <span className="pp-faint ui-tnum">{a.count} · {a.sources.join(', ')}</span></Chip>)}</div> : <span className="pp-faint">None recorded.</span>}
          </Section>
          <Section title="Devices" count={p.devices.length}>
            {p.devices.length ? <ul className="pp-plain">{p.devices.map((d) => <li key={d.evidence_id}><b>{d.label}</b>{d.custodian ? ` (${d.custodian})` : ''} <span className="pp-faint pp-small">{Object.entries(d.device ?? {}).map(([k, v]) => `${k}: ${String(v)}`).join(' · ')}</span></li>)}</ul> : <span className="pp-faint">No device linked. Add a “Device (evidence id)” identifier for a phone that belongs to this person.</span>}
          </Section>
          <Section title="Most frequent counterparts" count={p.comms.counterparts.length}>
            <table className="pp-table"><thead><tr><th>Counterpart</th><th>Known as</th><th>Person</th><th>Records</th><th>Sent / received</th></tr></thead>
              <tbody>{p.comms.counterparts.slice(0, 12).map((c) => (
                <tr key={c.party}><td className="ui-mono">{c.party}</td><td>{c.alias ?? ''}</td>
                  <td>{c.person_id ? <button type="button" className="pp-link" onClick={() => go(`persons/${c.person_id}`)}>#{c.person_id} {c.person}</button> : ''}</td>
                  <td className="ui-tnum">{fmtNum(c.count)}</td><td className="ui-tnum">{fmtNum(c.sent)} / {fmtNum(c.received)}</td></tr>
              ))}</tbody></table>
          </Section>
          <Section title="Watch lists & other cases">
            {!p.intel.available ? <span className="pp-faint">The workstation intelligence store is not set up.</span> : <>
              {p.intel.error && <p className="pp-warn">{p.intel.error}</p>}
              {p.intel.watchlist.length ? <ul className="pp-plain">{p.intel.watchlist.map((w, i) => <li key={i}><Badge size="sm" tone={w.match.startsWith('name') ? 'neutral' : 'alert'} variant="soft">{w.list}</Badge> {w.kind} {w.matched} <span className="pp-faint">({w.match})</span></li>)}</ul> : <p className="pp-faint">No watch-list hits for these identifiers.</p>}
              {p.intel.other_cases.length ? <ul className="pp-plain">{p.intel.other_cases.map((h, i) => <li key={i}>{h.label} {h.value}: seen in {h.other_cases.length} other case(s) — {[...new Set(h.other_cases.map((o) => o.name || o.case_key))].slice(0, 8).join(', ')}{new Set(h.other_cases.map((o) => o.name || o.case_key)).size > 8 ? '…' : ''}</li>)}</ul> : <p className="pp-faint">Not seen in other shared cases.</p>}
              {p.intel.note && <p className="pp-note">{p.intel.note}</p>}
            </>}
          </Section>
          <Section title="Findings & chronology" count={p.findings.length + p.facts.length}>
            <ul className="pp-plain">
              {p.findings.map((f) => <li key={`f${f.id}`}><button type="button" className="pp-link" onClick={() => go(`findings?finding=${f.id}`)}>Finding #{f.id}: {f.title}</button> <span className="pp-faint">{f.significance}</span></li>)}
              {p.facts.map((f) => <li key={`c${f.id}`}><button type="button" className="pp-link" onClick={() => go('chronology')}>Fact {f.date_local ?? 'undated'}: {f.description}</button> <span className="pp-faint">{f.status}</span></li>)}
            </ul>
            {!p.findings.length && !p.facts.length && <span className="pp-faint">No findings on items reached by these identifiers.</span>}
          </Section>
          <Section title="Contact cards and account records" count={p.contact_cards.length}>
            <ul className="pp-plain">{p.contact_cards.map((c) => <li key={c.artifact_id}><button type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: c.item_id }))}>{c.title}</button> <span className="pp-faint pp-small">{c.type}{c.app ? ` · ${c.app}` : ''} · artifact {c.artifact_id}{c.has_photo ? ' · has photo' : ''}</span></li>)}</ul>
          </Section>
        </>}
        {tab === 'comms' && <>
          <Section title="By channel"><div className="pp-chips">{p.comms.channels.map((c) => <Chip key={c.channel} size="sm" tone="lavender">{c.channel} <span className="ui-tnum">{fmtNum(c.count)}</span> <span className="pp-faint">{fmtDate(c.first)} – {fmtDate(c.last)}</span></Chip>)}</div></Section>
          <Section title="Communications"><CommsList cid={cid} pid={pid} /></Section>
          <Section title="E-mails" count={p.emails.length}>
            <table className="pp-table"><thead><tr><th>Sent</th><th>From</th><th>To</th><th>Subject</th></tr></thead>
              <tbody>{p.emails.map((e) => <tr key={e.item_id}><td className="ui-tnum">{fmtDate(e.sent_at)}</td><td>{e.from}</td><td>{e.to.slice(0, 3).join(', ')}</td>
                <td><button type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: e.item_id }))}>{e.subject || '(no subject)'}</button></td></tr>)}</tbody></table>
          </Section>
        </>}
        {tab === 'money' && <Section title="Money" count={p.money.items.length}>
          <p className="pp-note">{p.money.note}</p>
          <div className="pp-row">{(['own', 'counterparty'] as const).map((r) => <Badge key={r} tone="neutral" variant="soft">{r}: {fmtNum(p.money.totals[r].count)} records · debit {p.money.totals[r].debit.toLocaleString('en-IN')} · credit {p.money.totals[r].credit.toLocaleString('en-IN')}</Badge>)}</div>
          <table className="pp-table"><thead><tr><th>Time</th><th>Role</th><th>Direction</th><th>Amount</th><th>Counterparty</th><th>Reference</th></tr></thead>
            <tbody>{p.money.items.map((m) => <tr key={m.artifact_id}><td className="ui-tnum">{fmtDate(m.ts)}</td><td>{m.role}</td><td>{m.direction}</td>
              <td className="ui-tnum">{m.amount == null ? '—' : `${m.amount.toLocaleString('en-IN')} ${m.currency}`}</td>
              <td><button type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: m.item_id }))}>{m.counterparty_name || m.counterparty || '—'}</button></td><td className="ui-mono">{m.upi_ref ?? ''}</td></tr>)}</tbody></table>
        </Section>}
        {tab === 'locations' && <Section title="Locations" count={p.locations.total} actions={<Button size="sm" leadingIcon={<MapPin size={14} />} onClick={() => go('locations')}>Locations map</Button>}>
          <p className="pp-note">Each position is labelled with whose position it is: the device's own location record, a picture on the device (camera position — the picture may have been received), or a map link the person sent.</p>
          <div className="pp-chips">{Object.entries(p.locations.by_attribution).map(([k, n]) => <Chip key={k} size="sm" tone="neutral">{k} {n}</Chip>)}{p.locations.places.map((x) => <Chip key={x.place} size="sm" tone="cyan">{x.place} <span className="ui-tnum">{x.count}</span></Chip>)}</div>
          <table className="pp-table"><thead><tr><th>Time</th><th>Position</th><th>Near</th><th>Basis</th><th>Record</th></tr></thead>
            <tbody>{p.locations.items.map((l, i) => <tr key={i}><td className="ui-tnum">{fmtDate(l.ts)}{l.time_uncertain && <Badge size="sm" tone="warn" variant="soft">clock</Badge>}</td>
              <td className="ui-mono"><a href={l.maps_url} target="_blank" rel="noreferrer">{l.lat.toFixed(5)}, {l.lon.toFixed(5)}</a></td><td>{l.place?.name ?? ''}</td><td className="pp-small">{l.attribution_label}</td>
              <td><button type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: l.item_id }))}>item {l.item_id}</button></td></tr>)}</tbody></table>
        </Section>}
        {tab === 'timeline' && <Section title="Timeline"><Timeline cid={cid} pid={pid} /></Section>}
        {tab === 'history' && <Section title="Decision history"><DecisionList cid={cid} person={pid} /></Section>}
      </div>
      {edit && <EditDialog cid={cid} p={per} onClose={() => setEdit(false)} />}
      <Dialog open={adding} onClose={() => setAdding(false)} size="lg" title="Add identifiers"
        description="Identifiers you add are your decision; the change is audited and can be undone."
        footer={<><Button variant="ghost" onClick={() => setAdding(false)}>Cancel</Button>
          <Button variant="ghost" disabled={!newIds.length} onClick={() => addM.mutate(true)} title="Also move identifiers that belong to another person">Add & move</Button>
          <Button variant="primary" disabled={!newIds.length} loading={addM.isPending} onClick={() => addM.mutate(false)}>Add</Button></>}>
        <IdentifierPicker cid={cid} value={newIds} onChange={setNewIds} />
      </Dialog>
      <Dialog open={mergeOpen} onClose={() => setMergeOpen(false)} size="md" title={`Merge into #${pid} ${per.name}`}
        description="The selected persons' identifiers move to this person; they are marked as merged. Merge only when the evidence shows they are the same person — undo is available."
        footer={<><Button variant="ghost" onClick={() => setMergeOpen(false)}>Cancel</Button><Button variant="primary" disabled={!mergeIds.length} loading={mergeM.isPending} onClick={() => mergeM.mutate()}>Merge {mergeIds.length}</Button></>}>
        <div className="pp-picklist">{(others.data?.items ?? []).filter((o) => o.id !== pid).map((o) => (
          <Checkbox key={o.id} checked={mergeIds.includes(o.id)} onChange={() => setMergeIds((s) => (s.includes(o.id) ? s.filter((x) => x !== o.id) : [...s, o.id]))}
            label={<span>#{o.id} {o.name} <span className="pp-faint">{o.sample.map((x) => x.display).join(', ')}</span></span>} />
        ))}</div>
      </Dialog>
      <Dialog open={delOpen} onClose={() => setDelOpen(false)} size="sm" title={`Delete person #${pid}?`} description="The identifiers are detached; the decision can be undone from the history."
        footer={<><Button variant="ghost" onClick={() => setDelOpen(false)}>Cancel</Button><Button variant="danger" loading={delM.isPending} onClick={() => delM.mutate()}>Delete</Button></>} />
    </Page>
  );
}
