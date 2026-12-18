// Review workflow: coding, batches, review screen, redaction, productions. One route (/cases/:caseId/review);
// state lives in the query string: ?tab=dashboard|batches|productions|setup, ?batch=<id>[&item=<id>] opens the
// review screen, ?item=<id> alone reviews a single document, ?tab=batches&new=1[&q=&f=] opens "New batches"
// pre-filled with a search (same q / f parameters as the Analyse view). ?tab=prioritise[&project=<id>] is the
// prioritised-review dashboard; ?queue=<projectId>[&item=<id>] opens the review screen on the prioritised queue.
import { useState } from 'react';
import type { ReactNode } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ClipboardCheck, Plus } from 'lucide-react';
import { Button, Card, Chip, Dialog, EmptyState, MiniBars, PillSelect, PillTabs, ProgressLine, SegmentedPillBar, Skeleton, StatNumber, Toggle, useToast } from '../../ui';
import { qk, useCaseId } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { pct } from './api';
import { errText, rapi } from './api';
import type { CodingField, FieldKind } from './api';
import { BatchesTab } from './Batches';
import { ReviewScreen } from './ReviewScreen';
import { ProductionsTab } from './Productions';
import { PrioritiseTab } from './Prioritise';
import './review.css';

const TABS = [
  { id: 'dashboard', label: 'Dashboard' },
  { id: 'prioritise', label: 'Prioritised' },
  { id: 'batches', label: 'Batches' },
  { id: 'productions', label: 'Productions' },
  { id: 'setup', label: 'Coding fields' },
];

export function ReviewPage(): ReactNode {
  const cid = useCaseId();
  const [params, setParams] = useSearchParams();
  const batch = Number(params.get('batch')) || null;
  const item = Number(params.get('item')) || null;
  const queue = Number(params.get('queue')) || null;
  const tab = TABS.some((t) => t.id === params.get('tab')) ? (params.get('tab') as string) : 'dashboard';
  const go = (next: Record<string, string | number | null>, replace = false) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) { if (v === null || v === '') p.delete(k); else p.set(k, String(v)); }
    setParams(p, { replace });
  };
  if (batch || item || queue) {
    return <ReviewScreen cid={cid} batchId={batch} itemId={item} queueId={batch ? null : queue} onItem={(id) => go({ item: id }, true)}
      onExit={() => go({ batch: null, item: null, queue: null, tab: queue && !batch ? 'prioritise' : batch ? 'batches' : tab })} />;
  }
  return (
    <div className="rv-page ui-app">
      <header className="rv-head">
        <div>
          <h1 className="rv-title">Review</h1>
          <p className="rv-sub">Code documents in batches or in AI-prioritised order, redact, and produce numbered sets with load files and a privilege log.</p>
        </div>
        <PillTabs aria-label="Review sections" items={TABS} value={tab} onChange={(id) => go({ tab: id, new: null })} />
      </header>
      {tab === 'dashboard' && <DashboardTab cid={cid} onOpen={(t) => go({ tab: t })} />}
      {tab === 'batches' && <BatchesTab cid={cid} openNew={params.get('new') === '1'} presetQ={params.get('q') || ''} presetF={params.get('f') || ''}
        onCloseNew={() => go({ new: null, q: null, f: null }, true)} onReview={(id) => go({ batch: id, item: null })} />}
      {tab === 'prioritise' && <PrioritiseTab cid={cid} projectId={Number(params.get('project')) || null} onProject={(id) => go({ project: id }, true)}
        onQueue={(id) => go({ queue: id, item: null })} onBatch={(id) => go({ batch: id, item: null })} />}
      {tab === 'productions' && <ProductionsTab cid={cid} />}
      {tab === 'setup' && <FieldsTab cid={cid} />}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- dashboard
function DashboardTab({ cid, onOpen }: { cid: string; onOpen: (tab: string) => void }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'dashboard'), queryFn: () => rapi.dashboard(cid), enabled: !!cid });
  if (q.isError) return <EmptyState variant="card" title="Review dashboard unavailable" description={errText(q.error)} actions={<Button onClick={() => q.refetch()}>Retry</Button>} />;
  const d = q.data;
  if (!d) return <div className="rv-grid3"><Skeleton variant="card" height={150} /><Skeleton variant="card" height={150} /><Skeleton variant="card" height={150} /></div>;
  const nb = d.batches.not_started + d.batches.in_progress + d.batches.completed;
  if (!nb && !d.coded) {
    return <EmptyState variant="card" icon={<ClipboardCheck size={22} aria-hidden="true" />} title="No review has started yet"
      description={`${fmtNum(d.documents)} documents can be reviewed. Create batches from a search, a tag or a findings folder and assign them to reviewers.`}
      actions={<Button variant="primary" leadingIcon={<Plus size={15} aria-hidden="true" />} onClick={() => onOpen('batches')}>Create batches</Button>} />;
  }
  return (
    <div className="rv-stack">
      <div className="rv-grid4">
        <Card padding="md"><StatNumber size="l" value={fmtNum(d.batched)} label="documents in batches" labelPosition="below" />
          <ProgressLine value={d.reviewed} max={Math.max(1, d.batched)} valueText={`${pct(d.reviewed, d.batched)}% reviewed`} tone="lime" aria-label="Reviewed" /></Card>
        <Card padding="md"><StatNumber size="l" value={fmtNum(d.coded)} label={`coded of ${fmtNum(d.documents)} documents`} labelPosition="below" />
          <ProgressLine value={d.coded} max={Math.max(1, d.documents)} valueText={`${pct(d.coded, d.documents)}%`} tone="lavender" aria-label="Coded" /></Card>
        <Card padding="md"><StatNumber size="l" value={fmtNum(nb)} label="batches" labelPosition="below" />
          {nb > 0 && <SegmentedPillBar aria-label="Batches by status" height={22} labelStyle="text" segments={[
            { id: 'c', label: 'Completed', value: d.batches.completed, style: 'lime' },
            { id: 'p', label: 'In progress', value: d.batches.in_progress, style: 'lavender' },
            { id: 'n', label: 'Not started', value: d.batches.not_started, style: 'hatch' }].filter((s) => s.value > 0) as never} />}</Card>
        <Card padding="md"><StatNumber size="l" value={fmtNum(d.redacted_documents)} label="documents with redactions" labelPosition="below" />
          <div className="rv-muted rv-small">{fmtNum(d.productions)} production{d.productions === 1 ? '' : 's'}</div></Card>
      </div>
      <div className="rv-grid2">
        <Card title="Coding decisions" padding="md">
          <div className="rv-fieldstats">
            {d.fields.filter((f) => f.kind !== 'text').map((f) => {
              const max = Math.max(1, ...f.counts.map((x) => x.count));
              return (
                <div key={f.key} className="rv-fieldstat">
                  <div className="ui-micro rv-muted">{f.label}</div>
                  {f.counts.length === 0 && <div className="rv-muted rv-small">No decisions yet</div>}
                  {f.counts.map((x) => <ProgressLine key={x.value} label={x.value} value={x.count} max={max} valueText={fmtNum(x.count)} thickness={6} />)}
                </div>
              );
            })}
          </div>
        </Card>
        <Card title="Documents coded per day" subtitle="Direct decisions, last 30 days with activity" padding="md">
          {d.by_day.length ? <MiniBars aria-label="Documents coded per day" height={140} data={d.by_day.map((x) => ({ label: x.day.slice(5), value: x.documents, title: `${x.day}: ${x.documents}` }))} />
            : <div className="rv-muted rv-small">No coding yet.</div>}
        </Card>
      </div>
      <Card title="Reviewers" subtitle="Rate = documents coded directly ÷ active time (sessions end after 30 minutes without a decision)" padding="md">
        <table className="rv-table">
          <thead><tr><th>Reviewer</th><th className="num">Batches</th><th className="num">Assigned</th><th>Progress</th><th className="num">Docs coded</th><th className="num">Active hours</th><th className="num">Docs / hour</th></tr></thead>
          <tbody>
            {d.reviewers.map((r) => (
              <tr key={r.reviewer}>
                <td>{r.reviewer}</td><td className="num">{r.completed}/{r.batches}</td><td className="num">{fmtNum(r.assigned)}</td>
                <td style={{ minWidth: 160 }}>{r.assigned ? <ProgressLine value={r.reviewed} max={r.assigned} valueText={`${pct(r.reviewed, r.assigned)}%`} thickness={6} tone="lime" aria-label={`${r.reviewer} progress`} /> : <span className="rv-muted">—</span>}</td>
                <td className="num">{fmtNum(r.documents)}</td><td className="num">{r.hours ? r.hours.toFixed(2) : '—'}</td><td className="num">{r.docs_per_hour ?? '—'}</td>
              </tr>
            ))}
            {!d.reviewers.length && <tr><td colSpan={7} className="rv-muted">No reviewer activity yet.</td></tr>}
          </tbody>
        </table>
      </Card>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- coding fields
const KIND_LABEL: Record<FieldKind, string> = { single: 'Single choice', multi: 'Multiple choice', flag: 'Flag', text: 'Free text' };

function FieldsTab({ cid }: { cid: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'fields'), queryFn: () => rapi.fields(cid), enabled: !!cid });
  const [adding, setAdding] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'review') });
  const save = async (f: CodingField, patch: Parameters<typeof rapi.updateField>[2]) => {
    try { await rapi.updateField(cid, f.id, patch); refresh(); } catch (e) { toast.show({ title: 'Could not update the field', description: errText(e), tone: 'alert' }); }
  };
  return (
    <div className="rv-stack">
      <div className="rv-row">
        <p className="rv-muted rv-small" style={{ flex: 1, margin: 0 }}>Fields and choices apply to this case. Changes are recorded in the audit log; retiring a field keeps its decisions and history.</p>
        <Button variant="primary" size="sm" leadingIcon={<Plus size={14} aria-hidden="true" />} onClick={() => setAdding(true)}>Add field</Button>
      </div>
      <div className="rv-grid2">
        {(q.data || []).map((f) => <FieldCard key={f.id} field={f} onSave={(p) => save(f, p)} />)}
      </div>
      {adding && <AddFieldDialog cid={cid} onClose={() => setAdding(false)} onDone={() => { setAdding(false); refresh(); }} />}
    </div>
  );
}

function FieldCard({ field, onSave }: { field: CodingField; onSave: (p: { choices?: string[]; active?: boolean }) => void }) {
  const [draft, setDraft] = useState('');
  const add = () => { const v = draft.trim(); if (v && !field.choices.includes(v)) onSave({ choices: [...field.choices, v] }); setDraft(''); };
  return (
    <Card padding="md" title={field.label} subtitle={`${KIND_LABEL[field.kind]} · key “${field.key}”`}
      action={<Toggle size="sm" checked={field.active} onChange={(v) => onSave({ active: v })} label={field.active ? 'Active' : 'Retired'} />}>
      {(field.kind === 'single' || field.kind === 'multi') ? (
        <>
          <div className="rv-chips">
            {field.choices.map((ch) => <Chip key={ch} tone="neutral" size="sm" removeLabel={`Remove ${ch}`}
              onRemove={field.choices.length > 1 || field.kind === 'multi' ? () => onSave({ choices: field.choices.filter((x) => x !== ch) }) : undefined}>{ch}</Chip>)}
          </div>
          <form className="rv-row" onSubmit={(e) => { e.preventDefault(); add(); }}>
            <input className="rv-input" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Add a choice…" aria-label={`New choice for ${field.label}`} />
            <Button size="sm" type="submit" disabled={!draft.trim()}>Add</Button>
          </form>
        </>
      ) : <div className="rv-muted rv-small">{field.kind === 'flag' ? 'On / off marker.' : 'Free text; never propagated to family or duplicates, never included in productions.'}</div>}
    </Card>
  );
}

function AddFieldDialog({ cid, onClose, onDone }: { cid: string; onClose: () => void; onDone: () => void }) {
  const toast = useToast();
  const [label, setLabel] = useState('');
  const [kind, setKind] = useState<FieldKind>('single');
  const [choices, setChoices] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      await rapi.createField(cid, { label, kind, choices: choices.split('\n').map((s) => s.trim()).filter(Boolean) });
      onDone();
    } catch (e) { toast.show({ title: 'Could not add the field', description: errText(e), tone: 'alert' }); } finally { setBusy(false); }
  };
  const needs = kind === 'single' || kind === 'multi';
  return (
    <Dialog open onClose={onClose} title="Add coding field" size="sm"
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!label.trim() || (kind === 'single' && !choices.trim())} onClick={submit}>Add field</Button></>}>
      <div className="rv-form">
        <label className="rv-label">Label<input className="rv-input" value={label} onChange={(e) => setLabel(e.target.value)} autoFocus /></label>
        <div className="rv-label">Type<PillSelect label="Field type" value={kind} onChange={setKind} options={(Object.keys(KIND_LABEL) as FieldKind[]).map((k) => ({ value: k, label: KIND_LABEL[k] }))} /></div>
        {needs && <label className="rv-label">Choices (one per line)<textarea className="rv-input" rows={5} value={choices} onChange={(e) => setChoices(e.target.value)} /></label>}
      </div>
    </Dialog>
  );
}

