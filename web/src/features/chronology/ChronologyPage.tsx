// Route /cases/:caseId/chronology — fact chronology (Case-Dynamics-style): dated statements of fact proposed from
// findings or entered by the examiner, grouped by day; filters by person / issue / status; Word, PDF and Excel export.
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Bookmark, CalendarClock, FileDown, FileSpreadsheet, FileText, Pencil, Plus, Sparkles, Trash2, Users } from 'lucide-react';
import { Badge, Button, Card, Checkbox, Chip, Dialog, EmptyState, Menu, PillSelect, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { useCaseId } from '../../lib/hooks';
import { useCaseTz, fmtNum } from '../../lib/format';
import { toast } from '../../components/ui';
import { useCaseDetail } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { Page, PageHead, Field, TextInput, TextArea } from '../../pages/screenKit';
import { saveCaseExport } from '../exports/save';
import { XlsxButton } from '../exports';
import { chronoApi, type Fact, type FactBody, type FactFilters, type FactStatus, type FactSignificance, type Precision } from './api';
import './chronology.css';

const STATUS: Record<FactStatus, { label: string; tone: 'success' | 'alert' | 'warn' }> = {
  agreed: { label: 'Agreed', tone: 'success' }, disputed: { label: 'Disputed', tone: 'alert' }, under_review: { label: 'Under review', tone: 'warn' },
};
const SIG: Record<FactSignificance, string> = { key: 'Key', supporting: 'Supporting', background: 'Background' };
const PREC: Record<Precision, string> = { exact: 'Exact date & time', day: 'Day', month: 'Month', approx: 'Approximate' };
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const WD = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

function dayTitle(day: string): string {
  if (!day) return 'Undated';
  const [y, m, d] = day.split('-').map(Number);
  if (!d) return `${MON[m - 1]} ${y} (month only)`;
  const wd = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
  return `${WD[wd]} ${d} ${MON[m - 1]} ${y}`;
}
const timeOf = (f: Fact) => (f.date_local && f.date_local.includes('T') && (f.precision === 'exact' || f.precision === 'approx') ? `${f.precision === 'approx' ? 'c. ' : ''}${f.date_local.slice(11, 16)}` : f.precision === 'approx' ? 'approx.' : f.precision === 'month' ? 'month' : 'day');
const splitList = (s: string) => s.split(/[,;\n]/).map((x) => x.trim()).filter(Boolean);

// ------------------------------------------------------------------ editor
function FactEditor({ cid, fact, onClose }: { cid: string; fact: Fact | 'new'; onClose: () => void }) {
  const qc = useQueryClient();
  const caseTz = useCaseTz();
  const f = fact === 'new' ? null : fact;
  const [precision, setPrecision] = useState<Precision>(f?.precision ?? 'exact');
  const [date, setDate] = useState(f?.date_local ? f.date_local.slice(0, f.precision === 'month' ? 7 : f.date_local.includes('T') ? 16 : 10) : '');
  const [zone, setZone] = useState(f?.zone ?? caseTz);
  const [desc, setDesc] = useState(f?.description ?? '');
  const [people, setPeople] = useState((f?.people ?? []).map((p) => p.name).join(', '));
  const [issues, setIssues] = useState((f?.issues ?? []).join(', '));
  const [status, setStatus] = useState<FactStatus>(f?.status ?? 'under_review');
  const [sig, setSig] = useState<FactSignificance>(f?.significance ?? 'supporting');
  const [notes, setNotes] = useState(f?.notes ?? '');
  const [findingIds, setFindingIds] = useState<number[]>(f?.finding_ids ?? []);
  const [items, setItems] = useState((f?.item_ids ?? []).join(', '));
  const sugg = useQuery({ queryKey: ['case', cid, 'chrono-people'], queryFn: () => chronoApi.people(cid), staleTime: 60_000 });
  const fl = useQuery({ queryKey: ['case', cid, 'chrono-findings'], queryFn: () => chronoApi.findings(cid), staleTime: 60_000 });
  const inputType = precision === 'month' ? 'month' : precision === 'day' ? 'date' : 'datetime-local';
  const normDate = (v: string) => (precision === 'month' ? v.slice(0, 7) : precision === 'day' ? v.slice(0, 10) : v);
  const save = useMutation({
    mutationFn: () => {
      const body: FactBody = {
        date: date ? normDate(date) : null, zone, precision, description: desc, people: splitList(people), issues: splitList(issues),
        status, significance: sig, notes: notes || null, finding_ids: findingIds,
        item_ids: splitList(items).map(Number).filter((n) => Number.isFinite(n) && n > 0),
      };
      return f ? chronoApi.update(cid, f.id, body) : chronoApi.create(cid, body);
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['case', cid, 'chrono'] }); toast('success', f ? 'Fact updated' : 'Fact added'); onClose(); },
    onError: (e) => toast('error', 'Could not save the fact', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} size="lg" title={f ? `Edit fact #${f.id}` : 'Add a fact'}
      description="A fact is your dated statement, based on the linked findings and items. It is your work product, not evidence; every change is audited."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} disabled={!desc.trim()} onClick={() => save.mutate()}>{f ? 'Save' : 'Add fact'}</Button></>}>
      <div className="ch-form">
        <div className="ch-form__row">
          <Field label="Date precision">
            <PillSelect label="Date precision" size="sm" value={precision} onChange={(v) => { setPrecision(v as Precision); }} options={(Object.keys(PREC) as Precision[]).map((k) => ({ value: k, label: PREC[k] }))} />
          </Field>
          <Field label={precision === 'month' ? 'Month' : precision === 'day' ? 'Day' : 'Date and time'} hint="Leave empty for an undated fact">
            <TextInput type={inputType} value={inputType === 'datetime-local' ? date : normDate(date)} onChange={(e) => setDate(e.target.value)} aria-label="Fact date" />
          </Field>
          <Field label="Time zone" hint="Wall-clock time in this zone">
            <TextInput value={zone} onChange={(e) => setZone(e.target.value)} list="ch-zones" aria-label="Time zone" />
            <datalist id="ch-zones">{[...new Set([caseTz, 'UTC', 'Asia/Kolkata', 'Europe/London'])].map((z) => <option key={z} value={z} />)}</datalist>
          </Field>
        </div>
        <Field label="Fact"><TextArea rows={3} value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="e.g. Ravi Mehta sends the container manifest to Laura Finch and Sam Okoro" /></Field>
        <div className="ch-form__row">
          <Field label="People involved" hint="Comma-separated">
            <TextInput value={people} onChange={(e) => setPeople(e.target.value)} list="ch-people" placeholder="Ravi Mehta, Sam Okoro" />
            <datalist id="ch-people">{(sugg.data?.items ?? []).map((p) => <option key={p} value={p} />)}</datalist>
          </Field>
          <Field label="Issues" hint="Comma-separated, e.g. Concealment, Payment"><TextInput value={issues} onChange={(e) => setIssues(e.target.value)} /></Field>
        </div>
        <div className="ch-form__row">
          <Field label="Status">
            <PillTabs aria-label="Status" size="sm" value={status} onChange={(v) => setStatus(v as FactStatus)} items={(Object.keys(STATUS) as FactStatus[]).map((k) => ({ id: k, label: STATUS[k].label }))} />
          </Field>
          <Field label="Significance">
            <PillTabs aria-label="Significance" size="sm" value={sig} onChange={(v) => setSig(v as FactSignificance)} items={(Object.keys(SIG) as FactSignificance[]).map((k) => ({ id: k, label: SIG[k] }))} />
          </Field>
        </div>
        <Field label={`Linked findings (${findingIds.length})`}>
          <div className="ch-picklist">
            {(fl.data?.items ?? []).map((x) => (
              <Checkbox key={x.id} checked={findingIds.includes(x.id)} label={<span><span className="ui-tnum ch-faint">#{x.id}</span> {x.title}</span>}
                onChange={() => setFindingIds((ids) => (ids.includes(x.id) ? ids.filter((i) => i !== x.id) : [...ids, x.id]))} />
            ))}
            {fl.data && !fl.data.items.length && <span className="ch-faint">No findings in this case yet.</span>}
          </div>
        </Field>
        <div className="ch-form__row">
          <Field label="Linked item IDs" hint="Comma-separated item IDs"><TextInput value={items} onChange={(e) => setItems(e.target.value)} className="ui-mono" /></Field>
        </div>
        <Field label="Examiner notes"><TextArea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------ proposals
function ProposalsDialog({ cid, onClose }: { cid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({ queryKey: ['case', cid, 'chrono', 'proposals'], queryFn: () => chronoApi.proposals(cid) });
  const [picked, setPicked] = useState<number[] | null>(null);
  const items = data?.items ?? [];
  const sel = picked ?? items.filter((p) => p.ts).map((p) => p.finding_id);
  const make = useMutation({
    mutationFn: () => chronoApi.fromFindings(cid, sel),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ['case', cid, 'chrono'] }); toast('success', `${r.items.length} facts added`, 'Status “Under review” — check each date and wording.'); onClose(); },
    onError: (e) => toast('error', 'Could not create facts', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} size="lg" title="Propose facts from findings"
      description="One fact per finding: the date comes from the finding’s record (first quoted message, record time, e-mail sent or document date), the text from your comment or the title, people from senders / recipients. New facts start as “Under review”."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!sel.length} loading={make.isPending} onClick={() => make.mutate()}>Create {sel.length} facts</Button></>}>
      {isLoading ? <SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} width="80%" />)}</SkeletonGroup> : !items.length ? (
        <EmptyState icon={<Bookmark />} title="Nothing to propose" description="Every finding is already used by a fact, or the case has no findings." />
      ) : (
        <div className="ch-props">
          {items.map((p) => (
            <label key={p.finding_id} className="ch-prop">
              <Checkbox checked={sel.includes(p.finding_id)} onChange={() => setPicked(sel.includes(p.finding_id) ? sel.filter((x) => x !== p.finding_id) : [...sel, p.finding_id])} aria-label={`Use finding ${p.finding_id}`} />
              <span className="ch-prop__date ui-tnum">{p.ts ? p.ts.replace('T', ' ').slice(0, 16) + ' UTC' : 'no date'}<small>{p.date_basis ?? ''}</small></span>
              <span className="ch-prop__text"><b>{p.description}</b><small>Finding #{p.finding_id} · {p.title}{p.people.length ? ` · ${p.people.join(', ')}` : ''}</small></span>
            </label>
          ))}
        </div>
      )}
    </Dialog>
  );
}

// ------------------------------------------------------------------ export
function ExportMenu({ cid, filters }: { cid: string; filters: FactFilters }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const cs = useCaseDetail(cid).data;
  const tz = useCaseTz();
  const run = async (format: 'docx' | 'pdf' | 'xlsx') => {
    try {
      const r = await chronoApi.export(cid, { format, filters: { ...filters }, timezone: tz });
      toast('info', `Chronology exported (${r.facts} facts)`, `${r.file} · SHA-256 ${r.sha256.slice(0, 16)}… recorded in the audit log`);
      await saveCaseExport(cid, cs?.path, r.file, r.sha256, r.bytes);
    } catch (e) { toast('error', 'Export failed', (e as Error).message); }
  };
  return (
    <>
      <Button ref={setAnchor} variant="secondary" leadingIcon={<FileDown size={15} />} onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open}>Export</Button>
      <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} placement="bottom-end" aria-label="Export chronology" items={[
        { id: 'docx', label: 'Word (court table)', icon: <FileText size={14} />, description: 'Landscape table: date, fact, people, status, sources with SHA-256', onSelect: () => run('docx') },
        { id: 'pdf', label: 'PDF (court table)', icon: <FileText size={14} />, onSelect: () => run('pdf') },
        { id: 'xlsx', label: 'Excel', icon: <FileSpreadsheet size={14} />, description: 'With a source & integrity sheet', onSelect: () => run('xlsx') },
        { type: 'separator' },
        { type: 'label', label: 'To add the chronology to the court report, tick “Include fact chronology annex” in Reports.' },
      ]} />
    </>
  );
}

// ------------------------------------------------------------------ page
export function ChronologyPage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [sp, setSp] = useSearchParams();
  const filters: FactFilters = { person: sp.get('person') || undefined, issue: sp.get('issue') || undefined, status: sp.get('status') || undefined, significance: sp.get('sig') || undefined };
  const setF = (k: string, v?: string) => setSp((p) => { const n = new URLSearchParams(p); if (v) n.set(k, v); else n.delete(k); return n; }, { replace: true });
  const { data, isLoading, error } = useQuery({ queryKey: ['case', cid, 'chrono', 'list', filters], queryFn: () => chronoApi.list(cid, filters), placeholderData: (p) => p });
  const props = useQuery({ queryKey: ['case', cid, 'chrono', 'proposals'], queryFn: () => chronoApi.proposals(cid) });
  const [edit, setEdit] = useState<Fact | 'new' | null>(null);
  const [proposeOpen, setProposeOpen] = useState(false);
  const [del, setDel] = useState<Fact | null>(null);
  const remove = useMutation({
    mutationFn: (id: number) => chronoApi.remove(cid, id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['case', cid, 'chrono'] }); setDel(null); toast('info', 'Fact deleted', 'The deletion is recorded in the audit log.'); },
  });
  const groups = useMemo(() => {
    const out: { day: string; facts: Fact[] }[] = [];
    for (const f of data?.items ?? []) {
      const d = f.day || '';
      if (!out.length || out[out.length - 1].day !== d) out.push({ day: d, facts: [] });
      out[out.length - 1].facts.push(f);
    }
    return out;
  }, [data]);
  const nProps = props.data?.items.length ?? 0;
  const active = Object.values(filters).some(Boolean);
  return (
    <Page className="ch-page">
      <PageHead title="Chronology" subtitle="Dated statements of fact, each tied to the findings and items it rests on. Your work product — status shows what is agreed and what is disputed."
        badge={data ? <Badge tone="neutral" variant="soft" size="sm">{fmtNum(data.all)} facts</Badge> : undefined}
        actions={<>
          <Button variant="secondary" leadingIcon={<Sparkles size={15} />} onClick={() => setProposeOpen(true)} disabled={!nProps}>Propose from findings{nProps ? ` (${nProps})` : ''}</Button>
          <XlsxButton cid={cid} kind="findings" variant="ghost" label="Findings to Excel" title="Every finding with its provenance (path, hashes, custodian, evidence, excerpt hash) to Excel" />
          <ExportMenu cid={cid} filters={filters} />
          <Button variant="primary" leadingIcon={<Plus size={15} />} onClick={() => setEdit('new')}>Add fact</Button>
        </>} />
      <div className="ch-layout">
        <aside className="ch-side" aria-label="Filters">
          <Card padding="md" className="ch-filter">
            <div className="ui-micro ch-faint">Status</div>
            <div className="ch-chips">
              {(Object.keys(STATUS) as FactStatus[]).map((s) => (
                <Chip key={s} size="sm" tone="outline" selected={filters.status === s} onClick={() => setF('status', filters.status === s ? undefined : s)}>
                  {STATUS[s].label} <span className="ui-tnum ch-count">{data?.counts[s] ?? 0}</span>
                </Chip>
              ))}
            </div>
            <div className="ui-micro ch-faint">Significance</div>
            <div className="ch-chips">
              {(Object.keys(SIG) as FactSignificance[]).map((s) => <Chip key={s} size="sm" tone="outline" selected={filters.significance === s} onClick={() => setF('sig', filters.significance === s ? undefined : s)}>{SIG[s]}</Chip>)}
            </div>
            <div className="ui-micro ch-faint"><Users size={12} aria-hidden /> People</div>
            <div className="ch-chips">
              {(data?.people ?? []).map((p) => <Chip key={p.name} size="sm" tone="lavender" selected={filters.person === p.name} onClick={() => setF('person', filters.person === p.name ? undefined : p.name)}>{p.name} <span className="ui-tnum ch-count">{p.count}</span></Chip>)}
              {data && !data.people.length && <span className="ch-faint">None yet</span>}
            </div>
            <div className="ui-micro ch-faint">Issues</div>
            <div className="ch-chips">
              {(data?.issues ?? []).map((p) => <Chip key={p.name} size="sm" tone="cyan" selected={filters.issue === p.name} onClick={() => setF('issue', filters.issue === p.name ? undefined : p.name)}>{p.name} <span className="ui-tnum ch-count">{p.count}</span></Chip>)}
              {data && !data.issues.length && <span className="ch-faint">None yet</span>}
            </div>
            {active && <Button size="sm" variant="ghost" onClick={() => setSp({}, { replace: true })}>Clear filters</Button>}
          </Card>
        </aside>
        <section className="ch-main" aria-label="Chronology">
          {error ? <EmptyState title="Could not load the chronology" description={(error as Error).message} /> : isLoading ? (
            <SkeletonGroup>{[1, 2, 3, 4].map((i) => <Skeleton key={i} variant="rect" height={90} />)}</SkeletonGroup>
          ) : !data?.items.length ? (
            <Card padding="lg"><EmptyState icon={<CalendarClock />} title={active ? 'No facts match these filters' : 'No facts yet'}
              description={active ? 'Clear a filter to see more.' : 'Propose facts from your findings, or add one by hand. Each fact keeps its sources, status and notes.'}
              actions={!active ? <><Button variant="primary" onClick={() => setProposeOpen(true)} disabled={!nProps}>Propose from findings</Button><Button onClick={() => setEdit('new')}>Add fact</Button></> : undefined} /></Card>
          ) : (
            <ol className="ch-days">
              {groups.map((g) => (
                <li key={g.day || 'undated'} className="ch-day">
                  <h2 className="ch-day__title"><span className="ch-day__dot" aria-hidden />{dayTitle(g.day)}<span className="ch-faint ui-tnum"> · {g.facts.length} {g.facts.length === 1 ? 'fact' : 'facts'}</span></h2>
                  <ol className="ch-facts">
                    {g.facts.map((f) => (
                      <li key={f.id} className={`ch-fact ch-fact--${f.significance}`}>
                        <span className="ch-fact__time ui-tnum" title={f.display_date}>{timeOf(f)}<small>{f.zone && f.date_local?.includes('T') ? f.zone : ''}</small></span>
                        <Card padding="sm" className="ch-fact__card" variant={f.significance === 'key' ? 'raised' : 'default'}>
                          <div className="ch-fact__head">
                            <Badge size="sm" tone={STATUS[f.status].tone} variant="soft" dot>{STATUS[f.status].label}</Badge>
                            {f.significance === 'key' && <Badge size="sm" tone="dark">Key</Badge>}
                            {f.significance === 'background' && <Badge size="sm" tone="neutral" variant="outline">Background</Badge>}
                            {f.source === 'finding' && <Badge size="sm" tone="lavender" variant="outline" caps={false}>from finding</Badge>}
                            <span className="ch-fact__id ui-tnum ch-faint">#{f.id} · {f.display_date}</span>
                            <span className="ch-fact__actions">
                              <Button size="sm" variant="ghost" leadingIcon={<Pencil size={13} />} onClick={() => setEdit(f)}>Edit</Button>
                              <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={13} />} onClick={() => setDel(f)} aria-label={`Delete fact ${f.id}`} />
                            </span>
                          </div>
                          <p className="ch-fact__text">{f.description}</p>
                          {(f.people.length > 0 || f.issues.length > 0) && (
                            <div className="ch-chips">
                              {f.people.map((p) => <Chip key={p.name} size="sm" tone="lavender" onClick={() => setF('person', p.name)}>{p.name}</Chip>)}
                              {f.issues.map((p) => <Chip key={p} size="sm" tone="cyan" onClick={() => setF('issue', p)}>{p}</Chip>)}
                            </div>
                          )}
                          {(f.findings.length > 0 || f.items.length > 0) && (
                            <ul className="ch-src">
                              {f.findings.map((x) => (
                                <li key={`f${x.id}`}><button type="button" className="ch-link" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/findings?finding=${x.id}`)}><Bookmark size={12} aria-hidden /> Finding #{x.id}: {x.title}</button>
                                  {x.sha256 && <span className="ui-mono ch-hash" title={`${x.vpath}\nSHA-256 ${x.sha256}`}>{x.sha256.slice(0, 12)}…</span>}</li>
                              ))}
                              {f.items.filter((x) => !f.findings.some((y) => y.item_id === x.id)).map((x) => (
                                <li key={`i${x.id}`}><button type="button" className="ch-link" onClick={() => nav(analyseHref(cid, { filters: { ids: [x.id] }, item: x.id }))}>Item {x.id}: {x.name}</button>
                                  {x.sha256 && <span className="ui-mono ch-hash" title={`${x.vpath}\nSHA-256 ${x.sha256}`}>{x.sha256.slice(0, 12)}…</span>}</li>
                              ))}
                            </ul>
                          )}
                          {f.notes && <p className="ch-notes"><span className="ui-micro">Notes</span> {f.notes}</p>}
                        </Card>
                      </li>
                    ))}
                  </ol>
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>
      {edit && <FactEditor cid={cid} fact={edit} onClose={() => setEdit(null)} />}
      {proposeOpen && <ProposalsDialog cid={cid} onClose={() => setProposeOpen(false)} />}
      <Dialog open={!!del} onClose={() => setDel(null)} size="sm" title="Delete this fact?" description={del?.description}
        footer={<><Button variant="ghost" onClick={() => setDel(null)}>Cancel</Button><Button variant="danger" loading={remove.isPending} onClick={() => del && remove.mutate(del.id)}>Delete</Button></>} />
    </Page>
  );
}
