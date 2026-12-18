// The review screen: batch queue (left) · document viewer (centre) · coding panel (right). Keyboard-first:
// 1/2/3… first single-choice field, P cycles the second single-choice field (Privilege), H hot flag,
// N / Shift+N next / previous, Ctrl+Enter save & next, Ctrl+S save, R redact mode, T text, V native.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Check, Flame, Highlighter, History, Scissors } from 'lucide-react';
import { Badge, Button, Checkbox, Chip, EmptyState, IconButton, PillTabs, Popover, ProgressLine, Skeleton, useToast } from '../../ui';
import { api } from '../../api/client';
import type { KeywordList } from '../../api/types';
import { qk, useLocalStorage } from '../../lib/hooks';
import { fmtBytes, fmtDate } from '../../lib/format';
import { codingLabel, errText, pct, rapi } from './api';
import type { Coding, CodingField, CodingValue, ReviewItem } from './api';
import { Redactor } from './Redactor';

type Mode = 'text' | 'native' | 'redact';
const same = (a: Coding, b: Coding, fields: CodingField[]) => fields.every((f) => JSON.stringify(a[f.key] ?? null) === JSON.stringify(b[f.key] ?? null));
const typing = (e: KeyboardEvent) => { const t = e.target as HTMLElement | null; return !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable); };

export function ReviewScreen({ cid, batchId, itemId, onItem, onExit }: { cid: string; batchId: number | null; itemId: number | null; onItem: (id: number) => void; onExit: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const fieldsQ = useQuery({ queryKey: qk.sub(cid, 'review', 'fields'), queryFn: () => rapi.fields(cid) });
  const batchQ = useQuery({ queryKey: qk.sub(cid, 'review', 'batch', batchId), queryFn: () => rapi.batch(cid, batchId as number), enabled: !!batchId });
  const soloQ = useQuery({ queryKey: qk.sub(cid, 'review', 'solo', itemId), queryFn: () => rapi.query(cid, { filters: { ids: [itemId as number] }, include_dirs: false }), enabled: !batchId && !!itemId });
  const kwQ = useQuery({ queryKey: qk.sub(cid, 'keyword-lists'), queryFn: () => api.keywordLists(cid) });
  const fields = useMemo(() => (fieldsQ.data || []).filter((f) => f.active), [fieldsQ.data]);
  const items: ReviewItem[] = useMemo(() => (batchId ? batchQ.data?.items || [] : soloQ.data?.items || []), [batchId, batchQ.data, soloQ.data]);
  const inQueue = items.find((x) => x.id === itemId);
  // a family / thread member outside the batch can be opened from the context strip ("peek")
  const peekQ = useQuery({ queryKey: qk.sub(cid, 'review', 'solo', itemId), queryFn: () => rapi.query(cid, { filters: { ids: [itemId as number] } }), enabled: !!batchId && !!itemId && !!batchQ.data && !inQueue });
  const current: ReviewItem | undefined = inQueue || (batchId && itemId ? peekQ.data?.items[0] : undefined);
  const index = current ? items.findIndex((x) => x.id === current.id) : -1;

  useEffect(() => {   // open the first unreviewed document of the batch
    if (batchId && !itemId && items.length) onItem((items.find((x) => !x.reviewed) || items[0]).id);
  }, [batchId, itemId, items, onItem]);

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
    if (next && next.id !== current?.id) onItem(next.id); else if (delta > 0 && index === items.length - 1) toast.show({ title: 'End of the batch', tone: 'info', duration: 2000 });
  }, [items, index, dirty, current?.id, onItem, toast]);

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
  const loading = fieldsQ.isLoading || (batchId ? batchQ.isLoading : soloQ.isLoading);
  const err = batchQ.error || soloQ.error || fieldsQ.error;
  const done = items.filter((x) => x.reviewed).length;
  const terms = useMemo(() => (kwQ.data || []).filter((l) => kwSel.includes(l.id)).flatMap((l) => l.terms), [kwQ.data, kwSel]);

  return (
    <div className="rv-screen ui-app">
      <header className="rv-bar">
        <IconButton label="Back to batches" icon={<ArrowLeft size={16} aria-hidden="true" />} variant="ghost" size="sm" onClick={onExit} />
        <div className="rv-bar__title">
          <strong>{batch ? batch.name : 'Single document'}</strong>
          {batch && <span className="rv-muted rv-small">{batch.reviewer || 'Unassigned'}{batch.checked_out_by ? ` · checked out by ${batch.checked_out_by}` : ''}</span>}
        </div>
        {batch && <div className="rv-bar__progress"><ProgressLine value={done} max={Math.max(1, items.length)} valueText={`${done} / ${items.length} reviewed · ${pct(done, items.length)}%`} tone="lime" thickness={6} aria-label="Batch progress" /></div>}
        <span style={{ flex: 1 }} />
        <KeywordPicker lists={kwQ.data || []} value={kwSel} onChange={setKwSel} />
        <PillTabs aria-label="Viewer" size="sm" value={mode} onChange={(m) => setMode(m as Mode)} items={[{ id: 'text', label: 'Text' }, { id: 'native', label: 'Native' }, { id: 'redact', label: 'Redact', icon: <Scissors size={13} aria-hidden="true" /> }]} />
        {batch && batch.status !== 'completed' && <Button size="sm" variant={done === items.length && items.length ? 'accent' : 'ghost'} onClick={async () => {
          try { await rapi.checkin(cid, batch.id, done === items.length); await refresh(); onExit(); } catch (e) { toast.show({ title: 'Check-in failed', description: errText(e), tone: 'alert' }); }
        }}>{done === items.length && items.length ? 'Complete batch' : 'Check in'}</Button>}
      </header>
      {err ? <EmptyState variant="card" title="Could not load the review set" description={errText(err)} actions={<Button onClick={onExit}>Back</Button>} />
        : loading ? <div className="rv-body"><Skeleton variant="card" height={500} /></div> : (
          <div className={`rv-body${batchId ? '' : ' rv-body--solo'}`}>
            {batchId && (
              <nav className="rv-queue ui-scroll" aria-label="Documents in this batch">
                {items.map((it, i) => <QueueRow key={it.id} it={it} n={i + 1} active={it.id === current?.id} primary={singles[0]?.key} onClick={() => { if (it.id !== current?.id) { if (dirty && !window.confirm('Leave this document without saving its coding?')) return; onItem(it.id); } }} />)}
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
                      : <TextView cid={cid} item={current} terms={terms} />}
                  </div>
                </>
              ) : <EmptyState title={items.length || peekQ.isLoading ? 'Loading document…' : 'This batch has no documents'} />}
            </main>
            <aside className="rv-code ui-scroll" aria-label="Coding">
              {current && (
                <>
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

function QueueRow({ it, n, active, primary, onClick }: { it: ReviewItem; n: number; active: boolean; primary?: string; onClick: () => void }) {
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

function TextView({ cid, item, terms }: { cid: string; item: ReviewItem; terms: KeywordList['terms'] }) {
  const q = useQuery({ queryKey: qk.sub(cid, 'text', item.id), queryFn: () => api.text(cid, item.id) });
  const re = useMemo(() => buildRegex(terms), [terms]);
  const parts = useMemo(() => {
    const text = (q.data?.text || '').slice(0, 600000);
    if (!re || !text) return { nodes: [text] as (string | { m: string })[], hits: 0 };
    const nodes: (string | { m: string })[] = [];
    let last = 0, hits = 0, m: RegExpExecArray | null;
    re.lastIndex = 0;
    while ((m = re.exec(text)) && hits < 5000) {
      if (!m[0]) { re.lastIndex++; continue; }
      if (m.index > last) nodes.push(text.slice(last, m.index));
      nodes.push({ m: m[0] }); last = m.index + m[0].length; hits++;
    }
    nodes.push(text.slice(last));
    return { nodes, hits };
  }, [q.data, re]);
  if (q.isLoading) return <div className="rv-pad"><Skeleton lines={12} /></div>;
  if (q.isError) return <EmptyState title="Text unavailable" description={errText(q.error)} />;
  if (!q.data?.text) return <EmptyState size="sm" title="No extracted text" description="Use the Native view (V) to look at the document itself." />;
  return (
    <div className="rv-textwrap ui-scroll">
      {(re || q.data.truncated) && <div className="rv-note rv-small">{re ? `${parts.hits} keyword hit${parts.hits === 1 ? '' : 's'} highlighted` : ''}{q.data.truncated ? ' · long text, first part shown' : ''}</div>}
      <pre className="rv-text">{parts.nodes.map((p, i) => (typeof p === 'string' ? p : <mark key={i}>{p.m}</mark>))}</pre>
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
