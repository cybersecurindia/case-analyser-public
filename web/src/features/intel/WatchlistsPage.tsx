// Route /cases/:caseId/watchlists — watch lists (analyser/features/watchlists.py): shared lists of persons of
// interest and identifiers on this workstation, matched against every case at processing and on demand.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, FileUp, Pencil, Play, PlayCircle, Plus, ShieldAlert, ShieldCheck, Trash2 } from 'lucide-react';
import { Badge, Button, Card, Dialog, EmptyState, IconButton, ListRow, PillSelect, PillTabs, RowList, SearchField, Skeleton, SkeletonGroup } from '../../ui';
import { fmtDate, fmtNum } from '../../lib/format';
import { qk, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { PageHeader, saveApiFile, useNotify } from '../extra/shared';
import { watchApi, type ImportResult, type Priority, type WatchList } from './api';
import { PRIORITY_TONE } from './parts';
import '../extra/extra.css';
import './intel.css';

const d = (iso: string | null | undefined) => fmtDate(iso, { seconds: false, zone: false });
const LISTS_KEY = ['intel', 'watchlists'] as const;
const PLACEHOLDER: Record<string, string> = {
  name: 'Ravi Mehta', alias: 'Ravi Bhai', phone: '+91 98765 43210', email: 'name@example.com', upi: 'name@okaxis',
  wallet: 'bc1q… / 0x…', vehicle: 'MH 12 AB 1234', imei: '356938035643809', iban: 'GB82 WEST 1234 5698 7654 32',
  card: '4111 1111 1111 1111 (stored as hash + last 4)', aadhaar: '2345 6789 0124 (stored as hash + last 4)', pan: 'ABCPM1234F',
  serial: 'AA00000000001234', ip: '203.0.113.7', keyword: 'consignment', regex: 'INV-\\d{4}-\\d{4}',
};

function useInvalidate(cid: string) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: LISTS_KEY });
    qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && (q.queryKey[2] === 'watch' || q.queryKey[2] === 'overview') });
  };
}

// ------------------------------------------------------------------------------------------------ dialogs
function ListDialog({ open, onClose, list, categories, onSaved }: { open: boolean; onClose: () => void; list?: WatchList; categories: string[]; onSaved: (w: WatchList) => void }) {
  const notify = useNotify();
  const [f, setF] = useState<Partial<WatchList>>({});
  useEffect(() => {
    if (open) setF(list ? { ...list, expires_at: list.expires_at ? list.expires_at.slice(0, 10) : null } : { priority: 'medium', category: categories[0], significance: 'review' });
  }, [open, list, categories]);
  const set = (p: Partial<WatchList>) => setF((x) => ({ ...x, ...p }));
  const save = useMutation({
    mutationFn: () => {
      const body = { name: f.name, category: f.category, priority: f.priority, source: f.source, reference: f.reference, description: f.description,
        expires_at: f.expires_at || null, tag_name: f.tag_name || null, folder_name: f.folder_name || null, significance: f.significance || 'review', active: f.active ?? true };
      return list ? watchApi.update(list.uid, body) : watchApi.create(body);
    },
    onSuccess: (w) => { notify('success', list ? 'Watch list saved' : 'Watch list created', w.name); onSaved(w); onClose(); },
    onError: (e) => notify('alert', 'Could not save', (e as Error).message),
  });
  const inp = (k: keyof WatchList, label: string, ph?: string, type = 'text') => (
    <label className="xa-field"><span className="xa-field__label">{label}</span>
      <input className="xa-input" type={type} value={(f[k] as string) ?? ''} placeholder={ph} onChange={(e) => set({ [k]: e.target.value } as Partial<WatchList>)} /></label>
  );
  return (
    <Dialog open={open} onClose={onClose} size="lg" title={list ? `Edit ${list.name}` : 'New watch list'}
      description="Watch lists are shared by every case on this workstation and matched automatically when a case is processed."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} disabled={!f.name?.trim()} onClick={() => save.mutate()}>{list ? 'Save' : 'Create'}</Button></>}>
      <div className="xa-form in-form">
        {inp('name', 'Name', 'Wanted persons — cyber fraud')}
        <div className="in-form__row">
          <label className="xa-field"><span className="xa-field__label">Category</span>
            <PillSelect label="Category" value={f.category ?? ''} onChange={(v) => set({ category: v })} options={categories.map((c) => ({ value: c, label: c }))} /></label>
          <label className="xa-field"><span className="xa-field__label">Priority</span>
            <PillSelect label="Priority" value={(f.priority ?? 'medium') as string} onChange={(v) => set({ priority: v as Priority })} options={[{ value: 'high', label: 'High' }, { value: 'medium', label: 'Medium' }, { value: 'low', label: 'Low' }]} /></label>
          {inp('expires_at', 'Expires', undefined, 'date')}
        </div>
        <div className="in-form__row">{inp('source', 'Source', 'CID circular / LOC')}{inp('reference', 'Reference', 'No. 17/2024')}</div>
        {inp('description', 'Description')}
        <div className="in-form__sub ui-small ui-muted">When a case matches (optional, via automation — skipped for read-only cases):</div>
        <div className="in-form__row">{inp('tag_name', 'Tag matched items', 'Watch list hit')}{inp('folder_name', 'Add to finding folder', 'Watch list hits')}</div>
      </div>
    </Dialog>
  );
}

function ImportDialog({ open, onClose, list, onDone }: { open: boolean; onClose: () => void; list: WatchList; onDone: () => void }) {
  const notify = useNotify();
  const [text, setText] = useState('');
  const [res, setRes] = useState<ImportResult | null>(null);
  const file = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) { setText(''); setRes(null); } }, [open]);
  const run = useMutation({
    mutationFn: () => watchApi.importCsv(list.uid, text),
    onSuccess: (r) => { setRes(r); onDone(); notify(r.invalid_count ? 'warn' : 'success', `${r.added} entries imported`, `${r.duplicates} duplicates, ${r.invalid_count} invalid`); },
    onError: (e) => notify('alert', 'Import failed', (e as Error).message),
  });
  return (
    <Dialog open={open} onClose={onClose} size="lg" title={`Import into ${list.name}`}
      description="CSV with a header row: kind,value,person,note,priority,expires. Kinds: name, alias, phone, email, upi, wallet, vehicle, imei, iban, card, aadhaar, pan, serial, ip, keyword, regex."
      footer={<><Button variant="ghost" onClick={onClose}>Close</Button><Button variant="primary" loading={run.isPending} disabled={!text.trim()} onClick={() => run.mutate()}>Import</Button></>}>
      <div className="xa-form">
        <div className="in-form__row">
          <Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => file.current?.click()}>Choose CSV file…</Button>
          <input ref={file} type="file" accept=".csv,.txt,text/csv" hidden onChange={async (e) => { const f = e.target.files?.[0]; if (f) setText(await f.text()); }} />
        </div>
        <textarea className="xa-input ui-mono in-textarea" rows={9} value={text} onChange={(e) => setText(e.target.value)} aria-label="CSV text"
          placeholder={'kind,value,person,note,priority,expires\nphone,+91 98765 43210,Ravi Mehta,primary number,high,\nalias,Ravi Bhai,Ravi Mehta,,,\nregex,INV-\\d{4}-\\d{4},,invoice numbers,,2027-12-31'} />
        {res && (
          <div className="in-importres" role="status">
            <b>{res.added}</b> added · {res.duplicates} duplicate(s) · {res.invalid_count} invalid
            {res.invalid.length > 0 && <ul>{res.invalid.slice(0, 8).map((x) => <li key={x.row} className="ui-small">Row {x.row}: {x.error}</li>)}</ul>}
          </div>
        )}
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------------ list detail
function Entries({ list, kinds }: { list: WatchList; kinds: Record<string, string> }) {
  const notify = useNotify();
  const cid = useCaseId();
  const inval = useInvalidate(cid);
  const [q, setQ] = useState('');
  const [kind, setKind] = useState('phone');
  const [value, setValue] = useState('');
  const [person, setPerson] = useState('');
  const [note, setNote] = useState('');
  const e = useQuery({ queryKey: [...LISTS_KEY, list.uid, 'entries', q], queryFn: () => watchApi.entries(list.uid, q || undefined), placeholderData: (p) => p });
  const add = useMutation({
    mutationFn: () => watchApi.addEntry(list.uid, { kind, value, person: person || undefined, note: note || undefined }),
    onSuccess: (r) => { if (r.duplicates) notify('info', 'Already on this list'); else { setValue(''); setNote(''); } inval(); },
    onError: (err) => notify('alert', 'Not added', (err as Error).message),
  });
  const del = useMutation({ mutationFn: (id: number) => watchApi.removeEntry(list.uid, id), onSuccess: inval });
  return (
    <div className="in-entries">
      <form className="in-addrow" onSubmit={(ev) => { ev.preventDefault(); if (value.trim()) add.mutate(); }}>
        <PillSelect label="Kind" size="sm" value={kind} onChange={setKind} options={Object.entries(kinds).map(([k, l]) => ({ value: k, label: l }))} />
        <input className="xa-input in-addrow__value" aria-label="Value" placeholder={PLACEHOLDER[kind] ?? 'Value'} value={value} onChange={(ev) => setValue(ev.target.value)} />
        <input className="xa-input" aria-label="Person" placeholder="Person (optional)" value={person} onChange={(ev) => setPerson(ev.target.value)} />
        <input className="xa-input" aria-label="Note" placeholder="Note" value={note} onChange={(ev) => setNote(ev.target.value)} />
        <Button type="submit" size="sm" variant="primary" leadingIcon={<Plus size={14} />} loading={add.isPending} disabled={!value.trim()}>Add</Button>
      </form>
      <div className="in-entries__bar">
        <SearchField variant="soft" size="sm" label="Filter entries" placeholder="Filter entries…" value={q} onChange={setQ} />
        <span className="ui-small ui-muted ui-tnum">{fmtNum(e.data?.length ?? 0)} entries</span>
      </div>
      {e.isLoading ? <SkeletonGroup label="Loading"><Skeleton lines={4} /></SkeletonGroup> : !e.data?.length ? (
        <EmptyState size="sm" icon={<ShieldCheck />} title="No entries yet" description="Add identifiers, names or patterns above, or import a CSV." />
      ) : (
        <div className="xa-tablewrap">
          <table className="xa-table in-table" data-testid="watch-entries">
            <thead><tr><th>Kind</th><th>Value</th><th>Person</th><th>Note</th><th className="is-num">Cases hit</th><th>Last hit</th><th aria-label="Actions" /></tr></thead>
            <tbody>
              {e.data.map((x) => (
                <tr key={x.id} className={x.expired || !x.active ? 'is-off' : undefined}>
                  <td><Badge tone="lavender" variant="soft" size="sm">{x.kind_label}</Badge></td>
                  <td><span className="ui-mono in-ident__v">{x.value}</span>{x.hashed && <Badge tone="neutral" variant="outline" size="sm"> hashed</Badge>}{x.expired && <Badge tone="neutral" variant="soft" size="sm">expired</Badge>}</td>
                  <td>{x.person ?? <span className="ui-muted">—</span>}</td>
                  <td className="ui-small">{x.note ?? ''}</td>
                  <td className="is-num">{x.cases_hit ? <Badge tone="alert" variant="soft" size="sm">{x.cases_hit}</Badge> : '0'}</td>
                  <td className="ui-small ui-tnum">{x.last_hit ? d(x.last_hit) : '—'}</td>
                  <td className="in-actions"><IconButton size="sm" variant="ghost" label="Remove entry" icon={<Trash2 size={14} />} onClick={() => del.mutate(x.id)} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function ListHits({ list }: { list: WatchList }) {
  const h = useQuery({ queryKey: [...LISTS_KEY, list.uid, 'hits'], queryFn: () => watchApi.hits({ list_uid: list.uid }) });
  if (h.isLoading) return <SkeletonGroup label="Loading"><Skeleton lines={4} /></SkeletonGroup>;
  if (!h.data?.length) return <EmptyState size="sm" icon={<ShieldCheck />} title="No hits yet" description="Hits appear when a case is processed or matched on demand." />;
  return (
    <div className="xa-tablewrap">
      <table className="xa-table in-table">
        <thead><tr><th>Case</th><th>Kind</th><th>Matched</th><th>Person</th><th className="is-num">Items</th><th>First matched</th><th>Last matched</th></tr></thead>
        <tbody>
          {h.data.map((x) => (
            <tr key={x.id}>
              <td><b>{x.case_name}</b></td><td><Badge tone="lavender" variant="soft" size="sm">{x.kind_label}</Badge></td>
              <td className="ui-mono">{x.matched}</td><td>{x.person ?? '—'}</td><td className="is-num">{fmtNum(x.items)}</td>
              <td className="ui-small ui-tnum">{d(x.first_at)}</td><td className="ui-small ui-tnum">{d(x.last_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ListDetail({ list, kinds, onEdit, onDeleted }: { list: WatchList; kinds: Record<string, string>; onEdit: () => void; onDeleted: () => void }) {
  const notify = useNotify();
  const cid = useCaseId();
  const inval = useInvalidate(cid);
  const [tab, setTab] = useState('entries');
  const [imp, setImp] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const del = useMutation({ mutationFn: () => watchApi.remove(list.uid), onSuccess: () => { notify('success', 'Watch list deleted', list.name); setConfirm(false); inval(); onDeleted(); } });
  return (
    <Card padding="none" className="in-card in-detail">
      <div className="in-card__head">
        <div className="in-detail__titles">
          <div className="in-detail__badges">
            <Badge tone={PRIORITY_TONE[list.priority]} variant="soft" size="sm">{list.priority} priority</Badge>
            {list.category && <Badge tone="lavender" variant="soft" size="sm">{list.category}</Badge>}
            {list.expired && <Badge tone="neutral" variant="soft" size="sm">expired</Badge>}
            {!list.active && <Badge tone="neutral" variant="soft" size="sm">inactive</Badge>}
          </div>
          <h2 className="in-detail__title">{list.name}</h2>
          <div className="ui-small ui-muted">
            {[list.source, list.reference].filter(Boolean).join(' · ') || 'No source recorded'}
            {list.expires_at ? ` · expires ${d(list.expires_at)}` : ''}
            {list.tag_name || list.folder_name ? ` · on match: ${[list.tag_name && `tag “${list.tag_name}”`, list.folder_name && `finding folder “${list.folder_name}”`].filter(Boolean).join(', ')}` : ''}
          </div>
        </div>
        <div className="in-toolbar">
          <Button size="sm" variant="secondary" leadingIcon={<FileUp size={14} />} onClick={() => setImp(true)}>Import CSV</Button>
          <Button size="sm" variant="secondary" leadingIcon={<Download size={14} />} onClick={() => saveApiFile(watchApi.exportUrl(list.uid), `${list.name.replace(/[^\w.-]+/g, '_')}.csv`, 'CSV (*.csv)', notify)}>Export CSV</Button>
          <IconButton size="sm" variant="ghost" label="Edit watch list" icon={<Pencil size={14} />} onClick={onEdit} />
          <IconButton size="sm" variant="ghost" label="Delete watch list" icon={<Trash2 size={14} />} onClick={() => setConfirm(true)} />
        </div>
      </div>
      {list.description && <p className="in-pad ui-small in-desc">{list.description}</p>}
      <div className="in-pad">
        <PillTabs aria-label="Watch list views" size="sm" value={tab} onChange={setTab}
          items={[{ id: 'entries', label: 'Entries', count: fmtNum(list.entries) }, { id: 'hits', label: 'Hit history', count: fmtNum(list.hits) }]} />
      </div>
      <div className="in-pad in-pad--bottom">{tab === 'entries' ? <Entries list={list} kinds={kinds} /> : <ListHits list={list} />}</div>
      <ImportDialog open={imp} onClose={() => setImp(false)} list={list} onDone={inval} />
      <Dialog open={confirm} onClose={() => setConfirm(false)} size="sm" title={`Delete ${list.name}?`}
        description="The list and its entries are deleted from this workstation. Hit history and audit records are kept."
        footer={<><Button variant="ghost" onClick={() => setConfirm(false)}>Cancel</Button><Button variant="danger" loading={del.isPending} onClick={() => del.mutate()}>Delete</Button></>} />
    </Card>
  );
}

// ------------------------------------------------------------------------------------------------ page
function CaseHits({ cid }: { cid: string }) {
  const nav = useNavigate();
  const h = useQuery({ queryKey: qk.sub(cid, 'watch', 'hits'), queryFn: () => watchApi.hits({ case: cid }) });
  if (!h.data?.length) return null;
  return (
    <Card padding="none" className="in-card in-alertcard">
      <div className="in-card__head">
        <div><h3 className="ui-title"><ShieldAlert size={16} aria-hidden /> Watch-list hits in this case</h3><div className="ui-small ui-muted">Derived · every match is recorded in the audit log</div></div>
      </div>
      <div className="xa-tablewrap">
        <table className="xa-table in-table" data-testid="watch-case-hits">
          <thead><tr><th>Priority</th><th>Watch list</th><th>Kind</th><th>Matched</th><th>Person</th><th className="is-num">Items</th><th>Last matched</th><th aria-label="Actions" /></tr></thead>
          <tbody>
            {h.data.map((x) => (
              <tr key={x.id}>
                <td><Badge tone={PRIORITY_TONE[x.priority ?? 'medium']} variant="soft" size="sm">{x.priority ?? 'medium'}</Badge></td>
                <td><b>{x.list_name}</b></td>
                <td><Badge tone="lavender" variant="soft" size="sm">{x.kind_label}</Badge></td>
                <td className="ui-mono">{x.matched}</td>
                <td>{x.person ?? '—'}</td>
                <td className="is-num">{fmtNum(x.items)}</td>
                <td className="ui-small ui-tnum">{d(x.last_at)}</td>
                <td className="in-actions">{x.item_ids.length > 0 && <IconButton size="sm" variant="ghost" label="Open first item" glyph="arrow" onClick={() => nav(analyseHref(cid, { item: x.item_ids[0] }))} />}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export function WatchlistsPage() {
  const cid = useCaseId();
  const notify = useNotify();
  const inval = useInvalidate(cid);
  const lists = useQuery({ queryKey: LISTS_KEY, queryFn: watchApi.lists });
  const [sel, setSel] = useState<string | null>(null);
  const [dlg, setDlg] = useState<'new' | 'edit' | null>(null);
  const all = useMemo(() => lists.data?.lists ?? [], [lists.data]);
  const cur = all.find((l) => l.uid === sel) ?? all[0];
  const run = useMutation({
    mutationFn: () => watchApi.match(cid),
    onSuccess: (r) => { inval(); notify(r.hits.length ? 'warn' : 'success', `${r.hits.length} watch-list hit(s) in this case`, `${r.entries} entries checked${r.new_hits ? `, ${r.new_hits} new` : ''}${r.partial ? ' (text scan stopped early)' : ''}. Recorded in the audit log.`); },
    onError: (e) => notify('alert', 'Match failed', (e as Error).message),
  });
  const runAll = useMutation({
    mutationFn: watchApi.matchAll,
    onSuccess: (r) => { inval(); notify('success', `Matched ${r.cases.filter((c) => c.hits !== undefined).length} case(s)`, r.cases.map((c) => `${c.case}: ${c.hits ?? c.skipped ?? c.error}`).join(' · ')); },
    onError: (e) => notify('alert', 'Match failed', (e as Error).message),
  });
  return (
    <div className="xa-page in-page ui-scroll">
      <PageHeader eyebrow="Cross-case intelligence" title="Watch lists"
        subtitle="Persons of interest and identifiers shared by every case on this workstation. Lists are matched automatically when a case is processed, and on demand."
        actions={<>
          <Button variant="secondary" leadingIcon={<PlayCircle size={15} />} loading={runAll.isPending} disabled={!all.length} onClick={() => runAll.mutate()}>Run against all cases</Button>
          <Button variant="secondary" leadingIcon={<Play size={15} />} loading={run.isPending} disabled={!all.length} onClick={() => run.mutate()}>Run against this case</Button>
          <Button variant="primary" leadingIcon={<Plus size={15} />} onClick={() => setDlg('new')}>New watch list</Button>
        </>} />
      <CaseHits cid={cid} />
      {lists.isLoading ? <Card><SkeletonGroup label="Loading"><Skeleton lines={5} /></SkeletonGroup></Card> : !all.length ? (
        <Card><EmptyState icon={<ShieldCheck />} title="No watch lists yet" description="Create a list of wanted persons, phone numbers, wallets, vehicles or patterns. Every case processed on this workstation is checked against it."
          actions={<Button variant="primary" leadingIcon={<Plus size={14} />} onClick={() => setDlg('new')}>New watch list</Button>} /></Card>
      ) : (
        <div className="in-split">
          <Card padding="sm" className="in-lists">
            <RowList aria-label="Watch lists">
              {all.map((l) => (
                <ListRow key={l.uid} dense selected={cur?.uid === l.uid} onClick={() => setSel(l.uid)}
                  leading={<span className={`in-prio in-prio--${l.priority}`} aria-hidden />}
                  title={l.name}
                  badge={<Badge tone={PRIORITY_TONE[l.priority]} variant="soft" size="sm">{l.priority}</Badge>}
                  secondary={`${l.category ?? 'Uncategorised'} · ${fmtNum(l.entries)} entries`}
                  tertiary={l.hits ? <span className="in-hitcount">{fmtNum(l.hits)} hit{l.hits === 1 ? '' : 's'} in {l.cases} case{l.cases === 1 ? '' : 's'}</span> : <span className="ui-muted">No hits</span>}
                  />
              ))}
            </RowList>
          </Card>
          {cur && <ListDetail key={cur.uid} list={cur} kinds={lists.data!.kinds} onEdit={() => setDlg('edit')} onDeleted={() => setSel(null)} />}
        </div>
      )}
      <ListDialog open={dlg !== null} onClose={() => setDlg(null)} list={dlg === 'edit' ? cur : undefined} categories={lists.data?.categories ?? []}
        onSaved={(w) => { inval(); setSel(w.uid); }} />
    </div>
  );
}
