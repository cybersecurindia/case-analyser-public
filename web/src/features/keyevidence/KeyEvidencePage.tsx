// Route /cases/:caseId/key-evidence — the Key evidence module: every starred item and record in the examiner's order
// of importance (drag or ↑/↓ to rank), filters (kind, type, evidence, custodian, date), inline notes, open the item /
// the message in its conversation, promote to a finding, remove, and export (key-evidence package ZIP with natives +
// manifest, Word / PDF / HTML document with the certificate placeholder, Excel). Backend: analyser/features/key_evidence.py.
import { useEffect, useMemo, useRef, useState, type DragEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  ArrowDown, ArrowUp, Bookmark, ExternalLink, FileArchive, FileDown, FileSpreadsheet, FileText, GripVertical, Lock, MessageSquare,
  Pencil, Search, ShieldAlert, ShieldCheck, ShieldQuestion, Star, Trash2, X,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, Chip, Dialog, EmptyState, IconButton, Menu, Skeleton, SkeletonGroup } from '../../ui';
import { api } from '../../api/client';
import { qk, useCaseDetail, useCaseId } from '../../lib/hooks';
import { fmtBytes, fmtDate, fmtNum, useCaseTz, useTzDisplay } from '../../lib/format';
import { analyseHref } from '../../lib/searchState';
import { toast } from '../../components/ui';
import { openItemWindow } from '../../examine/itemMenu';
import { Page, PageHead, Pager, Field, TextInput, TextArea } from '../../pages/screenKit';
import { saveCaseExport } from '../exports/save';
import { cpath, req } from '../exports/api';
import { keApi, type KeExportFormat, type KeKind, type KeListQuery, type KeSort, type KeyEvidence } from './api';
import { FolderDown } from 'lucide-react';
import { dataExportHref } from '../dataexport/api';
import './keyevidence.css';
import './keyevidence-page.css';

const PAGE = 200;
const SORTS: { id: KeSort; label: string }[] = [{ id: 'rank', label: 'Rank' }, { id: 'doc_time', label: 'Date' }, { id: 'at', label: 'Recently starred' }];

const s = (v: unknown) => (v == null ? '' : String(v));
function label(e: KeyEvidence): string {
  const sn = e.snapshot || {};
  if (e.kind === 'artifact') return s(sn.artifact_title).replace(/\s+/g, ' ').trim().slice(0, 160) || `${s(sn.artifact_type) || 'record'} #${e.target_id}`;
  return s(sn.name) || `item #${e.target_id}`;
}
const ref = (e: KeyEvidence) => `KE-${String(e.rank ?? 0).padStart(3, '0')}`;
const dataOf = (e: KeyEvidence) => ((e.snapshot?.data as Record<string, unknown> | undefined) || {});
function chatHref(cid: string, e: KeyEvidence): string | null {
  const d = dataOf(e);
  if (e.kind !== 'artifact' || e.snapshot?.artifact_type !== 'chat.message' || typeof d.chat !== 'string' || e.item_id == null) return null;
  return `/cases/${encodeURIComponent(cid)}/conversations/${e.item_id}:${encodeURIComponent(d.chat)}?around=${e.target_id}`;
}

function Verification({ e }: { e: KeyEvidence }) {
  const c = e.current;
  if (!c) return null;
  if (!c.exists) return <Badge size="sm" tone="alert" variant="soft" icon={<ShieldAlert size={12} aria-hidden />} title={c.note || 'No longer in the case — the snapshot is kept'}>Missing</Badge>;
  if (c.sha256_matches === false) return <Badge size="sm" tone="warn" variant="soft" icon={<ShieldAlert size={12} aria-hidden />} title={c.note || 'SHA-256 differs from the snapshot'}>Hash changed</Badge>;
  if (c.sha256_matches === true) return <Badge size="sm" tone="success" variant="soft" icon={<ShieldCheck size={12} aria-hidden />} title="SHA-256 matches the value recorded when it was starred">Verified</Badge>;
  return <Badge size="sm" tone="neutral" variant="soft" icon={<ShieldQuestion size={12} aria-hidden />} title="No hash to compare">No hash</Badge>;
}

// ------------------------------------------------------------------ inline note
function NoteEditor({ cid, e, ro }: { cid: string; e: KeyEvidence; ro: boolean }) {
  const qc = useQueryClient();
  const [edit, setEdit] = useState(false);
  const [v, setV] = useState(e.note || '');
  useEffect(() => { if (!edit) setV(e.note || ''); }, [e.note, edit]);
  const save = useMutation({
    mutationFn: (note: string) => keApi.update(cid, e.id, { note }),
    onSuccess: () => { setEdit(false); qc.invalidateQueries({ queryKey: qk.sub(cid, 'key-evidence') }); },
    onError: (err) => toast('error', 'Could not save the note', (err as Error).message),
  });
  if (!edit) {
    return (
      <div className="kep-note">
        {e.note ? <p className="kep-note__text">{e.note}</p> : <span className="kep-faint">No note</span>}
        {!ro && <Button size="sm" variant="ghost" leadingIcon={<Pencil size={13} />} onClick={() => setEdit(true)} aria-label={`Edit note of ${ref(e)}`}>{e.note ? 'Edit' : 'Add note'}</Button>}
      </div>
    );
  }
  const commit = () => { if ((v.trim() || '') !== (e.note || '')) save.mutate(v); else setEdit(false); };
  return (
    <div className="kep-note kep-note--edit">
      <TextArea autoFocus rows={3} value={v} aria-label={`Note for ${ref(e)}`} placeholder="Why this matters — the note is printed with the entry in every export"
        onChange={(ev) => setV(ev.target.value)}
        onKeyDown={(ev) => { if (ev.key === 'Escape') { ev.preventDefault(); setV(e.note || ''); setEdit(false); } if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); commit(); } }} />
      <div className="kep-note__actions">
        <span className="kep-faint">Ctrl+Enter to save · Esc to cancel · the change is audited</span>
        <Button size="sm" variant="ghost" onClick={() => { setV(e.note || ''); setEdit(false); }}>Cancel</Button>
        <Button size="sm" variant="primary" loading={save.isPending} onClick={commit}>Save note</Button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ export dialog
function ExportDialog({ cid, open, onClose, selected, filters, total }: {
  cid: string; open: boolean; onClose: () => void; selected: number[]; filters: KeListQuery; total: number;
}) {
  const cs = useCaseDetail(cid).data;
  const caseTz = useCaseTz();
  const [fmt, setFmt] = useState<KeExportFormat>('zip');
  const [scope, setScope] = useState<'selected' | 'filtered'>(selected.length ? 'selected' : 'filtered');
  const [natives, setNatives] = useState(true);
  const [tz, setTz] = useState(caseTz || 'UTC');
  useEffect(() => { if (open) { setScope(selected.length ? 'selected' : 'filtered'); setTz(caseTz || 'UTC'); } }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = useMutation({
    mutationFn: () => keApi.export(cid, {
      format: fmt, timezone: tz || null, include_natives: fmt === 'zip' ? natives : undefined,
      ...(scope === 'selected' && selected.length ? { ids: selected } : { filters: { ...filters } }),
    }),
    onSuccess: async (r) => {
      onClose();
      toast('info', `Key evidence exported (${fmtNum(r.entries ?? 0)} ${r.entries === 1 ? 'entry' : 'entries'})`,
        `${r.file} · ${fmtBytes(r.bytes ?? 0)} · SHA-256 ${s(r.sha256).slice(0, 16)}… recorded in the audit log`);
      if (r.file) await saveCaseExport(cid, cs?.path, r.file, r.sha256, r.bytes);
    },
    onError: (e) => toast('error', 'Export failed', (e as Error).message),
  });
  const FMTS: { id: KeExportFormat; label: string; icon: JSX.Element; desc: string }[] = [
    { id: 'zip', label: 'Package (ZIP)', icon: <FileArchive size={14} />, desc: 'A folder per entry (001_…) with the native file or the rendered record, the source database once, manifest CSV/JSON with SHA-256 and MD5 of every file, and the HTML document.' },
    { id: 'docx', label: 'Word', icon: <FileText size={14} />, desc: 'Key evidence document: one entry per star with identifiers, hashes, times, note, thumbnail / message, and the certificate text.' },
    { id: 'pdf', label: 'PDF', icon: <FileText size={14} />, desc: 'The same document as PDF.' },
    { id: 'html', label: 'HTML', icon: <FileText size={14} />, desc: 'The same document as a single HTML file.' },
    { id: 'xlsx', label: 'Excel', icon: <FileSpreadsheet size={14} />, desc: 'One row per entry, with a source & integrity sheet.' },
  ];
  const n = scope === 'selected' && selected.length ? selected.length : total;
  return (
    <Dialog open={open} onClose={onClose} size="md" title="Export key evidence"
      description="The file is written to the case's exports folder; its SHA-256 is recorded in the audit log."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" leadingIcon={<FileDown size={15} />} loading={run.isPending} disabled={!n} onClick={() => run.mutate()}>Export {fmtNum(n)} {n === 1 ? 'entry' : 'entries'}</Button></>}>
      <div className="kep-export">
        <div role="radiogroup" aria-label="Format" className="kep-export__fmts">
          {FMTS.map((f) => (
            <button key={f.id} type="button" role="radio" aria-checked={fmt === f.id} className={`kep-fmt${fmt === f.id ? ' is-on' : ''}`} onClick={() => setFmt(f.id)}>
              <span className="kep-fmt__head">{f.icon}{f.label}</span>
              <span className="kep-fmt__desc">{f.desc}</span>
            </button>
          ))}
        </div>
        <Field label="Entries">
          <div className="kep-row">
            <Chip size="sm" tone="outline" selected={scope === 'selected'} disabled={!selected.length} onClick={() => setScope('selected')}>Selected ({fmtNum(selected.length)})</Chip>
            <Chip size="sm" tone="outline" selected={scope === 'filtered'} onClick={() => setScope('filtered')}>All shown by the filters ({fmtNum(total)})</Chip>
          </div>
        </Field>
        {fmt === 'zip' && <Checkbox checked={natives} onChange={setNatives} label="Include native files (starred items, and the source item of starred records once)" />}
        {fmt !== 'xlsx' && fmt !== 'zip' && <p className="kep-faint">The certificate section prints your agency's wording from Tools › Court workflow › Legal wording (“Key evidence certificate”), or a marked placeholder until it is entered.</p>}
        <Field label="Time zone of the document" hint="IANA name (Asia/Kolkata) or a fixed offset (+05:30). Manifest times are always UTC.">
          <TextInput value={tz} onChange={(e) => setTz(e.target.value)} aria-label="Time zone" />
        </Field>
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------ one row
function Row({ cid, e, ro, sel, onSel, canRank, first, last, onMove, onRemove, onPromote, drag }: {
  cid: string; e: KeyEvidence; ro: boolean; sel: boolean; onSel: (v: boolean) => void; canRank: boolean; first: boolean; last: boolean;
  onMove: (dir: -1 | 1) => void; onRemove: () => void; onPromote: () => void;
  drag: { onDragStart: (ev: DragEvent) => void; onDragOver: (ev: DragEvent) => void; onDrop: (ev: DragEvent) => void; onDragEnd: () => void; over: boolean };
}) {
  const nav = useNavigate();
  const sn = e.snapshot || {};
  const d = dataOf(e);
  const isPic = e.kind === 'item' && (s(sn.category) === 'Pictures' || /^image\//.test(s(sn.mime)));
  const text = typeof d.text === 'string' ? d.text : typeof d.body === 'string' ? d.body : null;
  const sender = s(d.sender || d.from || d.author);
  const rcpt0 = s(d.recipient || d.to);
  const rcpt = rcpt0 && rcpt0 !== sender ? rcpt0 : '';
  const chat = [s(d.app), d.chat ? `chat “${s(d.chat)}”` : ''].filter(Boolean).join(' · ');
  const time = e.kind === 'artifact' ? s(sn.artifact_ts) : s(sn.doc_time || sn.mtime);
  const href = chatHref(cid, e);
  return (
    <li className={`kep-item${drag.over ? ' is-over' : ''}${sel ? ' is-sel' : ''}`} onDragOver={drag.onDragOver} onDrop={drag.onDrop}>
      <div className="kep-rank">
        {canRank && !ro && <span className="kep-grip" draggable onDragStart={drag.onDragStart} onDragEnd={drag.onDragEnd} title="Drag to change the rank" aria-hidden><GripVertical size={16} /></span>}
        <span className="kep-rank__no ui-tnum" title="Rank — 1 is the most important">{e.rank}</span>
        {canRank && !ro && <span className="kep-rank__btns">
          <IconButton size="sm" variant="ghost" icon={<ArrowUp size={14} />} label={`Move ${ref(e)} up`} disabled={first} onClick={() => onMove(-1)} />
          <IconButton size="sm" variant="ghost" icon={<ArrowDown size={14} />} label={`Move ${ref(e)} down`} disabled={last} onClick={() => onMove(1)} />
        </span>}
      </div>
      <Card padding="sm" className="kep-card" variant="raised">
        <div className="kep-card__head">
          <Checkbox checked={sel} onChange={onSel} aria-label={`Select ${ref(e)}`} />
          <Star size={15} className="kep-star" fill="currentColor" aria-hidden />
          <span className="kep-ref ui-mono">{ref(e)}</span>
          <Badge size="sm" tone={e.kind === 'item' ? 'info' : 'lavender'} variant="soft" caps={false}>{e.kind === 'item' ? s(sn.category) || 'Item' : s(sn.artifact_type) || 'Record'}</Badge>
          <span className="kep-title" title={label(e)}>{label(e)}</span>
          <Verification e={e} />
        </div>
        <div className="kep-body">
          {isPic && e.current?.exists && <img className="kep-thumb" src={api.thumbUrl(cid, e.target_id)} alt={`Thumbnail of ${label(e)}`} loading="lazy" onError={(ev) => { (ev.target as HTMLImageElement).style.display = 'none'; }} />}
          <div className="kep-meta">
            {text != null && (
              <blockquote className="kep-msg">
                <div className="kep-msg__head"><MessageSquare size={12} aria-hidden /> <b>{sender || '—'}</b>{rcpt && <> → {rcpt}</>}<span className="kep-faint">{chat ? ` · ${chat}` : ''} · {fmtDate(time)}</span></div>
                <p>{text}</p>
              </blockquote>
            )}
            <dl className="kep-kv">
              <dt>{e.kind === 'item' ? 'Path' : 'Source'}</dt><dd className="ui-mono" title={s(sn.vpath)}>{s(sn.vpath) || '—'}</dd>
              {e.kind === 'artifact' && <><dt>Locator</dt><dd className="ui-mono">{s(sn.locator) || '—'}</dd></>}
              <dt>{e.kind === 'item' ? 'Date' : 'Record time'}</dt><dd className="ui-tnum">{fmtDate(time)}</dd>
              <dt>Evidence</dt><dd>{s(sn.evidence) || '—'}{sn.custodian ? <span className="kep-faint"> · {s(sn.custodian)}</span> : null}</dd>
              <dt>{e.kind === 'item' ? 'SHA-256' : 'Source SHA-256'}</dt><dd className="ui-mono kep-hash" title={s(sn.sha256)}>{s(sn.sha256) || '—'}</dd>
              {sn.md5 ? <><dt>MD5</dt><dd className="ui-mono kep-hash">{s(sn.md5)}</dd></> : null}
              {e.kind === 'item' && sn.size != null ? <><dt>Size</dt><dd className="ui-tnum">{fmtBytes(Number(sn.size))}</dd></> : null}
              <dt>Starred</dt><dd>{e.by_user || '—'} <span className="kep-faint">· {fmtDate(e.at)}</span></dd>
            </dl>
            <NoteEditor cid={cid} e={e} ro={ro} />
          </div>
        </div>
        <div className="kep-actions">
          {e.kind === 'item' ? <>
            <Button size="sm" variant="ghost" leadingIcon={<ExternalLink size={13} />} disabled={!e.current?.exists} onClick={() => openItemWindow(cid, e.target_id, label(e))}>Open item</Button>
            <Button size="sm" variant="ghost" leadingIcon={<Search size={13} />} disabled={!e.current?.exists} onClick={() => nav(analyseHref(cid, { filters: { ids: [e.target_id] }, item: e.target_id }))}>Show in Analyse</Button>
          </> : <>
            {href && <Button size="sm" variant="ghost" leadingIcon={<MessageSquare size={13} />} disabled={!e.current?.exists} onClick={() => nav(href)}>Open message in context</Button>}
            <Button size="sm" variant="ghost" leadingIcon={<ExternalLink size={13} />} disabled={e.item_id == null} onClick={() => e.item_id != null && openItemWindow(cid, e.item_id, s(sn.name))}>Open source item</Button>
          </>}
          <Button size="sm" variant="ghost" leadingIcon={<Bookmark size={13} />} disabled={ro || !e.current?.exists} onClick={onPromote} title="Create a finding (significance Key) from this entry; the note becomes the finding's comment">Promote to finding</Button>
          {!ro && <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={13} />} onClick={onRemove} aria-label={`Remove ${ref(e)} from key evidence`}>Remove</Button>}
        </div>
      </Card>
    </li>
  );
}

// ------------------------------------------------------------------ page
export function KeyEvidencePage() {
  const cid = useCaseId();
  useTzDisplay();
  const nav = useNavigate();
  const qc = useQueryClient();
  const ro = !!useCaseDetail(cid).data?.read_only;
  const [sp, setSp] = useSearchParams();
  const g = (k: string) => sp.get(k) || undefined;
  const filters: KeListQuery = { kind: g('kind') as KeKind | undefined, type: g('type'), evidence_id: g('ev'), custodian: g('cust'), date_from: g('from'), date_to: g('to'), q: g('q') };
  const sort = (g('sort') as KeSort) || 'rank';
  const page = Number(g('page') || 1);
  const setF = (k: string, v?: string) => setSp((p) => { const n = new URLSearchParams(p); if (v) n.set(k, v); else n.delete(k); if (k !== 'page') n.delete('page'); return n; }, { replace: true });
  const [qText, setQText] = useState(filters.q || '');
  useEffect(() => { const t = setTimeout(() => { if ((qText || undefined) !== filters.q) setF('q', qText.trim() || undefined); }, 300); return () => clearTimeout(t); }, [qText]); // eslint-disable-line react-hooks/exhaustive-deps
  const key = qk.sub(cid, 'key-evidence', 'list', { ...filters, sort, page });
  const { data, isLoading, error } = useQuery({ queryKey: key, queryFn: () => keApi.list(cid, { ...filters, sort, page, page_size: PAGE }), placeholderData: (p) => p });
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [exportOpen, setExportOpen] = useState(false);
  const [confirmRm, setConfirmRm] = useState<number[] | null>(null);
  const [dragId, setDragId] = useState<number | null>(null);
  const [overId, setOverId] = useState<number | null>(null);
  const [menuAnchor, setMenuAnchor] = useState<HTMLButtonElement | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const items = data?.items ?? [];
  const facets = data?.facets;
  const active = Object.values(filters).some(Boolean);
  const canRank = sort === 'rank';
  const refresh = () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && (q.queryKey[2] === 'key-evidence' || q.queryKey[2] === 'ke-status') });
  const selIds = useMemo(() => items.filter((e) => sel.has(e.id)).map((e) => e.id), [items, sel]);
  const listRef = useRef<HTMLOListElement>(null);

  const move = useMutation({
    mutationFn: ({ id, rank }: { id: number; rank: number }) => keApi.update(cid, id, { rank }),
    onSuccess: refresh,
    onError: (e) => toast('error', 'Could not change the rank', (e as Error).message),
  });
  const remove = useMutation({
    mutationFn: (ids: number[]) => keApi.removeIds(cid, ids),
    onSuccess: (r) => { setConfirmRm(null); setSel(new Set()); refresh(); toast('info', `Removed ${fmtNum(r.removed)} from key evidence`, 'Recorded in the audit log with the snapshot of each entry.'); },
    onError: (e) => toast('error', 'Could not remove', (e as Error).message),
  });
  const promote = useMutation({
    mutationFn: (e: KeyEvidence) => req<{ id: number }>('POST', `${cpath(cid)}/findings`, {
      target: e.kind === 'item' ? { kind: 'item', item_id: e.target_id } : { kind: 'artifact', artifact_id: e.target_id },
      significance: 'key', comment: e.note || undefined,
    }),
    onSuccess: (f) => {
      qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid && String(q.queryKey[2]).startsWith('finding') });
      toast('success', `Finding #${f.id} created`, 'Significance Key; the note became its comment.', [{ label: 'Open finding', onClick: () => nav(`/cases/${encodeURIComponent(cid)}/findings?finding=${f.id}`) }]);
    },
    onError: (e) => toast('error', 'Could not create the finding', (e as Error).message),
  });

  const dragFor = (e: KeyEvidence) => ({
    over: overId === e.id && dragId !== e.id,
    onDragStart: (ev: DragEvent) => { setDragId(e.id); ev.dataTransfer.effectAllowed = 'move'; ev.dataTransfer.setData('text/plain', String(e.id)); },
    onDragOver: (ev: DragEvent) => { if (dragId == null) return; ev.preventDefault(); if (overId !== e.id) setOverId(e.id); },
    onDrop: (ev: DragEvent) => { ev.preventDefault(); if (dragId != null && dragId !== e.id && e.rank != null) move.mutate({ id: dragId, rank: e.rank }); setDragId(null); setOverId(null); },
    onDragEnd: () => { setDragId(null); setOverId(null); },
  });

  const typeOpts = facets?.type ?? [];
  const toggleSel = (id: number, v: boolean) => setSel((p) => { const n = new Set(p); if (v) n.add(id); else n.delete(id); return n; });
  const allSel = items.length > 0 && items.every((e) => sel.has(e.id));

  return (
    <Page className="kep-page">
      <PageHead title={<span className="kep-h"><Star size={20} className="kep-star" fill="currentColor" aria-hidden /> Key evidence</span>}
        subtitle="Items and records you starred, in your order of importance. Each entry keeps a snapshot (path, hashes, times) taken when it was starred and shows whether the case still matches. Your selection — not evidence in itself."
        badge={<>{data ? <Badge tone="neutral" variant="soft" size="sm">{fmtNum(data.all ?? data.total)} starred</Badge> : null}{ro && <Badge tone="info" variant="soft" size="sm" icon={<Lock size={12} aria-hidden />}>Read-only case</Badge>}</>}
        actions={<>
          <Button ref={setMenuAnchor} variant="secondary" leadingIcon={<FileDown size={15} />} onClick={() => setMenuOpen((o) => !o)} aria-haspopup="menu" aria-expanded={menuOpen} disabled={!data?.total}>Export</Button>
          <Menu open={menuOpen} onClose={() => setMenuOpen(false)} anchor={menuAnchor} placement="bottom-end" aria-label="Export key evidence" items={[
            { id: 'dlg', label: 'Export…', icon: <FileArchive size={14} />, description: 'Package ZIP (natives + manifest), Word, PDF, HTML or Excel', onSelect: () => setExportOpen(true) },
            { id: 'dx', label: 'Export data…', icon: <FolderDown size={14} />, description: 'Copy the starred items out: original folders or by category, with a manifest', onSelect: () => nav(dataExportHref(cid, { key_evidence: true }, 'Key evidence')) },
            { type: 'separator' },
            { type: 'label', label: 'To add key evidence to the court report, tick “Include key evidence annex” in Reports.' },
          ]} />
          <Button variant="primary" leadingIcon={<FileArchive size={15} />} onClick={() => setExportOpen(true)} disabled={!data?.total}>Key evidence package</Button>
        </>} />
      <div className="kep-layout">
        <aside className="kep-side" aria-label="Filters">
          <Card padding="md" className="kep-filter">
            <label className="kep-search">
              <Search size={14} aria-hidden />
              <input value={qText} onChange={(e) => setQText(e.target.value)} placeholder="Name, path, note, hash…" aria-label="Search key evidence" />
              {qText && <button type="button" onClick={() => setQText('')} aria-label="Clear search"><X size={13} /></button>}
            </label>
            <div className="ui-micro kep-faint">Kind</div>
            <div className="kep-chips">
              {(['item', 'artifact'] as KeKind[]).map((k) => (
                <Chip key={k} size="sm" tone="outline" selected={filters.kind === k} onClick={() => setF('kind', filters.kind === k ? undefined : k)}>
                  {k === 'item' ? 'Items' : 'Records'} <span className="ui-tnum kep-count">{facets?.kind?.[k] ?? 0}</span>
                </Chip>
              ))}
            </div>
            <div className="ui-micro kep-faint">Type</div>
            <div className="kep-chips">
              {typeOpts.map((t) => <Chip key={`${t.kind}:${t.value}`} size="sm" tone={t.kind === 'item' ? 'cyan' : 'lavender'} selected={filters.type === t.value} onClick={() => setF('type', filters.type === t.value ? undefined : t.value)}>{t.value} <span className="ui-tnum kep-count">{t.count}</span></Chip>)}
              {facets && !typeOpts.length && <span className="kep-faint">—</span>}
            </div>
            <div className="ui-micro kep-faint">Evidence</div>
            <div className="kep-chips">
              {(facets?.evidence ?? []).map((v) => <Chip key={v.id} size="sm" tone="outline" selected={String(filters.evidence_id) === String(v.id)} onClick={() => setF('ev', String(filters.evidence_id) === String(v.id) ? undefined : String(v.id))}>#{v.id} {v.label} <span className="ui-tnum kep-count">{v.count}</span></Chip>)}
            </div>
            <div className="ui-micro kep-faint">Custodian</div>
            <div className="kep-chips">
              {(facets?.custodian ?? []).map((v) => <Chip key={v.value} size="sm" tone="outline" selected={filters.custodian === v.value} onClick={() => setF('cust', filters.custodian === v.value ? undefined : v.value)}>{v.value} <span className="ui-tnum kep-count">{v.count}</span></Chip>)}
            </div>
            <div className="ui-micro kep-faint">Date (document / record time, UTC)</div>
            <div className="kep-dates">
              <TextInput type="date" value={filters.date_from || ''} onChange={(e) => setF('from', e.target.value || undefined)} aria-label="From date" />
              <TextInput type="date" value={filters.date_to || ''} onChange={(e) => setF('to', e.target.value || undefined)} aria-label="To date" />
            </div>
            {active && <Button size="sm" variant="ghost" onClick={() => { setQText(''); setSp(sort !== 'rank' ? { sort } : {}, { replace: true }); }}>Clear filters</Button>}
          </Card>
        </aside>
        <section className="kep-main" aria-label="Key evidence">
          <div className="kep-toolbar">
            <Checkbox checked={allSel} indeterminate={!allSel && selIds.length > 0} onChange={(v) => setSel(v ? new Set(items.map((e) => e.id)) : new Set())} label={selIds.length ? `${fmtNum(selIds.length)} selected` : 'Select all'} />
            {selIds.length > 0 && <>
              <Button size="sm" variant="secondary" leadingIcon={<FileDown size={13} />} onClick={() => setExportOpen(true)}>Export selected</Button>
              {!ro && <Button size="sm" variant="ghost" leadingIcon={<Trash2 size={13} />} onClick={() => setConfirmRm(selIds)}>Remove selected</Button>}
            </>}
            <span className="kep-sort">
              <span className="kep-faint">Order</span>
              {SORTS.map((o) => <Chip key={o.id} size="sm" tone="outline" selected={sort === o.id} onClick={() => setF('sort', o.id === 'rank' ? undefined : o.id)}>{o.label}</Chip>)}
            </span>
          </div>
          {!canRank && items.length > 0 && <p className="kep-faint kep-hint">Ranking (drag, ↑/↓) is available when ordered by rank.</p>}
          {error ? <EmptyState title="Could not load key evidence" description={(error as Error).message} /> : isLoading ? (
            <SkeletonGroup>{[1, 2, 3].map((i) => <Skeleton key={i} variant="rect" height={140} />)}</SkeletonGroup>
          ) : !items.length ? (
            <Card padding="lg"><EmptyState icon={<Star />} title={active ? 'No key evidence matches these filters' : 'No key evidence yet'}
              description={active ? 'Clear a filter to see more.' : 'Click the star beside the Tag control on any item, picture, chat message or record — or “Star all results” in Analyse — to collect it here.'}
              actions={!active ? <Button variant="primary" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/analyse`)}>Go to Analyse</Button> : undefined} /></Card>
          ) : (
            <ol className="kep-list" ref={listRef}>
              {items.map((e, i) => (
                <Row key={e.id} cid={cid} e={e} ro={ro} sel={sel.has(e.id)} onSel={(v) => toggleSel(e.id, v)} canRank={canRank}
                  first={i === 0 && page === 1} last={i === items.length - 1 && page * PAGE >= (data?.total ?? 0)}
                  onMove={(dir) => {
                    const nb = items[i + dir];
                    const rank = nb?.rank ?? ((e.rank ?? 1) + dir);
                    if (rank >= 1) move.mutate({ id: e.id, rank });
                  }}
                  onRemove={() => setConfirmRm([e.id])} onPromote={() => promote.mutate(e)} drag={dragFor(e)} />
              ))}
            </ol>
          )}
          {(data?.total ?? 0) > PAGE && <Pager page={page} pageSize={PAGE} total={data?.total ?? 0} onPage={(p) => setF('page', String(p))} />}
        </section>
      </div>
      <ExportDialog cid={cid} open={exportOpen} onClose={() => setExportOpen(false)} selected={selIds} filters={filters} total={data?.total ?? 0} />
      <Dialog open={!!confirmRm} onClose={() => setConfirmRm(null)} size="sm"
        title={confirmRm && confirmRm.length > 1 ? `Remove ${fmtNum(confirmRm.length)} entries from key evidence?` : 'Remove from key evidence?'}
        description="The star, rank and note are removed. The removal is recorded in the audit log with the snapshot of each entry; the item or record itself is not changed."
        footer={<><Button variant="ghost" onClick={() => setConfirmRm(null)}>Cancel</Button><Button variant="danger" loading={remove.isPending} onClick={() => confirmRm && remove.mutate(confirmRm)}>Remove</Button></>} />
    </Page>
  );
}

export default KeyEvidencePage;
