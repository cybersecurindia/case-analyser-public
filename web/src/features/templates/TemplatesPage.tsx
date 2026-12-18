// Route /cases/:caseId/templates — case templates by crime type: apply a ready-made set-up (keyword packs, patterns,
// priority-review rules, report outline, checklist) to the case, see exactly what it changed, answer the checklist,
// manage the template library (import / copy / edit / export), and test packs for noise on this case.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import {
  BookTemplate, CheckCircle2, ClipboardList, Copy, Download, FileJson, FlaskConical, Pencil, Play, ShieldAlert, Trash2, Undo2, Upload,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, Chip, Dialog, EmptyState, Menu, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { useCaseId } from '../../lib/hooks';
import { fmtNum } from '../../lib/format';
import { analyseHref } from '../../lib/searchState';
import { Page, PageHead, Field, TextInput, TextArea } from '../../pages/screenKit';
import { saveApiFile, useNotify } from '../extra/shared';
import {
  procText, tplApi, type Application, type CheckItem, type CheckStatus, type Include, type Template, type TemplateSummary,
} from './api';
import './templates.css';

const ALL: Include = { keyword_lists: true, rules: true, report_sections: true, checklist: true };
const INCLUDE_LABEL: Record<keyof Include, string> = {
  keyword_lists: 'Keyword lists (all packs and patterns)', rules: 'Priority-review rules (automation)',
  report_sections: 'Report sections (finding folders)', checklist: 'Investigative checklist',
};
const STATUS: Record<CheckStatus, string> = { open: 'Open', answered: 'Answered', not_applicable: 'Not applicable' };
const when = (s: string | null) => (s ? s.replace('T', ' ').slice(0, 16) + ' UTC' : '');
const pct = (r: number) => `${(r * 100).toFixed(r && r < 0.01 ? 2 : 1)}%`;

function useLibrary() {
  return useQuery({ queryKey: ['templates', 'library'], queryFn: tplApi.library, staleTime: 30_000 });
}

// ------------------------------------------------------------------ template detail
function TemplateDetail({ id, onClose, onApply }: { id: string; onClose: () => void; onApply?: () => void }) {
  const { data, isLoading } = useQuery({ queryKey: ['templates', 'one', id], queryFn: () => tplApi.get(id) });
  const [tab, setTab] = useState('packs');
  const t = data?.template;
  return (
    <Dialog open onClose={onClose} size="lg" title={t ? `${t.name} · v${t.version}` : 'Template'}
      description={t?.summary}
      footer={<><Button variant="ghost" onClick={onClose}>Close</Button>{onApply && <Button variant="primary" leadingIcon={<Play size={15} />} onClick={onApply}>Apply to this case…</Button>}</>}>
      {isLoading || !t ? <SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} width="80%" />)}</SkeletonGroup> : (
        <div className="tp-detail">
          <div className="tp-meta">
            <Badge tone="warn" variant="soft" size="sm">{t.status}</Badge>
            <Badge tone="neutral" variant="outline" size="sm">{data!.source === 'user' ? (data!.overrides_bundled ? 'Modified locally' : 'Your library') : 'Bundled'}</Badge>
            {t.sensitive && <Badge tone="alert" variant="soft" size="sm" icon={<ShieldAlert size={12} />}>Sensitive</Badge>}
            <span className="ui-mono tp-faint" title="SHA-256 of the canonical template JSON">sha256 {data!.sha256.slice(0, 16)}…</span>
          </div>
          {t.law.length > 0 && <p className="tp-law">{t.law.join(' · ')}</p>}
          {t.handling_note && <div className="tp-note tp-note--alert">{t.handling_note}</div>}
          {t.review_note && <div className="tp-note">{t.review_note}</div>}
          <PillTabs size="sm" aria-label="Template parts" value={tab} onChange={setTab} items={[
            { id: 'packs', label: 'Keyword packs', count: t.packs.length }, { id: 'patterns', label: 'Patterns', count: t.patterns.length },
            { id: 'rules', label: 'Rules', count: t.rules.length }, { id: 'report', label: 'Report & checklist', count: t.report_sections.length + t.checklist.length },
            { id: 'processing', label: 'Processing & focus' },
          ]} />
          {tab === 'packs' && t.packs.map((p) => (
            <section key={p.id} className="tp-pack">
              <header><b>{p.name}</b> <Badge size="sm" variant="soft" tone={p.strength === 'strong' ? 'lavender' : 'neutral'}>{p.strength}</Badge>
                <span className="tp-faint">{p.languages.join(', ')} · {p.terms.length} terms</span></header>
              {p.note && <p className="tp-faint tp-small">{p.note}</p>}
              <div className="tp-terms">{p.terms.map((x) => <span key={x} className="tp-term" lang={/[\u0900-\u0DFF]/.test(x) ? 'hi' : undefined}>{x}</span>)}</div>
            </section>
          ))}
          {tab === 'patterns' && (t.patterns.length ? t.patterns.map((p) => (
            <section key={p.id} className="tp-pack">
              <header><b>{p.name}</b> <Badge size="sm" variant="soft" tone={p.strength === 'strong' ? 'lavender' : 'neutral'}>{p.strength}</Badge></header>
              <code className="tp-rx">{p.regex}</code>
              <p className="tp-faint tp-small">{p.description}</p>
            </section>
          )) : <p className="tp-faint">No patterns.</p>)}
          {tab === 'rules' && (
            <ul className="tp-list">
              {t.rules.map((r) => (
                <li key={r.name}><b>{r.name}</b>{!r.enabled && <Badge size="sm" variant="outline" tone="neutral">off by default</Badge>}</li>
              ))}
              {t.hash_sets.guidance && <li className="tp-faint">Hash sets: {t.hash_sets.guidance}</li>}
            </ul>
          )}
          {tab === 'report' && (
            <div className="tp-two">
              <div><div className="ui-micro tp-faint">Report sections (finding folders)</div>
                <ol className="tp-list">{t.report_sections.map((s) => <li key={s.name}><b>{s.name}</b>{s.description && <span className="tp-faint"> — {s.description}</span>}</li>)}</ol></div>
              <div><div className="ui-micro tp-faint">Checklist</div>
                <ol className="tp-list">{t.checklist.map((c) => <li key={c.id}>{c.question}{c.hint && <span className="tp-faint"> — {c.hint}</span>}</li>)}</ol></div>
            </div>
          )}
          {tab === 'processing' && (
            <div className="tp-two">
              <div><div className="ui-micro tp-faint">Processing preset (Case Processor, new evidence)</div>
                <ul className="tp-list">{Object.entries(t.processing).map(([k, v]) => <li key={k}>{procText(k, v)}</li>)}</ul>
                <ul className="tp-list tp-faint">{t.processing_notes.map((n) => <li key={n}>{n}</li>)}</ul></div>
              <div><div className="ui-micro tp-faint">Look first at</div>
                <div className="tp-chips">{t.artifact_categories.map((c) => <Chip key={c} size="sm" tone="cyan">{c}</Chip>)}</div>
                <div className="ui-micro tp-faint">Identifiers</div>
                <div className="tp-chips">{t.entity_types.map((c) => <Chip key={c} size="sm" tone="lavender">{c}</Chip>)}</div></div>
            </div>
          )}
        </div>
      )}
    </Dialog>
  );
}

// ------------------------------------------------------------------ apply
function ApplyDialog({ cid, id, onClose, onApplied }: { cid: string; id: string; onClose: () => void; onApplied?: () => void }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const [inc, setInc] = useState<Include>(ALL);
  const plan = useQuery({ queryKey: ['case', cid, 'tpl-plan', id, inc], queryFn: () => tplApi.preview(cid, id, inc) });
  const apply = useMutation({
    mutationFn: () => tplApi.apply(cid, id, inc),
    onSuccess: (a) => {
      qc.invalidateQueries({ queryKey: ['case', cid] });
      const c = a.changes;
      const made = c.keyword_lists.filter((x) => x.created).length + c.rules.filter((x) => x.created).length + c.folders.filter((x) => x.created).length;
      notify('success', `Template “${a.template_name}” applied`, `${made} object(s) created, ${c.checklist.added} checklist question(s).${a.run_started ? ' Keyword lists and rules are running in the background.' : ''} Recorded in the audit log.`);
      (onApplied || onClose)();
    },
    onError: (e) => notify('alert', 'Could not apply the template', (e as Error).message),
  });
  const p = plan.data;
  const count = (xs: { action: string }[] | undefined, a: string) => (xs || []).filter((x) => x.action === a).length;
  return (
    <Dialog open onClose={onClose} size="lg" title={p ? `Apply “${p.template.name}” v${p.template.version}` : 'Apply template'}
      description="Nothing is written until you press Apply. Existing keyword lists, rules and folders with the same names are reused, never changed. Item data is never modified."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={apply.isPending} disabled={!p || !Object.values(inc).some(Boolean)} leadingIcon={<Play size={15} />} onClick={() => apply.mutate()}>Apply</Button></>}>
      <div className="tp-apply">
        <div className="tp-inc">
          {(Object.keys(INCLUDE_LABEL) as (keyof Include)[]).map((k) => (
            <label key={k} className="tp-check"><Checkbox checked={inc[k]} onChange={() => setInc({ ...inc, [k]: !inc[k] })} aria-label={INCLUDE_LABEL[k]} /> {INCLUDE_LABEL[k]}</label>
          ))}
        </div>
        {!p ? <SkeletonGroup>{[1, 2].map((i) => <Skeleton key={i} width="70%" />)}</SkeletonGroup> : (
          <>
            {p.prior_applications.length > 0 && <div className="tp-note">Already applied to this case ({p.prior_applications.map((x) => `v${x.version} on ${when(x.applied_at)}`).join(', ')}). Re-applying reuses what exists and only adds what is missing.</div>}
            <table className="tp-table">
              <thead><tr><th>What</th><th className="ui-tnum">Create</th><th className="ui-tnum">Reuse</th></tr></thead>
              <tbody>
                <tr><td>Keyword lists</td><td className="ui-tnum">{count(p.keyword_lists, 'create')}</td><td className="ui-tnum">{count(p.keyword_lists, 'reuse')}</td></tr>
                <tr><td>Automation rules</td><td className="ui-tnum">{count(p.rules, 'create')}</td><td className="ui-tnum">{count(p.rules, 'reuse')}</td></tr>
                <tr><td>Finding folders (report outline)</td><td className="ui-tnum">{count(p.folders, 'create')}</td><td className="ui-tnum">{count(p.folders, 'reuse')}</td></tr>
                <tr><td>Checklist questions</td><td className="ui-tnum">{p.checklist.add}</td><td className="ui-tnum">{p.checklist.already_present}</td></tr>
              </tbody>
            </table>
            <p className="tp-small">{p.case_items ? `The case has ${fmtNum(p.case_items)} items: new keyword lists are scanned and new rules run right after applying.` : 'The case has no items yet: keyword lists and rules run automatically when processing finishes.'}</p>
            {Object.keys(p.processing).length > 0 && (
              <div className="tp-note"><b>Processing preset</b> — applies to evidence processed from now on (set it in Case Processor’s options); evidence already processed is not changed: {Object.entries(p.processing).map(([k, v]) => procText(k, v)).join('; ')}.</div>
            )}
            {p.hash_sets.required && <div className="tp-note tp-note--alert"><b>Hash sets required.</b> {p.hash_sets.guidance}</div>}
            <p className="tp-faint tp-small">{p.disclaimer}</p>
          </>
        )}
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------ test on case
function TestDialog({ cid, id, name, onClose }: { cid: string; id: string; name: string; onClose: () => void }) {
  const { data, isLoading, error } = useQuery({ queryKey: ['case', cid, 'tpl-test', id], queryFn: () => tplApi.test(cid, id), staleTime: 60_000 });
  const [only, setOnly] = useState<'hit' | 'all'>('hit');
  const rows = (data?.terms || []).filter((t) => only === 'all' || t.docs_hit > 0);
  return (
    <Dialog open onClose={onClose} size="lg" title={`Test “${name}” on this case`}
      description="Counts the items whose indexed text contains each term, now, without saving anything. Terms with many hits in an unrelated case are probably noisy: remove them in your copy of the template."
      footer={<Button variant="primary" onClick={onClose}>Close</Button>}>
      {isLoading ? <SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} width="80%" />)}</SkeletonGroup> : error ? <p>{(error as Error).message}</p> : data && (
        <div className="tp-test">
          <div className="tp-meta">
            <Badge tone="neutral" variant="soft" size="sm">{fmtNum(data.docs)} items scanned{data.limited ? ` of ${fmtNum(data.case_items)}` : ''}</Badge>
            <Badge tone={data.strong_rate > 0.05 ? 'warn' : 'success'} variant="soft" size="sm">strong packs hit {fmtNum(data.strong_docs_hit)} ({pct(data.strong_rate)})</Badge>
            {data.partial && <Badge tone="warn" variant="soft" size="sm">time limit reached — partial</Badge>}
            <PillTabs size="sm" aria-label="Which terms" value={only} onChange={(v) => setOnly(v as 'hit' | 'all')} items={[{ id: 'hit', label: 'Terms with hits' }, { id: 'all', label: 'All terms' }]} />
          </div>
          <div className="tp-scroll">
            <table className="tp-table">
              <thead><tr><th>Term</th><th>Pack</th><th>Strength</th><th className="ui-tnum">Items</th><th className="ui-tnum">Rate</th><th>Example</th></tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={`${r.pack}|${r.term}`}>
                    <td className="tp-termcell">{r.term}</td><td className="tp-faint">{data.packs.find((p) => p.pack === r.pack)?.name || r.pack}</td>
                    <td>{r.strength}</td><td className="ui-tnum">{fmtNum(r.docs_hit)}</td><td className="ui-tnum">{pct(r.rate)}</td>
                    <td className="tp-snip">{r.examples[0]?.snippet || ''}</td>
                  </tr>
                ))}
                {!rows.length && <tr><td colSpan={6} className="tp-faint">No term hits this case.</td></tr>}
              </tbody>
            </table>
          </div>
          <p className="tp-faint tp-small">{data.note}</p>
        </div>
      )}
    </Dialog>
  );
}

// ------------------------------------------------------------------ import / edit
function JsonDialog({ initial, title, replace, onClose }: { initial: string; title: string; replace: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const [text, setText] = useState(initial);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const parse = (): unknown => { try { return JSON.parse(text); } catch (e) { setMsg({ ok: false, text: `Not valid JSON: ${(e as Error).message}` }); return undefined; } };
  const validate = async () => {
    const t = parse(); if (t === undefined) return;
    const r = await tplApi.validate(t);
    setMsg(r.ok ? { ok: true, text: `Valid: ${r.template!.name} v${r.template!.version} · sha256 ${r.sha256!.slice(0, 16)}…` } : { ok: false, text: r.error || 'Invalid' });
  };
  const save = useMutation({
    mutationFn: async () => { const t = parse(); if (t === undefined) throw new Error('Fix the JSON first'); return tplApi.save(t, { replace, import: !replace }); },
    onSuccess: (s) => { qc.invalidateQueries({ queryKey: ['templates'] }); notify('success', `Saved “${s.name}” v${s.version}`, 'In your template library on this workstation; the change is logged.'); onClose(); },
    onError: (e) => setMsg({ ok: false, text: (e as Error).message }),
  });
  return (
    <Dialog open onClose={onClose} size="lg" title={title}
      description="Templates are JSON files (format case-template/1). Saving validates every term, pattern, rule and option first."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="secondary" onClick={validate}>Validate</Button>
        <Button variant="primary" loading={save.isPending} onClick={() => save.mutate()}>Save to my library</Button></>}>
      <div className="tp-json">
        {!replace && <div><input ref={file} type="file" accept=".json,application/json" hidden onChange={async (e) => { const f = e.target.files?.[0]; if (f) setText(await f.text()); }} />
          <Button size="sm" variant="secondary" leadingIcon={<Upload size={14} />} onClick={() => file.current?.click()}>Choose a .json file…</Button></div>}
        <TextArea value={text} onChange={(e) => { setText(e.target.value); setMsg(null); }} rows={18} spellCheck={false} className="tp-code" aria-label="Template JSON" />
        {msg && <div className={`tp-note ${msg.ok ? '' : 'tp-note--alert'}`} role="status">{msg.text}</div>}
      </div>
    </Dialog>
  );
}

function CopyDialog({ src, onClose }: { src: TemplateSummary; onClose: () => void }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const [id, setId] = useState(`${src.id}-local`.slice(0, 63));
  const [name, setName] = useState(`${src.name} (local)`);
  const copy = useMutation({
    mutationFn: () => tplApi.copy(src.id, { id, name }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['templates'] }); notify('success', 'Template copied', 'Edit your copy to add local slang, names and code words.'); onClose(); },
    onError: (e) => notify('alert', 'Could not copy', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} size="sm" title={`Copy “${src.name}”`}
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={copy.isPending} onClick={() => copy.mutate()}>Copy</Button></>}>
      <div className="tp-form">
        <Field label="Id" hint="lower-case letters, digits and '-'"><TextInput value={id} onChange={(e) => setId(e.target.value)} /></Field>
        <Field label="Name"><TextInput value={name} onChange={(e) => setName(e.target.value)} /></Field>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------ applied
function AppliedCard({ cid, a }: { cid: string; a: Application }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const notify = useNotify();
  const [confirm, setConfirm] = useState(false);
  const [test, setTest] = useState(false);
  const c = a.changes;
  const created = (xs: { created: boolean }[]) => xs.filter((x) => x.created).length;
  const unapply = useMutation({
    mutationFn: () => tplApi.unapply(cid, a.id),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ['case', cid] });
      const rm = r.removal!;
      notify('info', 'Template removed', `${rm.keyword_lists.length} keyword list(s), ${rm.rules.length} rule(s), ${rm.folders.length} folder(s) deleted; ${rm.kept.length} kept. Checklist answers are preserved in the audit record.`);
      setConfirm(false);
    },
    onError: (e) => notify('alert', 'Could not remove', (e as Error).message),
  });
  const go = (to: string) => nav(`/cases/${encodeURIComponent(cid)}/${to}`);
  return (
    <Card padding="lg" className="tp-applied" eyebrow={`Applied ${when(a.applied_at)}${a.applied_by ? ` by ${a.applied_by}` : ''}`}
      title={<span>{a.template_name} <span className="tp-faint">v{a.version}</span></span>}
      action={<div className="tp-actions">
        <Button size="sm" variant="secondary" leadingIcon={<FlaskConical size={14} />} onClick={() => setTest(true)}>Test on this case</Button>
        <Button size="sm" variant="ghost" leadingIcon={<Undo2 size={14} />} onClick={() => setConfirm(true)}>Remove…</Button>
      </div>}>
      <div className="tp-meta">
        <Badge size="sm" variant="outline" tone="neutral">{a.source === 'user' ? 'your library' : 'bundled'}</Badge>
        {a.sensitive && <Badge size="sm" variant="soft" tone="alert" icon={<ShieldAlert size={12} />}>Sensitive</Badge>}
        <span className="ui-mono tp-faint" title="SHA-256 of the exact template applied (stored in the case)">sha256 {a.sha256.slice(0, 16)}…</span>
      </div>
      {a.handling_note && <div className="tp-note tp-note--alert">{a.handling_note}</div>}
      <div className="ui-micro tp-faint">What it changed</div>
      <div className="tp-changes">
        <button className="tp-change" onClick={() => go('keywords')}><b className="ui-tnum">{created(c.keyword_lists)}</b> keyword lists created{c.keyword_lists.length - created(c.keyword_lists) ? `, ${c.keyword_lists.length - created(c.keyword_lists)} reused` : ''}</button>
        <button className="tp-change" onClick={() => go('automation')}><b className="ui-tnum">{created(c.rules)}</b> rules created{c.rules.length - created(c.rules) ? `, ${c.rules.length - created(c.rules)} reused` : ''}</button>
        <button className="tp-change" onClick={() => go('findings')}><b className="ui-tnum">{created(c.folders)}</b> report folders created{c.folders.length - created(c.folders) ? `, ${c.folders.length - created(c.folders)} reused` : ''}</button>
        <span className="tp-change"><b className="ui-tnum">{c.checklist.added}</b> checklist questions</span>
      </div>
      {c.skipped.length > 0 && <div className="tp-note tp-note--alert">Skipped: {c.skipped.map((s) => `${s.rule} (${s.reason})`).join('; ')}</div>}
      <details className="tp-details">
        <summary>Details</summary>
        <ul className="tp-list">
          {c.keyword_lists.map((x) => <li key={`k${x.id}`}>Keyword list #{x.id} “{x.name}” · {x.terms} term(s) · {x.created ? 'created' : 'reused'}</li>)}
          {c.rules.map((x) => <li key={`r${x.id}`}>Rule #{x.id} “{x.name}” · {x.created ? `created${x.enabled === false ? ' (off)' : ''}` : 'reused'}{x.summary ? ` — ${x.summary}` : ''}</li>)}
          {c.folders.map((x) => <li key={`f${x.id}`}>Folder #{x.id} “{x.name}” · {x.created ? 'created' : 'reused'}</li>)}
        </ul>
      </details>
      <div className="tp-two">
        <div>
          <div className="ui-micro tp-faint">Look first at</div>
          <div className="tp-chips">{a.artifact_categories.map((cat) => <Chip key={cat} size="sm" tone="cyan" onClick={() => nav(analyseHref(cid, { filters: { category: [cat] } }))}>{cat}</Chip>)}</div>
          <div className="ui-micro tp-faint">Identifiers</div>
          <div className="tp-chips">{a.entity_types.map((t) => <Chip key={t} size="sm" tone="lavender" onClick={() => go(`entities?type=${encodeURIComponent(t)}`)}>{t}</Chip>)}</div>
        </div>
        <div>
          {a.processing_notes.length > 0 && <><div className="ui-micro tp-faint">Processing notes</div><ul className="tp-list tp-small">{a.processing_notes.map((n) => <li key={n}>{n}</li>)}</ul></>}
          {a.hash_sets?.guidance && <p className="tp-small"><button className="tp-linkbtn" onClick={() => go('hashsets')}>Hash sets</button>: {a.hash_sets.guidance}</p>}
        </div>
      </div>
      {test && <TestDialog cid={cid} id={a.template_id} name={a.template_name} onClose={() => setTest(false)} />}
      <Dialog open={confirm} onClose={() => setConfirm(false)} size="sm" title={`Remove “${a.template_name}”?`}
        description="Deletes the keyword lists and rules this application created (with their hits), and the report folders it created while they are still empty. Tags already applied, findings and anything you created yourself stay. Checklist answers are kept in the audit record."
        footer={<><Button variant="ghost" onClick={() => setConfirm(false)}>Cancel</Button><Button variant="danger" loading={unapply.isPending} onClick={() => unapply.mutate()}>Remove</Button></>} />
    </Card>
  );
}

function ChecklistCard({ cid, items, apps }: { cid: string; items: CheckItem[]; apps: Application[] }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const [draft, setDraft] = useState<Record<number, string>>({});
  const upd = useMutation({
    mutationFn: (v: { id: number; status?: CheckStatus; answer?: string | null }) => tplApi.check(cid, v.id, { status: v.status, answer: v.answer }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['case', cid, 'templates'] }),
    onError: (e) => notify('alert', 'Could not save', (e as Error).message),
  });
  const done = items.filter((i) => i.status !== 'open').length;
  const byApp = useMemo(() => apps.filter((a) => !a.removed_at).map((a) => ({ a, items: items.filter((i) => i.application_id === a.id) })).filter((g) => g.items.length), [apps, items]);
  return (
    <Card padding="lg" title="Investigative checklist" subtitle="Your answers are work product, not evidence. Every change is audited."
      action={<div className="tp-actions"><Badge tone={done === items.length ? 'success' : 'neutral'} variant="soft" size="sm">{done}/{items.length} done</Badge>
        <Button size="sm" variant="ghost" leadingIcon={<Download size={14} />} onClick={() => saveApiFile(tplApi.checklistCsvUrl(cid), 'investigation-checklist.csv', 'CSV (*.csv)', notify)}>CSV</Button></div>}>
      {byApp.map(({ a, items: its }) => (
        <section key={a.id} className="tp-checkgroup">
          <div className="ui-micro tp-faint">{a.template_name}</div>
          <ol className="tp-checklist">
            {its.map((i) => (
              <li key={i.id} className={`tp-q tp-q--${i.status}`}>
                <div className="tp-q__head">
                  <span className="tp-q__text">{i.status === 'answered' && <CheckCircle2 size={15} aria-hidden className="tp-ok" />}{i.question}</span>
                  <PillTabs size="sm" aria-label={`Status: ${i.question}`} value={i.status} onChange={(v) => upd.mutate({ id: i.id, status: v as CheckStatus })}
                    items={(Object.keys(STATUS) as CheckStatus[]).map((s) => ({ id: s, label: STATUS[s] }))} />
                </div>
                {i.hint && <div className="tp-faint tp-small">{i.hint}</div>}
                <TextArea rows={2} className="tp-qnote" placeholder="Examiner note (where answered, item references, open points)…" aria-label={`Note: ${i.question}`}
                  value={draft[i.id] ?? i.answer ?? ''} onChange={(e) => setDraft({ ...draft, [i.id]: e.target.value })}
                  onBlur={() => { const v = draft[i.id]; if (v !== undefined && v !== (i.answer ?? '')) upd.mutate({ id: i.id, answer: v }); }} />
                {i.updated_by && <div className="tp-faint tp-small">Updated {when(i.updated_at)} by {i.updated_by}</div>}
              </li>
            ))}
          </ol>
        </section>
      ))}
    </Card>
  );
}

// ------------------------------------------------------------------ library card
function LibraryCard({ s, onView, onApply, onTest, onCopy, onEdit, onDelete }: {
  s: TemplateSummary; onView: () => void; onApply: () => void; onTest: () => void; onCopy: () => void; onEdit: () => void; onDelete: () => void;
}) {
  const notify = useNotify();
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  if (s.error) return <Card padding="md" className="tp-libcard"><b>{s.id}</b><div className="tp-note tp-note--alert">This file in your library is invalid: {s.error}</div></Card>;
  return (
    <Card padding="md" className="tp-libcard">
      <div className="tp-libcard__head">
        <b className="tp-libcard__name">{s.name}</b>
        <span className="tp-faint ui-tnum">v{s.version}</span>
      </div>
      <div className="tp-meta">
        <Badge tone="warn" variant="soft" size="sm">{s.status}</Badge>
        {s.source === 'user' && <Badge tone="info" variant="soft" size="sm">{s.overrides_bundled ? `modified (bundled v${s.bundled_version})` : 'your library'}</Badge>}
        {s.sensitive && <Badge tone="alert" variant="soft" size="sm" icon={<ShieldAlert size={12} />}>Sensitive</Badge>}
      </div>
      <p className="tp-libcard__sum">{s.summary}</p>
      <p className="tp-faint tp-small">{s.counts.packs} packs · {fmtNum(s.counts.terms)} terms · {s.counts.patterns} patterns · {s.counts.rules} rules · {s.counts.report_sections} sections · {s.counts.checklist} questions</p>
      <div className="tp-libcard__foot">
        <Button size="sm" variant="primary" leadingIcon={<Play size={14} />} onClick={onApply}>Apply…</Button>
        <Button size="sm" variant="secondary" onClick={onView}>View</Button>
        <Button size="sm" variant="ghost" leadingIcon={<FlaskConical size={14} />} onClick={onTest}>Test</Button>
        <Button ref={setAnchor} size="sm" variant="ghost" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)}>More</Button>
        <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} placement="bottom-end" aria-label={`More actions for ${s.name}`} items={[
          { id: 'export', label: 'Export JSON…', icon: <FileJson size={14} />, onSelect: () => saveApiFile(tplApi.exportUrl(s.id), `case-template-${s.id}-${s.version}.json`, 'JSON (*.json)', notify) },
          { id: 'copy', label: 'Copy to my library…', icon: <Copy size={14} />, onSelect: onCopy },
          { id: 'edit', label: s.source === 'user' ? 'Edit JSON…' : 'Edit (saves a local override)…', icon: <Pencil size={14} />, onSelect: onEdit },
          ...(s.source === 'user' ? [{ id: 'del', label: s.overrides_bundled ? 'Revert to bundled' : 'Delete from my library', icon: <Trash2 size={14} />, onSelect: onDelete }] : []),
        ]} />
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ page
export function TemplatesPage() {
  const cid = useCaseId();
  const qc = useQueryClient();
  const notify = useNotify();
  const lib = useLibrary();
  const st = useQuery({ queryKey: ['case', cid, 'templates'], queryFn: () => tplApi.caseState(cid) });
  const live = (st.data?.applications || []).filter((a) => !a.removed_at);
  const removed = (st.data?.applications || []).filter((a) => a.removed_at);
  const [tab, setTab] = useState<string>('case');
  useEffect(() => { if (st.data && !live.length) setTab('library'); }, [st.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const [view, setView] = useState<string | null>(null);
  const [apply, setApply] = useState<string | null>(null);
  const [test, setTest] = useState<TemplateSummary | null>(null);
  const [copy, setCopy] = useState<TemplateSummary | null>(null);
  const [json, setJson] = useState<{ title: string; text: string; replace: boolean } | null>(null);
  const del = useMutation({
    mutationFn: (id: string) => tplApi.remove(id),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ['templates'] }); notify('info', r.restored ? 'Reverted to the bundled template' : 'Template deleted', 'Logged in the template library change log.'); },
    onError: (e) => notify('alert', 'Could not delete', (e as Error).message),
  });
  const edit = async (s: TemplateSummary) => {
    try {
      const e = await tplApi.get(s.id);
      setJson({ title: `Edit “${s.name}”`, text: JSON.stringify(e.template as Template, null, 1), replace: true });
    } catch (err) { notify('alert', 'Could not load', (err as Error).message); }
  };
  return (
    <Page className="tp-page">
      <PageHead title="Case templates" subtitle="Ready-made set-ups by crime type: keyword packs (English, Hindi, Hinglish), identifier patterns, priority-review rules, report outline and an investigative checklist. Starter lists — review them locally."
        badge={live.length ? <Badge tone="lavender" variant="soft" size="sm">{live.length} applied</Badge> : undefined}
        actions={<Button variant="secondary" leadingIcon={<Upload size={15} />} onClick={() => setJson({ title: 'Import a template', text: '', replace: false })}>Import…</Button>} />
      <PillTabs aria-label="Case templates" value={tab} onChange={setTab} items={[{ id: 'case', label: 'This case', icon: <ClipboardList size={14} />, count: live.length || undefined }, { id: 'library', label: 'Library', icon: <BookTemplate size={14} />, count: lib.data?.items.length }]} />
      <p className="tp-faint tp-small tp-disclaimer">{st.data?.disclaimer || lib.data?.disclaimer}</p>
      {tab === 'case' && (
        <div className="tp-case">
          {st.isLoading ? <SkeletonGroup>{[1, 2].map((i) => <Skeleton key={i} width="90%" height={80} />)}</SkeletonGroup> : !live.length ? (
            <EmptyState variant="card" icon={<BookTemplate />} title="No template applied to this case"
              description="Pick the crime type in the library to add its keyword lists, rules, report sections and checklist in one step."
              actions={<Button variant="primary" onClick={() => setTab('library')}>Open the library</Button>} />
          ) : (
            <div className="tp-grid2">
              <div className="tp-col">{live.map((a) => <AppliedCard key={a.id} cid={cid} a={a} />)}</div>
              <div className="tp-col">{(st.data?.checklist.length || 0) > 0 && <ChecklistCard cid={cid} items={st.data!.checklist} apps={st.data!.applications} />}</div>
            </div>
          )}
          {removed.length > 0 && (
            <details className="tp-details">
              <summary>History ({removed.length} removed)</summary>
              <ul className="tp-list">{removed.map((a) => <li key={a.id}>{a.template_name} v{a.version} · applied {when(a.applied_at)} by {a.applied_by || '—'} · removed {when(a.removed_at)} by {a.removed_by || '—'}</li>)}</ul>
            </details>
          )}
        </div>
      )}
      {tab === 'library' && (
        lib.isLoading ? <SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} width="90%" height={90} />)}</SkeletonGroup> : (
          <div className="tp-library">
            {(lib.data?.items || []).map((s) => (
              <LibraryCard key={s.id} s={s} onView={() => setView(s.id)} onApply={() => setApply(s.id)} onTest={() => setTest(s)}
                onCopy={() => setCopy(s)} onEdit={() => edit(s)} onDelete={() => del.mutate(s.id)} />
            ))}
          </div>
        )
      )}
      {view && <TemplateDetail id={view} onClose={() => setView(null)} onApply={() => { setApply(view); setView(null); }} />}
      {apply && <ApplyDialog cid={cid} id={apply} onClose={() => setApply(null)} onApplied={() => { setApply(null); setTab('case'); }} />}
      {test && <TestDialog cid={cid} id={test.id} name={test.name} onClose={() => setTest(null)} />}
      {copy && <CopyDialog src={copy} onClose={() => setCopy(null)} />}
      {json && <JsonDialog initial={json.text} title={json.title} replace={json.replace} onClose={() => setJson(null)} />}
    </Page>
  );
}
