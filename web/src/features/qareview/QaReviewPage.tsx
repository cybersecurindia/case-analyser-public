// Route /cases/:caseId/qa — peer review / quality assurance by a second examiner: checklist, per-finding
// verify / dispute / query with comments (append-only, history kept), sign-off by the reviewer with an optional DSC
// signature. A signed-off review is frozen; its statement hash appears in the report's peer-review annex.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ClipboardCheck, FileSignature, MessageSquareReply, Plus, ShieldCheck, TriangleAlert } from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, PillTabs, Skeleton } from '../../ui';
import { toast } from '../../components/ui';
import { getExaminer } from '../../api/client';
import { useCaseId } from '../../lib/hooks';
import { Field, Page, PageHead, TextArea, TextInput } from '../../pages/screenKit';
import { SignerPicker, emptyChoice, type SignerChoice } from '../signing/SignerPicker';
import { VerifyView } from '../signing/SigningPage';
import { qaApi, type Answer, type Conclusion, type QaFinding, type QaReview, type QaVerdict } from './api';
import '../signing/signing.css';

export const VERDICT_UI: Record<QaVerdict | 'none', { label: string; tone: 'success' | 'alert' | 'warn' | 'neutral' | 'info' }> = {
  verified: { label: 'Verified', tone: 'success' }, disputed: { label: 'Disputed', tone: 'alert' }, query: { label: 'Query raised', tone: 'warn' },
  response: { label: 'Examiner response', tone: 'info' }, none: { label: 'Not reviewed', tone: 'neutral' },
};
const ANS: { id: Answer; label: string }[] = [{ id: 'yes', label: 'Yes' }, { id: 'no', label: 'No' }, { id: 'na', label: 'N/A' }];
const CONC: { id: Conclusion; label: string }[] = [{ id: 'approved', label: 'Approved' }, { id: 'approved_with_comments', label: 'Approved with comments' }, { id: 'not_approved', label: 'Not approved' }];

function OpenDialog({ cid, onClose, onOpened }: { cid: string; onClose: () => void; onOpened: (id: number) => void }) {
  const reports = useQuery({ queryKey: ['case', cid, 'reports-list'], queryFn: () => qaApi.reports(cid) });
  const [title, setTitle] = useState('Peer review');
  const [designation, setDesignation] = useState('');
  const [report, setReport] = useState<number | null>(null);
  const go = useMutation({
    mutationFn: () => qaApi.open(cid, { title, designation: designation || undefined, report_id: report, reviewer: getExaminer() || undefined }),
    onSuccess: (r) => { onOpened(r.id); onClose(); }, onError: (e) => toast('error', 'Could not open the review', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} title="Open a peer review" description="Every current finding is in scope. The checklist is copied from the template; your answers and verdicts are kept with their history and audited."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={go.isPending} onClick={() => go.mutate()}>Open review</Button></>}>
      <div className="sg-form">
        <Field label="Title"><TextInput value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
        <Field label="Reviewer" hint="The examiner name set in Options"><TextInput value={getExaminer() || ''} disabled /></Field>
        <Field label="Designation"><TextInput value={designation} onChange={(e) => setDesignation(e.target.value)} placeholder="e.g. Inspector, Cyber Forensic Lab" /></Field>
        <Field label="Report under review (optional)">
          <select value={report ?? ''} onChange={(e) => setReport(e.target.value ? Number(e.target.value) : null)} aria-label="Report">
            <option value="">— none —</option>
            {(reports.data?.items ?? []).map((r) => <option key={r.id} value={r.id}>{`Report ${r.id}: ${r.title}`}</option>)}
          </select>
        </Field>
      </div>
    </Dialog>
  );
}

function FindingRow({ cid, rv, f }: { cid: string; rv: QaReview; f: QaFinding }) {
  const qc = useQueryClient();
  const nav = useNavigate();
  const [comment, setComment] = useState('');
  const open = rv.status === 'open';
  const set = useMutation({
    mutationFn: (v: QaVerdict) => qaApi.verdict(cid, rv.id, f.id, { verdict: v, comment: comment || undefined }),
    onSuccess: (r) => { setComment(''); qc.setQueryData(['case', cid, 'qa', rv.id], r); qc.invalidateQueries({ queryKey: ['case', cid, 'qa', 'list'] }); qc.invalidateQueries({ queryKey: ['case', cid, 'qa-status'] }); },
    onError: (e) => toast('error', 'Not recorded', (e as Error).message),
  });
  const v = VERDICT_UI[f.verdict ?? 'none'];
  return (
    <div className="qa-finding">
      <div className="sg-row">
        <Badge size="sm" tone={v.tone} variant="soft" dot>{v.label}</Badge>
        {f.changed_since_review && <Badge size="sm" tone="warn" variant="soft" icon={<TriangleAlert size={11} />}>Changed since review</Badge>}
        <button type="button" className="sg-link" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/findings?finding=${f.id}`)}><b>F{f.id}</b> {f.title ?? '(removed)'}</button>
        <span className="sg-faint">by {f.created_by ?? '—'}</span>
      </div>
      {f.vpath && <span className="ui-mono sg-faint sg-break">{f.vpath} · SHA-256 {f.sha256?.slice(0, 16)}…</span>}
      {!!f.history.length && <ul className="qa-hist">{f.history.map((h) => <li key={h.id}><b>{VERDICT_UI[h.verdict ?? 'none'].label}</b> · {h.by ?? '—'} · {h.at}{h.comment ? ` — ${h.comment}` : ''}</li>)}</ul>}
      {open && (
        <div className="sg-row">
          <TextInput value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Comment (required to dispute, query or respond)" aria-label={`Comment on finding ${f.id}`} style={{ flex: 1, minWidth: 220 }} />
          <Button size="sm" variant="secondary" onClick={() => set.mutate('verified')} loading={set.isPending}>Verify</Button>
          <Button size="sm" variant="ghost" disabled={!comment} onClick={() => set.mutate('disputed')}>Dispute</Button>
          <Button size="sm" variant="ghost" disabled={!comment} onClick={() => set.mutate('query')}>Query</Button>
          <Button size="sm" variant="ghost" disabled={!comment} leadingIcon={<MessageSquareReply size={13} />} onClick={() => set.mutate('response')}>Respond</Button>
        </div>
      )}
    </div>
  );
}

function SignoffDialog({ cid, rv, onClose }: { cid: string; rv: QaReview; onClose: () => void }) {
  const qc = useQueryClient();
  const [reviewer, setReviewer] = useState(rv.reviewer ?? getExaminer() ?? '');
  const [designation, setDesignation] = useState(rv.designation ?? '');
  const [conclusion, setConclusion] = useState<Conclusion>(rv.counts.disputed || rv.counts.query ? 'approved_with_comments' : 'approved');
  const [comment, setComment] = useState('');
  const [dsc, setDsc] = useState(false);
  const [choice, setChoice] = useState<SignerChoice>(emptyChoice());
  const go = useMutation({
    mutationFn: () => qaApi.signoff(cid, rv.id, { reviewer, designation, conclusion, comment: comment || undefined, sign: dsc ? { signer: choice.signer, pin: choice.pin, timestamp: choice.timestamp } : undefined }),
    onSuccess: (r) => { qc.setQueryData(['case', cid, 'qa', rv.id], r.review); qc.invalidateQueries({ queryKey: ['case', cid, 'qa'] }); toast('success', 'Review signed off', `Statement SHA-256 ${r.statement_sha256.slice(0, 16)}…${r.dsc_signed ? ' · DSC signed' : ''}`); onClose(); },
    onError: (e) => { setChoice((c) => ({ ...c, pin: '', ready: false })); toast('error', 'Not signed off', (e as Error).message); },
  });
  return (
    <Dialog open onClose={onClose} size="lg" title="Sign off this review" description="Sign-off freezes the review. The statement (checklist, verdicts with finding hashes, conclusion, declaration) is hashed and recorded in the audit log."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" leadingIcon={<FileSignature size={15} />} loading={go.isPending} disabled={!reviewer || !designation || (dsc && !choice.ready)} onClick={() => go.mutate()}>Sign off</Button></>}>
      <div className="sg-form">
        <div className="sg-grid">
          <Field label="Reviewer name"><TextInput value={reviewer} onChange={(e) => setReviewer(e.target.value)} /></Field>
          <Field label="Designation"><TextInput value={designation} onChange={(e) => setDesignation(e.target.value)} /></Field>
        </div>
        <Field label="Conclusion"><PillTabs aria-label="Conclusion" size="sm" value={conclusion} onChange={(v) => setConclusion(v as Conclusion)} items={CONC} /></Field>
        <Field label="Comment" hint={conclusion !== 'approved' ? 'Required for this conclusion' : undefined}><TextArea rows={3} value={comment} onChange={(e) => setComment(e.target.value)} /></Field>
        <Checkbox checked={dsc} onChange={setDsc} label="Also sign the statement with my DSC (detached signature, copy in exports/)" />
        {dsc && <SignerPicker value={choice} onChange={setChoice} />}
      </div>
    </Dialog>
  );
}

function ReviewView({ cid, id }: { cid: string; id: number }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ['case', cid, 'qa', id], queryFn: () => qaApi.get(cid, id) });
  const [tab, setTab] = useState('checklist');
  const [noComment, setNoComment] = useState<Record<string, string>>({});
  const [signoff, setSignoff] = useState(false);
  const ver = useMutation({ mutationFn: () => qaApi.verify(cid, id) });
  const ans = useMutation({
    mutationFn: (b: { key: string; answer: Answer; comment?: string }) => qaApi.answer(cid, id, b),
    onSuccess: (r) => { qc.setQueryData(['case', cid, 'qa', id], r); qc.invalidateQueries({ queryKey: ['case', cid, 'qa', 'list'] }); },
    onError: (e) => toast('error', 'Not recorded', (e as Error).message),
  });
  if (q.isLoading) return <Skeleton variant="rect" height={240} />;
  if (q.error || !q.data) return <EmptyState title="Could not load the review" description={(q.error as Error)?.message} />;
  const rv = q.data;
  const open = rv.status === 'open';
  return (
    <Card padding="md" title={rv.title} subtitle={`Opened ${rv.opened_at} by ${rv.opened_by ?? '—'} · reviewer ${rv.reviewer ?? '—'}${rv.designation ? `, ${rv.designation}` : ''}`}
      action={open ? <Button variant="primary" leadingIcon={<FileSignature size={15} />} disabled={rv.checklist_answered < rv.checklist_total} onClick={() => setSignoff(true)}>Sign off…</Button>
        : <Button variant="secondary" leadingIcon={<ShieldCheck size={15} />} loading={ver.isPending} onClick={() => ver.mutate()}>Verify sign-off</Button>}>
      <div className="sg-row">
        <Badge tone={open ? 'warn' : 'success'} variant="soft">{open ? 'Open' : `Signed off ${rv.signed_off_at}`}</Badge>
        {rv.conclusion_label && <Badge tone={rv.conclusion === 'not_approved' ? 'alert' : 'neutral'} variant="outline" caps={false}>{rv.conclusion_label}</Badge>}
        {rv.has_signature && <Badge tone="success" variant="soft" caps={false}>DSC signed by {rv.signer?.subject_cn ?? rv.signer?.subject}</Badge>}
        {rv.self_review && <Badge tone="warn" variant="soft" caps={false}>Reviewer also authored findings in scope</Badge>}
        <span className="sg-faint ui-tnum">{rv.counts.verified} verified · {rv.counts.disputed} disputed · {rv.counts.query} queries · {rv.counts.not_reviewed} not reviewed</span>
      </div>
      {rv.statement_sha256 && <p className="ui-mono sg-faint sg-break">Statement SHA-256 {rv.statement_sha256}</p>}
      {rv.signoff_comment && <p>{rv.signoff_comment}</p>}
      {ver.data && <div className="sg-verify"><Badge tone={ver.data.overall === 'valid' || ver.data.overall === 'hash_only' ? 'success' : 'warn'} variant="soft">{ver.data.overall === 'hash_only' ? 'Statement hash OK (not DSC signed)' : `Statement hash ${ver.data.hash_ok ? 'OK' : 'MISMATCH'} · signature ${ver.data.overall}`}</Badge>{ver.data.signature && <VerifyView r={ver.data.signature} />}</div>}
      <PillTabs aria-label="Review parts" size="sm" value={tab} onChange={setTab} items={[{ id: 'checklist', label: 'Checklist', count: `${rv.checklist_answered}/${rv.checklist_total}` }, { id: 'findings', label: 'Findings', count: rv.findings.length }]} />
      {tab === 'checklist' ? rv.checklist.map((c) => (
        <div key={c.key} className="qa-check">
          <div>
            <p>{c.text}</p>
            {c.comment && <p className="sg-faint">{c.comment}</p>}
            {c.history.length > 1 && <p className="sg-faint ui-small">{c.history.length} answers recorded; latest by {c.history[c.history.length - 1].by ?? '—'}</p>}
            {open && <TextInput value={noComment[c.key] ?? ''} onChange={(e) => setNoComment({ ...noComment, [c.key]: e.target.value })} placeholder="Comment (required for No)" aria-label={`Comment for ${c.key}`} />}
          </div>
          <PillTabs aria-label={`Answer for ${c.key}`} size="sm" value={c.answer ?? ''} onChange={(a) => open && ans.mutate({ key: c.key, answer: a as Answer, comment: noComment[c.key] || undefined })}
            items={ANS.map((a) => ({ ...a, disabled: !open }))} />
        </div>
      )) : rv.findings.length ? rv.findings.map((f) => <FindingRow key={f.id} cid={cid} rv={rv} f={f} />) : <EmptyState title="No findings in scope" />}
      {signoff && <SignoffDialog cid={cid} rv={rv} onClose={() => setSignoff(false)} />}
    </Card>
  );
}

function ChecklistTemplate({ onClose }: { onClose: () => void }) {
  const q = useQuery({ queryKey: ['qa', 'checklist'], queryFn: qaApi.checklist });
  const [text, setText] = useState<string | null>(null);
  const val = text ?? (q.data?.items.map((i) => i.text).join('\n') ?? '');
  const save = useMutation({
    mutationFn: (reset?: boolean) => qaApi.saveChecklist(reset ? { reset: true } : { items: val.split('\n').map((t) => ({ text: t.trim() })).filter((x) => x.text) }),
    onSuccess: () => { toast('success', 'Checklist template saved', 'Used for reviews opened from now on.'); onClose(); }, onError: (e) => toast('error', 'Not saved', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} size="lg" title="QA checklist template" description="One item per line. Applies to reviews opened later; open reviews keep their copy."
      footer={<><Button variant="ghost" onClick={() => save.mutate(true)}>Reset to default</Button><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={save.isPending} onClick={() => save.mutate(false)}>Save</Button></>}>
      <TextArea rows={14} value={val} onChange={(e) => setText(e.target.value)} aria-label="Checklist items" />
    </Dialog>
  );
}

export function QaReviewPage() {
  const cid = useCaseId();
  const q = useQuery({ queryKey: ['case', cid, 'qa', 'list'], queryFn: () => qaApi.list(cid) });
  const [sel, setSel] = useState<number | null>(null);
  const [openDlg, setOpenDlg] = useState(false);
  const [tpl, setTpl] = useState(false);
  const id = sel ?? q.data?.reviews[0]?.id ?? null;
  return (
    <Page className="qa-page">
      <PageHead title="Peer review (QA)" subtitle="A second examiner checks the findings and the report. Answers and verdicts are append-only with history; sign-off freezes the review and goes into the report."
        actions={<><Button variant="ghost" onClick={() => setTpl(true)}>Checklist template…</Button><Button variant="primary" leadingIcon={<Plus size={15} />} onClick={() => setOpenDlg(true)}>Open review</Button></>} />
      {q.isLoading ? <Skeleton variant="rect" height={200} /> : !q.data?.reviews.length ? (
        <Card padding="lg"><EmptyState icon={<ClipboardCheck />} title="No peer review yet" description="Open a review to work through the checklist and verify or dispute each finding." actions={<Button variant="primary" onClick={() => setOpenDlg(true)}>Open review</Button>} /></Card>
      ) : (
        <div className="qa-layout">
          <div className="qa-list" aria-label="Reviews">
            {q.data.reviews.map((r) => (
              <button key={r.id} type="button" className={`qa-rv${r.id === id ? ' is-on' : ''}`} onClick={() => setSel(r.id)}>
                <span className="sg-row"><b>#{r.id} {r.title}</b><Badge size="sm" tone={r.status === 'open' ? 'warn' : 'success'} variant="soft">{r.status === 'open' ? 'Open' : 'Signed off'}</Badge></span>
                <span className="sg-faint ui-small">{r.reviewer ?? '—'} · {r.opened_at.slice(0, 10)} · {r.counts.verified}/{r.findings} verified{r.counts.disputed ? ` · ${r.counts.disputed} disputed` : ''}</span>
              </button>
            ))}
          </div>
          {id != null && <ReviewView key={id} cid={cid} id={id} />}
        </div>
      )}
      {openDlg && <OpenDialog cid={cid} onClose={() => setOpenDlg(false)} onOpened={(n) => { setSel(n); q.refetch(); }} />}
      {tpl && <ChecklistTemplate onClose={() => setTpl(false)} />}
    </Page>
  );
}

/** Small QA status badge for a finding (used by the Findings page). */
export function QaBadge({ cid: cidProp, findingId }: { cid?: string; findingId: number }) {
  const routeCid = useCaseId();
  const cid = cidProp ?? routeCid;
  const q = useQuery({ queryKey: ['case', cid, 'qa-status'], queryFn: () => qaApi.findingStatus(cid), staleTime: 15_000, meta: { silent: true } });
  const s = q.data?.items[String(findingId)];
  if (!s) return null;
  const v = VERDICT_UI[s.verdict];
  return <Badge size="sm" tone={s.changed_since_review ? 'warn' : v.tone} variant="soft" caps={false} title={`QA review ${s.review_id}: ${v.label} by ${s.by ?? '—'} ${s.at}${s.comment ? ` — ${s.comment}` : ''}${s.changed_since_review ? ' (finding changed since)' : ''}`}>QA: {v.label}{s.changed_since_review ? ' · changed' : ''}</Badge>;
}
