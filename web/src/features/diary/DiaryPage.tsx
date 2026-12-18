// Route /cases/:caseId/diary — case diary: time-stamped, append-only examination notes (the contemporaneous
// examination record). Entries cannot be edited or deleted; a correction is a new entry that points to the
// original. Hash-chained and audited; Word / PDF export.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { BookText, FileDown, ShieldCheck, Undo2 } from 'lucide-react';
import { Badge, Button, Card, Chip, EmptyState, Menu, Skeleton } from '../../ui';
import { toast } from '../../components/ui';
import { useCaseDetail, useCaseId } from '../../lib/hooks';
import { useCaseTz } from '../../lib/format';
import { analyseHref } from '../../lib/searchState';
import { Field, Page, PageHead, TextArea, TextInput } from '../../pages/screenKit';
import { saveCaseExport } from '../exports/save';
import { diaryApi, type DiaryEntry, type DiaryKind } from './api';
import '../signing/signing.css';

const KINDS: { value: DiaryKind; label: string }[] = [
  { value: 'note', label: 'Note' }, { value: 'step', label: 'Examination step' }, { value: 'observation', label: 'Observation' },
  { value: 'decision', label: 'Decision' }, { value: 'communication', label: 'Communication' }, { value: 'handling', label: 'Evidence handling' },
];
const ids = (s: string) => s.split(/[,;\s]+/).map(Number).filter((n) => Number.isInteger(n) && n > 0);
const fmt = (iso: string) => iso.replace('T', ' ').replace('Z', ' UTC');

function Composer({ cid, corrects, onDone }: { cid: string; corrects: DiaryEntry | null; onDone: () => void }) {
  const qc = useQueryClient();
  const [kind, setKind] = useState<DiaryKind>('note');
  const [text, setText] = useState('');
  const [items, setItems] = useState('');
  const [findings, setFindings] = useState('');
  const [evidence, setEvidence] = useState('');
  const [when, setWhen] = useState('');
  const add = useMutation({
    mutationFn: () => {
      let activity: string | undefined;
      if (when) { const d = new Date(when); activity = Number.isNaN(d.getTime()) ? undefined : d.toISOString(); }
      return diaryApi.add(cid, { kind: corrects ? 'correction' : kind, text, corrects: corrects?.id, activity_at: activity, item_ids: ids(items), finding_ids: ids(findings), evidence_ids: ids(evidence) });
    },
    onSuccess: (e) => { setText(''); setItems(''); setFindings(''); setEvidence(''); setWhen(''); qc.invalidateQueries({ queryKey: ['case', cid, 'diary'] }); toast('success', `Entry ${e.id} recorded`, `${fmt(e.recorded_at)} · hash ${e.entry_hash.slice(0, 12)}…`); onDone(); },
    onError: (e) => toast('error', 'Not recorded', (e as Error).message),
  });
  return (
    <Card padding="md" title={corrects ? `Correct entry ${corrects.id}` : 'New entry'} subtitle={corrects ? 'The original entry stays unchanged; this correction is added after it and linked to it.' : 'Recorded with the system time when you press Record. Entries cannot be edited or deleted.'}>
      <div className="sg-form">
        {!corrects && <div className="sg-row">{KINDS.map((k) => <Chip key={k.value} size="sm" tone="outline" selected={kind === k.value} onClick={() => setKind(k.value)}>{k.label}</Chip>)}</div>}
        <TextArea rows={6} value={text} onChange={(e) => setText(e.target.value)} aria-label="Entry text" placeholder={corrects ? 'What is corrected, and why' : 'What was done, seen or decided'} />
        <Field label="When it happened (only if not now)" hint="Your computer's local time; the entry is marked as a late entry"><TextInput type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} /></Field>
        <div className="sg-grid">
          <Field label="Item IDs"><TextInput className="ui-mono" value={items} onChange={(e) => setItems(e.target.value)} placeholder="e.g. 12, 40" /></Field>
          <Field label="Finding IDs"><TextInput className="ui-mono" value={findings} onChange={(e) => setFindings(e.target.value)} /></Field>
          <Field label="Evidence IDs"><TextInput className="ui-mono" value={evidence} onChange={(e) => setEvidence(e.target.value)} /></Field>
        </div>
        <div className="sg-row">
          <Button variant="primary" disabled={!text.trim()} loading={add.isPending} onClick={() => add.mutate()}>Record entry</Button>
          {corrects && <Button variant="ghost" onClick={onDone}>Cancel correction</Button>}
        </div>
      </div>
    </Card>
  );
}

function EntryCard({ cid, e, onCorrect }: { cid: string; e: DiaryEntry; onCorrect: (e: DiaryEntry) => void }) {
  const nav = useNavigate();
  return (
    <li>
      <Card padding="sm" className={`dy-entry dy-entry--${e.kind}${e.corrected_by.length ? ' dy-entry--corrected' : ''}`}>
        <div className="sg-row">
          <b className="ui-tnum">#{e.id}</b>
          <Badge size="sm" tone={e.kind === 'correction' ? 'warn' : 'neutral'} variant="soft" caps={false}>{e.kind_label}</Badge>
          <span className="ui-tnum sg-faint">{fmt(e.recorded_at)} · {e.author ?? '—'}</span>
          {e.activity_at && <Badge size="sm" tone={e.late_entry ? 'warn' : 'neutral'} variant="outline" caps={false}>{e.late_entry ? 'Late entry · ' : ''}activity {fmt(e.activity_at)}</Badge>}
          {e.corrects && <Badge size="sm" tone="warn" variant="outline" caps={false}>corrects #{e.corrects}</Badge>}
          {!!e.corrected_by.length && <Badge size="sm" tone="alert" variant="soft" caps={false}>corrected by #{e.corrected_by.join(', #')}</Badge>}
          <span style={{ marginLeft: 'auto' }}><Button size="sm" variant="ghost" leadingIcon={<Undo2 size={13} />} onClick={() => onCorrect(e)}>Correct…</Button></span>
        </div>
        <p className="dy-text">{e.text}</p>
        {(e.refs.items?.length || e.refs.findings?.length || e.refs.evidence?.length) ? (
          <ul className="dy-refs">
            {e.refs.items?.map((i) => <li key={`i${i.id}`}><button type="button" className="sg-link" onClick={() => nav(analyseHref(cid, { filters: { ids: [i.id] }, item: i.id }))}>Item {i.id}: <span className="ui-mono">{i.vpath}</span></button> {i.sha256 && <span className="ui-mono">SHA-256 {i.sha256.slice(0, 12)}…</span>}</li>)}
            {e.refs.findings?.map((f) => <li key={`f${f.id}`}><button type="button" className="sg-link" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/findings?finding=${f.id}`)}>Finding F{f.id}: {f.title}</button></li>)}
            {e.refs.evidence?.map((v) => <li key={`e${v.id}`}>Evidence {v.id}: {v.label}</li>)}
          </ul>
        ) : null}
        <span className="ui-mono dy-hash" title={`prev ${e.prev_hash}`}>hash {e.entry_hash}</span>
      </Card>
    </li>
  );
}

export function DiaryPage() {
  const cid = useCaseId();
  const caseTz = useCaseTz();
  const detail = useCaseDetail(cid);
  const [kind, setKind] = useState<string | undefined>();
  const [q, setQ] = useState('');
  const [corr, setCorr] = useState<DiaryEntry | null>(null);
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [menu, setMenu] = useState(false);
  const list = useQuery({ queryKey: ['case', cid, 'diary', kind, q], queryFn: () => diaryApi.list(cid, { kind, q: q || undefined }) });
  const ver = useMutation({ mutationFn: () => diaryApi.verify(cid) });
  const exp = useMutation({
    mutationFn: (format: 'docx' | 'pdf') => diaryApi.export(cid, { format, timezone: caseTz }),
    onSuccess: (r) => { toast(r.declaration_is_placeholder ? 'info' : 'success', `Examination record exported (${r.entries} entries)`, r.declaration_is_placeholder ? 'The declaration is a placeholder — enter your wording under Digital signatures › Settings › Legal wording.' : `SHA-256 ${r.sha256.slice(0, 16)}…`); saveCaseExport(cid, detail.data?.path, r.file, r.sha256, r.bytes); },
    onError: (e) => toast('error', 'Export failed', (e as Error).message),
  });
  return (
    <Page className="dy-page">
      <PageHead title="Case diary" subtitle="Your contemporaneous examination record: time-stamped by the system, append-only, hash-chained and in the audit log."
        badge={list.data ? <Badge size="sm" tone="neutral" variant="soft">{list.data.total} entries</Badge> : undefined}
        actions={<>
          <Button variant="ghost" leadingIcon={<ShieldCheck size={15} />} loading={ver.isPending} onClick={() => ver.mutate()}>Verify chain</Button>
          <Button ref={setAnchor} variant="secondary" leadingIcon={<FileDown size={15} />} loading={exp.isPending} onClick={() => setMenu((o) => !o)} aria-haspopup="menu" aria-expanded={menu}>Export</Button>
          <Menu open={menu} onClose={() => setMenu(false)} anchor={anchor} placement="bottom-end" aria-label="Export examination record" items={[
            { id: 'docx', label: 'Word (.docx)', description: 'Examination record with declaration and chain head', onSelect: () => exp.mutate('docx') },
            { id: 'pdf', label: 'PDF', onSelect: () => exp.mutate('pdf') }]} />
        </>} />
      {ver.data && (
        <Card padding="sm"><div className="sg-row"><Badge tone={ver.data.status === 'ok' ? 'success' : 'alert'} variant="soft">{ver.data.status === 'ok' ? 'Chain intact' : 'CHAIN BROKEN'}</Badge>
          <span className="ui-mono sg-faint sg-break">{ver.data.entries} entries · head {ver.data.head_hash ?? '—'}</span></div>
          {ver.data.breaks.map((b, i) => <p key={i} className="sg-warn">Entry {b.entry_id}: {b.reason}</p>)}</Card>
      )}
      <div className="dy-layout">
        <section aria-label="Entries">
          <div className="sg-row" style={{ marginBottom: 8 }}>
            <TextInput value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter text or examiner" aria-label="Filter entries" style={{ maxWidth: 260 }} />
            <Chip size="sm" tone="outline" selected={!kind} onClick={() => setKind(undefined)}>All</Chip>
            {[...KINDS, { value: 'correction' as DiaryKind, label: 'Correction' }].map((k) => <Chip key={k.value} size="sm" tone="outline" selected={kind === k.value} onClick={() => setKind(kind === k.value ? undefined : k.value)}>{k.label}</Chip>)}
          </div>
          {list.isLoading ? <Skeleton variant="rect" height={160} /> : !list.data?.items.length ? (
            <Card padding="lg"><EmptyState icon={<BookText />} title={list.data?.total ? 'No entries match' : 'No entries yet'} description="Record what you do as you do it: receipt and seals, imaging and hashes, examination steps, decisions." /></Card>
          ) : (
            <ol className="dy-entries">{list.data.items.map((e) => <EntryCard key={e.id} cid={cid} e={e} onCorrect={setCorr} />)}</ol>
          )}
        </section>
        <aside className="dy-side"><Composer key={corr?.id ?? 'new'} cid={cid} corrects={corr} onDone={() => setCorr(null)} /></aside>
      </div>
    </Page>
  );
}
