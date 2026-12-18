// The review screen: batch queue (left) · document viewer (centre) · coding panel (right). Keyboard-first:
// 1/2/3… first single-choice field, P cycles the second single-choice field (Privilege), H hot flag,
// N / Shift+N next / previous, Ctrl+Enter save & next, Ctrl+S save, R redact mode, T text, V native.
// Prioritised queue mode (queueId): a snapshot of the next 25 documents of a prioritisation project (highest score
// first, with periodic uncertainty samples); reaching the end loads the next set from the latest model.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Check, Flame, Highlighter, History, Scissors, Shuffle, Sparkles } from 'lucide-react';
import { Badge, Button, Checkbox, Chip, EmptyState, IconButton, PillTabs, Popover, ProgressLine, Skeleton, useToast } from '../../ui';
import { api } from '../../api/client';
import type { KeywordList } from '../../api/types';
import { qk, useLocalStorage } from '../../lib/hooks';
import { fmtBytes, fmtDate } from '../../lib/format';
import { REASON_LABEL, codingLabel, errText, papi, pct, rapi } from './api';
import type { Coding, CodingField, CodingValue, PrioExplain, PrioProject, Priority, ReviewItem } from './api';
import { Redactor } from './Redactor';

type Mode = 'text' | 'native' | 'redact';
const same = (a: Coding, b: Coding, fields: CodingField[]) => fields.every((f) => JSON.stringify(a[f.key] ?? null) === JSON.stringify(b[f.key] ?? null));
const typing = (e: KeyboardEvent) => { const t = e.target as HTMLElement | null; return !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable); };

export function ReviewScreen({ cid, batchId, itemId, queueId = null, onItem, onExit }: { cid: string; batchId: number | null; itemId: number | null; queueId?: number | null; onItem: (id: number) => void; onExit: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const fieldsQ = useQuery({ queryKey: qk.sub(cid, 'review', 'fields'), queryFn: () => rapi.fields(cid) });
  const batchQ = useQuery({ queryKey: qk.sub(cid, 'review', 'batch', batchId), queryFn: () => rapi.batch(cid, batchId as number), enabled: !!batchId });
  const soloQ = useQuery({ queryKey: qk.sub(cid, 'review', 'solo', itemId), queryFn: () => rapi.query(cid, { filters: { ids: [itemId as number] }, include_dirs: false }), enabled: !batchId && !!itemId });
  const kwQ = useQuery({ queryKey: qk.sub(cid, 'keyword-lists'), queryFn: () => api.keywordLists(cid) });
  const fields = useMemo(() => (fieldsQ.data || []).filter((f) => f.active), [fieldsQ.data]);
  // ---- prioritised review: project (queue mode: the queue's project; otherwise the first active trained one)
  const prjQ = useQuery({ queryKey: qk.sub(cid, 'review', 'prio', 'projects'), queryFn: () => papi.projects(cid) });
  const proj: PrioProject | undefined = queueId ? prjQ.data?.find((p) => p.id === queueId) : prjQ.data?.find((p) => p.active && !!p.model);
  const [qGen, setQGen] = useState(0);
  const [snap, setSnap] = useState<{ gen: number; ids: number[]; why: Record<number, Priority>; version: number | null } | null>(null);
  const queueQ = useQuery({ queryKey: ['prio-queue', cid, queueId, qGen], queryFn: () => papi.queue(cid, queueId as number, 25), enabled: !!queueId, staleTime: Infinity });
  useEffect(() => {
    const d = queueQ.data;
    if (d && (!snap || snap.gen !== qGen)) setSnap({ gen: qGen, ids: d.items.map((x) => x.id), why: Object.fromEntries(d.items.map((x) => [x.id, x.priority || { score: null }])), version: d.model_version });
  }, [queueQ.data, qGen, snap]);
  const qItemsQ = useQuery({ queryKey: qk.sub(cid, 'review', 'qitems', snap?.ids), queryFn: () => rapi.query(cid, { filters: { ids: snap?.ids || [] }, include_dirs: false, page_size: Math.max(1, snap?.ids.length || 1) }), enabled: !!queueId && !!snap?.ids.length });
  const items: ReviewItem[] = useMemo(() => {
    if (batchId) return batchQ.data?.items || [];
    if (queueId) {
      const by = new Map((qItemsQ.data?.items || []).map((x) => [x.id, x]));
      return (snap?.ids || []).flatMap((id) => { const x = by.get(id); return x ? [{ ...x, reviewed: proj ? x.coding[proj.field_key] != null : false, priority: snap?.why[id] }] : []; });
    }
    return soloQ.data?.items || [];
  }, [batchId, batchQ.data, queueId, qItemsQ.data, snap, proj, soloQ.data]);
  const listed = !!batchId || !!queueId;
  const listReady = batchId ? !!batchQ.data : queueId ? !!qItemsQ.data || (!!snap && !snap.ids.length) : false;
  const inQueue = items.find((x) => x.id === itemId);
  // a family / thread member outside the batch can be opened from the context strip ("peek")
  const peekQ = useQuery({ queryKey: qk.sub(cid, 'review', 'solo', itemId), queryFn: () => rapi.query(cid, { filters: { ids: [itemId as number] } }), enabled: listed && !!itemId && listReady && !inQueue });
  const current: ReviewItem | undefined = inQueue || (listed && itemId ? peekQ.data?.items[0] : undefined);
  const index = current ? items.findIndex((x) => x.id === current.id) : -1;
  const scoresQ = useQuery({ queryKey: qk.sub(cid, 'review', 'prio', 'scores', proj?.id, batchId, items.length), queryFn: () => papi.scores(cid, proj?.id as number, items.map((x) => x.id)), enabled: !!batchId && !!proj?.model && items.length > 0 });
  const explQ = useQuery({ queryKey: qk.sub(cid, 'review', 'prio', 'item', current?.id, proj?.id, proj?.model?.id), queryFn: () => papi.item(cid, current?.id as number, proj?.id), enabled: !!current && !!proj?.model });
  const expl = explQ.data?.projects[0];
  const [aiHl, setAiHl] = useLocalStorage<boolean>('ca.review.aihl', true);
  const aiTerms = useMemo(() => (aiHl && expl ? expl.for.filter((t) => t.highlight).map((t) => t.term) : []), [aiHl, expl]);
  const jumpFirst = useRef(false);
  const nextSet = useCallback(() => { jumpFirst.current = true; setQGen((g) => g + 1); }, []);

  useEffect(() => {   // open the first unreviewed document of the batch / queue set
    const fresh = queueId && jumpFirst.current && snap?.gen === qGen && items.length && items[0].id === snap.ids[0];
    if ((listed && !itemId && items.length) || fresh) { jumpFirst.current = false; onItem((items.find((x) => !x.reviewed) || items[0]).id); }
  }, [listed, queueId, itemId, items, onItem, snap, qGen]);

  const [mode, setMode] = useLocalStorage<Mode>('ca.review.mode', 'text');
  const [kwSel, setKwSel] = useLocalStorage<number[]>(`ca.review.kw.${cid}`, []);
  const [family, setFamily] = useLocalStorage<boolean>('ca.review.family', false);
  const [dups, setDups] = useLocalStorage<boolean>('ca.review.dups', false);
  const [draft, setDraft] = useState<Coding>({});
  const [saving, setSaving] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const armed = useRef(false);          // second N press discards unsaved coding
  const saved = current?.coding || {};
  useEffect(() => { setDraft(current?.coding || {}); armed.current = false; setShowHistory(false); }, [current?.id, current?.coding]);
  const dirty = !!current && !same(draft, saved, fields);
  const refresh = useCallback(() => qc.invalidateQueries({ queryKey: qk.sub(cid, 'review') }), [qc, cid]);

  const move = useCallback((delta: number, force = false) => {
    if (!items.length) return;
    if (dirty && !force && !armed.current) {
      armed.current = true;
      toast.show({ title: 'Coding not saved', description: 'Ctrl+Enter saves and moves on. Press the key again to leave without saving.', tone: 'warn', duration: 3500 });
      return;
    }
    const at = index < 0 ? (delta > 0 ? -1 : items.length) : index;
    const next = items[Math.max(0, Math.min(items.length - 1, at + delta))];
    if (queueId && delta > 0 && index === items.length - 1) { toast.show({ title: 'Loading the next most likely relevant documents', description: 'Ranked by the latest model.', tone: 'info', duration: 2000 }); nextSet(); return; }
    if (next && next.id !== current?.id) onItem(next.id); else if (delta > 0 && index === items.length - 1) toast.show({ title: 'End of the batch', tone: 'info', duration: 2000 });
  }, [items, index, dirty, current?.id, onItem, toast, queueId, nextSet]);

  const save = useCallback(async (andNext: boolean) => {
    if (!current || saving) return;
    setSaving(true);
    try {
      const values: Coding = {};
      for (const f of fields) if (JSON.stringify(draft[f.key] ?? null) !== JSON.stringify(saved[f.key] ?? null)) values[f.key] = draft[f.key] ?? null;
      const r = await rapi.code(cid, { item_ids: [current.id], values, apply_family: family, apply_duplicates: dups, batch_id: inQueue ? batchId : null });
      if (r.propagated) toast.show({ title: `Also applied to ${r.propagated} related document${r.propagated === 1 ? '' : 's'}`, tone: 'info', duration: 2500 });
      await refresh();
      if (andNext) move(1, true);
    } catch (e) { toast.show({ title: 'Coding was not saved', description: errText(e), tone: 'alert' }); } finally { setSaving(false); }
  }, [current, saving, fields, draft, saved, cid, family, dups, inQueue, batchId, toast, refresh, move]);

  const set = useCallback((key: string, v: CodingValue) => { armed.current = false; setDraft((d) => ({ ...d, [key]: v })); }, []);
  const singles = fields.filter((f) => f.kind === 'single');
  const flag = fields.find((f) => f.kind === 'flag');
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); void save(true); return; }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); void save(false); return; }
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e) || document.querySelector('[role="dialog"]')) return;
      const k = e.key.toLowerCase();
      if (/^[1-9]$/.test(k) && singles[0]) { const ch = singles[0].choices[Number(k) - 1]; if (ch) { e.preventDefault(); set(singles[0].key, draft[singles[0].key] === ch ? null : ch); } }
      else if (k === 'p' && singles[1]) { e.preventDefault(); const c = singles[1].choices; const i = c.indexOf(String(draft[singles[1].key] ?? '')); set(singles[1].key, c[(i + 1) % c.length]); }
      else if (k === 'h' && flag) { e.preventDefault(); set(flag.key, draft[flag.key] ? null : true); }
      else if (k === 'n') { e.preventDefault(); move(e.shiftKey ? -1 : 1); }
      else if (k === 't') setMode('text'); else if (k === 'v') setMode('native'); else if (k === 'r') setMode('redact');
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [save, move, set, singles, flag, draft, setMode]);

  const batch = batchQ.data;
  const loading = fieldsQ.isLoading || (batchId ? batchQ.isLoading : queueId ? (queueQ.isLoading || !snap || (snap.ids.length > 0 && qItemsQ.isLoading)) : soloQ.isLoading);
  const err = batchQ.error || soloQ.error || fieldsQ.error || queueQ.error || qItemsQ.error;
  const done = items.filter((x) => x.reviewed).length;
  const terms = useMemo(() => (kwQ.data || []).filter((l) => kwSel.includes(l.id)).flatMap((l) => l.terms), [kwQ.data, kwSel]);

  return (
    <div className="rv-screen ui-app">
      <header className="rv-bar">
        <IconButton label="Back to batches" icon={<ArrowLeft size={16} aria-hidden="true" />} variant="ghost" size="sm" onClick={onExit} />
        <div className="rv-bar__title">
          <strong>{batch ? batch.name : queueId ? `Prioritised queue · ${proj?.name || ''}` : 'Single document'}</strong>
          {batch && <span className="rv-muted rv-small">{batch.reviewer || 'Unassigned'}{batch.checked_out_by ? ` · checked out by ${batch.checked_out_by}` : ''}</span>}
          {queueId && <span className="rv-muted rv-small">{snap?.version ? `Model v${snap.version}` : 'No model yet — random training sample'} · AI-suggested priority, not a determination</span>}
        </div>
        {(batch || queueId) && <div className="rv-bar__progress"><ProgressLine value={done} max={Math.max(1, items.length)} valueText={queueId ? `${done} / ${items.length} coded in this set` : `${done} / ${items.length} reviewed · ${pct(done, items.length)}%`} tone="lime" thickness={6} aria-label={queueId ? 'Queue set progress' : 'Batch progress'} /></div>}
        {queueId && <Button size="sm" variant={done === items.length && items.length ? 'accent' : 'ghost'} onClick={nextSet}>Next set</Button>}
        <span style={{ flex: 1 }} />
        <KeywordPicker lists={kwQ.data || []} value={kwSel} onChange={setKwSel} />
        <PillTabs aria-label="Viewer" size="sm" value={mode} onChange={(m) => setMode(m as Mode)} items={[{ id: 'text', label: 'Text' }, { id: 'native', label: 'Native' }, { id: 'redact', label: 'Redact', icon: <Scissors size={13} aria-hidden="true" /> }]} />
        {batch && batch.status !== 'completed' && <Button size="sm" variant={done === items.length && items.length ? 'accent' : 'ghost'} onClick={async () => {
          try { await rapi.checkin(cid, batch.id, done === items.length); await refresh(); onExit(); } catch (e) { toast.show({ title: 'Check-in failed', description: errText(e), tone: 'alert' }); }
        }}>{done === items.length && items.length ? 'Complete batch' : 'Check in'}</Button>}
      </header>
      {err ? <EmptyState variant="card" title="Could not load the review set" description={errText(err)} actions={<Button onClick={onExit}>Back</Button>} />
        : loading ? <div className="rv-body"><Skeleton variant="card" height={500} /></div> : (
          <div className={`rv-body${listed ? '' : ' rv-body--solo'}`}>
            {listed && (
              <nav className="rv-queue ui-scroll" aria-label={queueId ? 'Prioritised documents' : 'Documents in this batch'}>
                {items.map((it, i) => <QueueRow key={it.id} it={it} n={i + 1} active={it.id === current?.id} primary={proj && queueId ? proj.field_key : singles[0]?.key}
                  prio={queueId ? it.priority : scoresQ.data?.scores[String(it.id)]}
                  onClick={() => { if (it.id !== current?.id) { if (dirty && !window.confirm('Leave this document without saving its coding?')) return; onItem(it.id); } }} />)}
                {queueId && snap && !snap.ids.length && <EmptyState size="sm" title="Nothing left to prioritise" description="Every document has been coded for this field." />}
              </nav>
            )}
            <main className="rv-view">
              {current ? (
                <>
                  <div className="rv-dochead">
                    <div className="rv-dochead__main">
                      <div className="rv-docname ui-ellipsis" title={current.vpath}>{current.email?.subject || current.name}</div>
                      <div className="rv-muted rv-small ui-ellipsis">
                        {current.category} · {fmtBytes(current.size)} · {fmtDate(current.email?.sent_at || current.doc_time || current.mtime) || 'no date'}
                        {current.custodian ? ` · ${current.custodian}` : ''}{current.email?.from ? ` · from ${current.email.from}` : ''} · item #{current.id}
                      </div>
                    </div>
                    {batchId && !inQueue && <Badge tone="warn" variant="soft" shape="pill">Not in this batch</Badge>}
                    {index >= 0 && <span className="rv-muted rv-small ui-tnum">{index + 1} / {items.length}</span>}
                    <IconButton label="Previous document (Shift+N)" glyph="prev" size="sm" variant="soft" onClick={() => move(-1)} disabled={index <= 0 && !!inQueue} />
                    <IconButton label="Next document (N)" glyph="next" size="sm" variant="soft" onClick={() => move(1)} disabled={index === items.length - 1} />
                  </div>
                  <ContextStrip cid={cid} item={current} onOpen={onItem} primary={singles[0]?.key} />
                  <div className="rv-doc">
                    {mode === 'redact' ? <Redactor cid={cid} item={current} onChanged={refresh} />
                      : mode === 'native' ? <NativeView cid={cid} item={current} />
                      : <TextView cid={cid} item={current} terms={terms} aiTerms={aiTerms} />}
                  </div>
                </>
              ) : <EmptyState title={items.length || peekQ.isLoading ? 'Loading document…' : queueId ? 'The queue is empty' : 'This batch has no documents'} />}
            </main>
            <aside className="rv-code ui-scroll" aria-label="Coding">
              {current && (
                <>
                  {proj && <PriorityPanel project={proj} expl={expl} loading={explQ.isLoading} reason={queueId ? current.priority?.reason : undefined} hl={aiHl} onHl={setAiHl} />}
                  {fields.map((f, fi) => <FieldInput key={f.id} field={f} value={draft[f.key] ?? null} onChange={(v) => set(f.key, v)}
                    hint={f === singles[0] ? 'num' : f === singles[1] ? 'P' : f === flag ? 'H' : undefined} first={fi === 0} />)}
                  <div className="rv-code__opts">
                    <Checkbox checked={family} onChange={setFamily} label="Apply to family" />
                    <Checkbox checked={dups} onChange={setDups} label="Apply to exact duplicates" />
                  </div>
                  <div className="rv-code__actions">
                    <Button variant="primary" block loading={saving} onClick={() => save(true)}>{dirty || !current.reviewed ? 'Save & next' : 'Next'}<kbd className="rv-kbd rv-kbd--on">Ctrl ↵</kbd></Button>
                    <Button variant="secondary" block disabled={!dirty || saving} onClick={() => save(false)}>Save</Button>
                  </div>
                  <div className="rv-code__state rv-small">
                    {dirty ? <span className="rv-warn">Unsaved changes</span> : current.reviewed ? <span className="rv-ok"><Check size={13} aria-hidden="true" /> Reviewed{current.reviewed_by ? ` by ${current.reviewed_by}` : ''}</span> : <span className="rv-muted">Not reviewed yet</span>}
                    <button type="button" className="rv-link" onClick={() => setShowHistory((v) => !v)}><History size={13} aria-hidden="true" /> History</button>
                  </div>
                  {showHistory && <HistoryList cid={cid} id={current.id} fields={fieldsQ.data || []} />}
                  <div className="rv-keys rv-muted">
                    <span><kbd className="rv-kbd">1</kbd>–<kbd className="rv-kbd">{Math.min(9, singles[0]?.choices.length || 3)}</kbd> {singles[0]?.label.toLowerCase() || 'choice'}</span>
                    <span><kbd className="rv-kbd">P</kbd> privilege</span><span><kbd className="rv-kbd">H</kbd> hot</span>
                    <span><kbd className="rv-kbd">N</kbd> next</span><span><kbd className="rv-kbd">⇧N</kbd> previous</span>
                    <span><kbd className="rv-kbd">T</kbd> <kbd className="rv-kbd">V</kbd> <kbd className="rv-kbd">R</kbd> text / native / redact</span>
                  </div>
                </>
              )}
            </aside>
          </div>
        )}
    </div>
  );
}

function QueueRow({ it, n, active, primary, prio, onClick }: { it: ReviewItem; n: number; active: boolean; primary?: string; prio?: Priority | null; onClick: () => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (active) ref.current?.scrollIntoView({ block: 'nearest' }); }, [active]);
  const attach = it.family_id != null && it.family_id !== it.id;
  const v = primary ? it.coding[primary] : null;
  return (
    <button ref={ref} type="button" className={`rv-qrow${active ? ' is-active' : ''}${attach ? ' is-child' : ''}`} onClick={onClick} aria-current={active || undefined}>
      <span className={`rv-qrow__mark${it.reviewed ? ' is-done' : ''}`} aria-label={it.reviewed ? 'Reviewed' : 'Not reviewed'}>{it.reviewed ? <Check size={11} aria-hidden="true" /> : <span className="ui-tnum">{n}</span>}</span>
      <span className="rv-qrow__text">
        <span className="rv-qrow__name ui-ellipsis">{it.email?.subject || it.name}</span>
        <span className="rv-qrow__meta ui-ellipsis">{it.category}{v ? ` · ${codingLabel(v)}` : ''}</span>
      </span>
      {it.coding.hot === true && <Flame size={13} className="rv-hot" aria-label="Hot document" />}
      {it.has_redactions && <Scissors size={12} className="rv-muted" aria-label="Has redactions" />}
      {prio?.reason && prio.reason !== 'high_score' && <Shuffle size={12} className="rv-muted" aria-label={REASON_LABEL[prio.reason]} />}
      {prio && prio.score != null && <ScoreBadge score={prio.score} />}
    </button>
  );
}

function ContextStrip({ cid, item, onOpen, primary }: { cid: string; item: ReviewItem; onOpen: (id: number) => void; primary?: string }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'context', item.id), queryFn: () => rapi.context(cid, item.id) });
  const d = q.data;
  if (!d || (!d.family.length && !d.thread.length && !d.duplicates.length)) return null;
  const group = (label: string, list: ReviewItem[]) => list.length > 0 && (
    <div className="rv-ctx__group">
      <span className="ui-micro rv-muted">{label} · {list.length}</span>
      <div className="rv-ctx__items">
        {list.slice(0, 40).map((x) => (
          <Chip key={x.id} size="sm" tone={x.id === item.id ? 'dark' : 'neutral'} selected={x.id === item.id} onClick={() => onOpen(x.id)}
            dot={primary && x.coding[primary] ? 'lime' : undefined} title={`${x.name}${primary && x.coding[primary] ? ` — ${codingLabel(x.coding[primary])}` : ''}`}>
            <span className="rv-ctx__chip ui-ellipsis">{label === 'Thread' ? `${fmtDate(x.email?.sent_at || null).slice(0, 10)} ${x.email?.from_name || x.email?.from || x.name}` : x.name}</span>
          </Chip>
        ))}
      </div>
    </div>
  );
  return <div className="rv-ctx ui-scroll">{group('Family', d.family)}{group('Thread', d.thread)}{group('Duplicates', d.duplicates)}</div>;
}

function FieldInput({ field, value, onChange, hint }: { field: CodingField; value: CodingValue; onChange: (v: CodingValue) => void; hint?: string; first?: boolean }) {
  return (
    <fieldset className="rv-field">
      <legend className="ui-micro rv-muted">{field.label}{hint && hint !== 'num' && <kbd className="rv-kbd">{hint}</kbd>}</legend>
      {field.kind === 'single' && field.choices.map((ch, i) => (
        <button key={ch} type="button" role="radio" aria-checked={value === ch} className={`rv-choice${value === ch ? ' is-on' : ''}`} onClick={() => onChange(value === ch ? null : ch)}>
          {hint === 'num' && i < 9 && <kbd className="rv-kbd">{i + 1}</kbd>}<span>{ch}</span>
        </button>
      ))}
      {field.kind === 'multi' && (
        <div className="rv-chips">
          {field.choices.map((ch) => { const arr = Array.isArray(value) ? value : []; const on = arr.includes(ch);
            return <Chip key={ch} size="sm" tone={on ? 'lavender' : 'outline'} selected={on} onClick={() => { const next = on ? arr.filter((x) => x !== ch) : [...arr, ch]; onChange(next.length ? next : null); }}>{ch}</Chip>; })}
          {!field.choices.length && <span className="rv-muted rv-small">No choices defined</span>}
        </div>
      )}
      {field.kind === 'flag' && <button type="button" role="switch" aria-checked={value === true} className={`rv-choice${value === true ? ' is-on is-hot' : ''}`} onClick={() => onChange(value === true ? null : true)}><Flame size={14} aria-hidden="true" /><span>{value === true ? `${field.label}` : `Mark as ${field.label.toLowerCase()}`}</span></button>}
      {field.kind === 'text' && <textarea className="rv-input" rows={3} value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value || null)} placeholder="Internal note — never produced" />}
    </fieldset>
  );
}

function HistoryList({ cid, id, fields }: { cid: string; id: number; fields: CodingField[] }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'coding', id), queryFn: () => rapi.coding(cid, id) });
  const label = (k: string) => fields.find((f) => f.key === k)?.label || k;
  if (!q.data) return <Skeleton lines={3} />;
  if (!q.data.history.length) return <div className="rv-muted rv-small">No coding history.</div>;
  return (
    <ol className="rv-history">
      {q.data.history.map((h) => (
        <li key={h.id}>
          <div><strong>{label(h.field)}</strong>: {codingLabel(h.old)} → {codingLabel(h.new)}</div>
          <div className="rv-muted">{h.actor || 'unnamed'} · {fmtDate(h.at, { seconds: true })}{h.source !== 'direct' ? ` · via ${h.source} of #${h.source_item_id}` : ''}</div>
        </li>
      ))}
    </ol>
  );
}

function KeywordPicker({ lists, value, onChange }: { lists: KeywordList[]; value: number[]; onChange: (v: number[]) => void }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const n = lists.filter((l) => value.includes(l.id)).length;
  return (
    <>
      <Button ref={setAnchor} size="sm" variant={n ? 'secondary' : 'ghost'} leadingIcon={<Highlighter size={14} aria-hidden="true" />} onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        {n ? `Highlight: ${n} list${n === 1 ? '' : 's'}` : 'Highlight keywords'}
      </Button>
      <Popover open={open} anchor={anchor} onClose={() => setOpen(false)} placement="bottom-end">
        <div className="rv-pop">
          <div className="ui-micro rv-muted">Keyword lists to highlight in every document</div>
          {lists.map((l) => <Checkbox key={l.id} checked={value.includes(l.id)} onChange={(c) => onChange(c ? [...value, l.id] : value.filter((x) => x !== l.id))} label={`${l.name} (${l.terms.length} terms)`} />)}
          {!lists.length && <div className="rv-muted rv-small">This case has no keyword lists yet (Keywords view).</div>}
        </div>
      </Popover>
    </>
  );
}

const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
function buildRegex(terms: KeywordList['terms']): RegExp | null {
  const parts: string[] = [];
  for (const t of terms.slice(0, 400)) {
    if (!t.term) continue;
    if (t.is_regex) { try { new RegExp(t.term); parts.push(`(?:${t.term})`); } catch { /* skip invalid for JS */ } } else parts.push(esc(t.term).replace(/\s+/g, '\\s+'));
  }
  if (!parts.length) return null;
  try { return new RegExp(parts.join('|'), 'gi'); } catch { return null; }
}

function aiRegex(terms: string[]): RegExp | null {
  if (!terms.length) return null;
  try { return new RegExp(`(?<![\\p{L}\\p{M}\\p{N}])(?:${terms.map(esc).join('|')})(?![\\p{L}\\p{M}\\p{N}])`, 'giu'); } catch { return null; }
}

type Seg = string | { m: string; ai?: boolean };
function TextView({ cid, item, terms, aiTerms = [] }: { cid: string; item: ReviewItem; terms: KeywordList['terms']; aiTerms?: string[] }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'text', item.id), queryFn: () => api.text(cid, item.id) });
  const re = useMemo(() => buildRegex(terms), [terms]);
  const are = useMemo(() => aiRegex(aiTerms), [aiTerms]);
  const parts = useMemo(() => {
    const text = (q.data?.text || '').slice(0, 600000);
    let hits = 0, aiHits = 0;
    const split = (str: string, rx: RegExp | null, ai: boolean, out: Seg[]) => {
      if (!rx || !str) { out.push(str); return; }
      let last = 0, m: RegExpExecArray | null;
      rx.lastIndex = 0;
      while ((m = rx.exec(str)) && hits + aiHits < 5000) {
        if (!m[0]) { rx.lastIndex++; continue; }
        if (m.index > last) out.push(str.slice(last, m.index));
        out.push({ m: m[0], ai }); last = m.index + m[0].length;
        if (ai) aiHits++; else hits++;
      }
      out.push(str.slice(last));
    };
    const first: Seg[] = [];
    split(text, re, false, first);
    const nodes: Seg[] = [];
    for (const p of first) { if (typeof p === 'string') split(p, are, true, nodes); else nodes.push(p); }
    return { nodes, hits, aiHits };
  }, [q.data, re, are]);
  if (q.isLoading) return <div className="rv-pad"><Skeleton lines={12} /></div>;
  if (q.isError) return <EmptyState title="Text unavailable" description={errText(q.error)} />;
  if (!q.data?.text) return <EmptyState size="sm" title="No extracted text" description="Use the Native view (V) to look at the document itself." />;
  return (
    <div className="rv-textwrap ui-scroll">
      {(re || are || q.data.truncated) && <div className="rv-note rv-small">{[re ? `${parts.hits} keyword hit${parts.hits === 1 ? '' : 's'} highlighted` : '', are ? `${parts.aiHits} term${parts.aiHits === 1 ? '' : 's'} behind the AI-suggested priority underlined` : ''].filter(Boolean).join(' · ')}{q.data.truncated ? ' · long text, first part shown' : ''}</div>}
      <pre className="rv-text">{parts.nodes.map((p, i) => (typeof p === 'string' ? p : <mark key={i} className={p.ai ? 'rv-mark-ai' : undefined} title={p.ai ? 'Raises the AI-suggested priority' : undefined}>{p.m}</mark>))}</pre>
    </div>
  );
}

function NativeView({ cid, item }: { cid: string; item: ReviewItem }) {
  const mime = item.mime || '';
  if (mime.startsWith('image/') || item.category === 'Picture') return <div className="rv-native ui-scroll"><img src={api.contentUrl(cid, item.id)} alt={item.name} /></div>;
  if (mime === 'application/pdf' || item.ext === 'pdf') return <iframe className="rv-frame" title={item.name} src={api.contentUrl(cid, item.id)} />;
  return <RenditionPages cid={cid} item={item} />;
}

function RenditionPages({ cid, item }: { cid: string; item: ReviewItem }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'rendition', item.id), queryFn: () => rapi.rendition(cid, item.id) });
  if (q.isError) return <EmptyState title="No page view for this document" description={errText(q.error)} />;
  if (!q.data) return <div className="rv-pad"><Skeleton variant="rect" height={600} /></div>;
  return (
    <div className="rv-native ui-scroll">
      <div className="rv-note rv-small">Page view typeset from the extracted text — a derived rendition, not the original layout. <a className="rv-link" href={api.contentUrl(cid, item.id, true)}>Download the original file</a></div>
      {q.data.pages.map((p, i) => <img key={i} className="rv-pageimg" loading="lazy" src={rapi.pageUrl(cid, item.id, i + 1, 1100)} alt={`Page ${i + 1}`} style={{ aspectRatio: `${p.w} / ${p.h}` }} />)}
    </div>
  );
}

function band(score: number) { return score >= 70 ? 'hi' : score >= 40 ? 'mid' : 'lo'; }
function ScoreBadge({ score, size = 'sm' }: { score: number; size?: 'sm' | 'lg' }) {
  return <span className={`pr-score pr-score--${size}`} data-band={band(score)} title={`AI-suggested priority ${score.toFixed(1)} / 100 (not a determination)`}>{Math.round(score)}</span>;
}

function PriorityPanel({ project, expl, loading, reason, hl, onHl }: { project: PrioProject; expl?: PrioExplain; loading: boolean; reason?: Priority['reason']; hl: boolean; onHl: (v: boolean) => void }) {
  const max = Math.max(1e-9, ...(expl?.for || []).map((t) => Math.abs(t.weight)), ...(expl?.against || []).map((t) => Math.abs(t.weight)));
  return (
    <section className="pr-panel" aria-label="AI-suggested priority">
      <div className="pr-panel__head">
        <Sparkles size={14} aria-hidden="true" />
        <span className="ui-micro">AI-suggested priority</span>
        <span style={{ flex: 1 }} />
        {expl && <ScoreBadge score={expl.score} size="lg" />}
      </div>
      {!project.model ? <div className="rv-muted rv-small">No model yet for “{project.name}”: {Math.max(0, project.settings.min_each - project.positives)} more positive and {Math.max(0, project.settings.min_each - project.negatives_coded)} more negative decisions needed.</div>
        : loading ? <Skeleton lines={2} /> : !expl ? <div className="rv-muted rv-small">No score for this document.</div> : (
          <>
            <div className="rv-muted rv-small">{project.name} · model v{expl.model_version}{expl.rank ? ` · rank ${expl.rank}` : ''}{reason && reason !== 'high_score' ? ` · ${REASON_LABEL[reason]}` : ''}</div>
            {expl.for.length > 0 && <div className="pr-terms" aria-label="Terms raising the score">{expl.for.map((t) => <span key={`${t.kind}:${t.term}`} className="pr-term is-for" title={`${t.kind} · +${t.weight.toFixed(3)} log-odds`}><i style={{ width: `${Math.max(8, (Math.abs(t.weight) / max) * 100)}%` }} />{t.term}{t.kind !== 'text' && <small>{t.kind}</small>}</span>)}</div>}
            {expl.against.length > 0 && <div className="pr-terms" aria-label="Terms lowering the score">{expl.against.map((t) => <span key={`${t.kind}:${t.term}`} className="pr-term is-against" title={`${t.kind} · ${t.weight.toFixed(3)} log-odds`}><i style={{ width: `${Math.max(8, (Math.abs(t.weight) / max) * 100)}%` }} />{t.term}{t.kind !== 'text' && <small>{t.kind}</small>}</span>)}</div>}
            <div className="pr-panel__foot">
              <Checkbox checked={hl} onChange={onHl} label="Underline terms" />
              <span className="rv-muted rv-small" title={expl.note}>Not a determination</span>
            </div>
          </>
        )}
    </section>
  );
}
