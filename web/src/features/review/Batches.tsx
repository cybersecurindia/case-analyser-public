import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Layers, Plus } from 'lucide-react';
import { Badge, Button, Card, Checkbox, Dialog, EmptyState, MenuButton, PillSelect, ProgressLine, Skeleton, useToast } from '../../ui';
import { api } from '../../api/client';
import type { SearchFilters } from '../../api/types';
import { qk, useExaminerName } from '../../lib/hooks';
import { fmtDate, fmtNum } from '../../lib/format';
import { STATUS_LABEL, errText, pct, rapi } from './api';
import type { Batch, BatchCreate, BatchSource, BatchStatus } from './api';

const TONE: Record<BatchStatus, 'neutral' | 'lavender' | 'success'> = { not_started: 'neutral', in_progress: 'lavender', completed: 'success' };

export function BatchesTab({ cid, openNew, presetQ, presetF, onCloseNew, onReview }: {
  cid: string; openNew: boolean; presetQ: string; presetF: string; onCloseNew: () => void; onReview: (batchId: number) => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const me = useExaminerName();
  const q = useQuery({ queryKey: qk.sub(cid, 'review', 'batches'), queryFn: () => rapi.batches(cid), enabled: !!cid });
  const [creating, setCreating] = useState(openNew);
  const [filter, setFilter] = useState<'all' | 'mine' | 'open'>('all');
  const [reassign, setReassign] = useState<Batch | null>(null);
  useEffect(() => { if (openNew) setCreating(true); }, [openNew]);
  const refresh = () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'review') });
  const run = async (fn: () => Promise<unknown>, fail: string) => {
    try { await fn(); refresh(); } catch (e) { toast.show({ title: fail, description: errText(e), tone: 'alert' }); }
  };
  const start = async (b: Batch) => {
    if (b.status === 'completed') { onReview(b.id); return; }
    const who = me || b.reviewer || '';
    if (!who) { toast.show({ title: 'Set your examiner name first', description: 'The reviewer name is recorded with every coding decision.', tone: 'warn' }); return; }
    try { await rapi.checkout(cid, b.id, who); refresh(); onReview(b.id); } catch (e) {
      toast.show({ title: 'Batch is not available', description: errText(e), tone: 'warn', action: { label: 'Open read-only', onClick: () => onReview(b.id) } });
    }
  };
  const rows = useMemo(() => (q.data || []).filter((b) => filter === 'all' || (filter === 'mine' ? b.reviewer === me || b.checked_out_by === me : b.status !== 'completed')), [q.data, filter, me]);
  const closeNew = () => { setCreating(false); onCloseNew(); };

  return (
    <div className="rv-stack">
      <div className="rv-row">
        <PillSelect label="Show" size="sm" value={filter} onChange={setFilter} options={[{ value: 'all', label: 'All batches' }, { value: 'open', label: 'Open batches' }, { value: 'mine', label: 'My batches' }]} />
        <span className="rv-muted rv-small" style={{ flex: 1 }}>{q.data ? `${rows.length} of ${q.data.length} batches` : ''}</span>
        <Button variant="primary" size="sm" leadingIcon={<Plus size={14} aria-hidden="true" />} onClick={() => setCreating(true)}>New batches</Button>
      </div>
      {q.isError ? <EmptyState variant="card" title="Batches unavailable" description={errText(q.error)} />
        : !q.data ? <Skeleton variant="card" height={260} />
        : !q.data.length ? (
          <EmptyState variant="card" icon={<Layers size={22} aria-hidden="true" />} title="No batches yet"
            description="A batch is a fixed set of documents assigned to one reviewer. Families can be kept together and exact duplicates left out."
            actions={<Button variant="primary" onClick={() => setCreating(true)}>New batches</Button>} />
        ) : (
          <Card padding="sm">
            <table className="rv-table rv-table--rows">
              <thead><tr><th>Batch</th><th>Reviewer</th><th>Status</th><th style={{ width: '26%' }}>Progress</th><th>Last activity</th><th aria-label="Actions" /></tr></thead>
              <tbody>
                {rows.map((b) => (
                  <tr key={b.id} onDoubleClick={() => start(b)}>
                    <td><button type="button" className="rv-link" onClick={() => start(b)}>{b.name}</button><div className="rv-muted rv-small">{fmtNum(b.total)} documents</div></td>
                    <td>{b.reviewer || <span className="rv-muted">Unassigned</span>}{b.checked_out_by && <div className="rv-muted rv-small">Checked out by {b.checked_out_by}</div>}</td>
                    <td><Badge tone={TONE[b.status]} variant="soft" shape="pill">{STATUS_LABEL[b.status]}</Badge></td>
                    <td><ProgressLine value={b.reviewed} max={Math.max(1, b.total)} valueText={`${fmtNum(b.reviewed)} / ${fmtNum(b.total)} · ${pct(b.reviewed, b.total)}%`} tone="lime" thickness={6} aria-label={`${b.name} progress`} /></td>
                    <td className="rv-muted">{b.last_activity ? fmtDate(b.last_activity) : '—'}</td>
                    <td className="rv-actions">
                      <Button size="sm" variant={b.status === 'completed' ? 'ghost' : 'secondary'} onClick={() => start(b)}>{b.status === 'completed' ? 'Open' : b.status === 'in_progress' ? 'Continue' : 'Start review'}</Button>
                      <MenuButton label={`More actions for ${b.name}`} items={[
                        { id: 'assign', label: 'Assign reviewer…', onSelect: () => setReassign(b) },
                        ...(b.checked_out_by ? [{ id: 'in', label: 'Check in', onSelect: () => run(() => rapi.checkin(cid, b.id), 'Could not check in') }] : []),
                        ...(b.status !== 'completed' ? [{ id: 'done', label: 'Mark completed', onSelect: () => run(() => rapi.checkin(cid, b.id, true, true), 'Could not complete the batch') }]
                          : [{ id: 'reopen', label: 'Re-open', onSelect: () => run(() => rapi.updateBatch(cid, b.id, { status: 'in_progress' }), 'Could not re-open') }]),
                        { id: 'del', label: 'Delete batch (coding is kept)', danger: true, onSelect: () => { if (window.confirm(`Delete ${b.name}? Coding decisions and their history are kept.`)) run(() => rapi.deleteBatch(cid, b.id), 'Could not delete'); } },
                      ] as never} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        )}
      {creating && <NewBatchDialog cid={cid} presetQ={presetQ} presetF={presetF} onClose={closeNew} onDone={() => { closeNew(); refresh(); }} />}
      {reassign && <AssignDialog batch={reassign} onClose={() => setReassign(null)} onSave={(name) => { const b = reassign; setReassign(null); run(() => rapi.updateBatch(cid, b.id, { reviewer: name || null }), 'Could not assign'); }} />}
    </div>
  );
}

function AssignDialog({ batch, onClose, onSave }: { batch: Batch; onClose: () => void; onSave: (name: string) => void }) {
  const [name, setName] = useState(batch.reviewer || '');
  return (
    <Dialog open onClose={onClose} size="sm" title={`Assign ${batch.name}`} footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" onClick={() => onSave(name.trim())}>Assign</Button></>}>
      <form className="rv-form" onSubmit={(e) => { e.preventDefault(); onSave(name.trim()); }}>
        <label className="rv-label">Reviewer name<input className="rv-input" value={name} onChange={(e) => setName(e.target.value)} autoFocus placeholder="Leave empty to unassign" /></label>
      </form>
    </Dialog>
  );
}

type SrcType = 'search' | 'saved_search' | 'tag' | 'folder';

export function useSources(cid: string) {
  const saved = useQuery({ queryKey: qk.sub(cid, 'saved-searches'), queryFn: () => api.savedSearches(cid) });
  const tags = useQuery({ queryKey: qk.sub(cid, 'tags'), queryFn: () => api.tags(cid) });
  const folders = useQuery({ queryKey: qk.sub(cid, 'review', 'folders'), queryFn: () => rapi.findingFolders(cid), retry: false });
  return { saved: saved.data || [], tags: tags.data || [], folders: folders.data || [] };
}

function parseF(raw: string): SearchFilters | undefined {
  if (!raw) return undefined;
  try { const v = JSON.parse(raw); return v && typeof v === 'object' ? v : undefined; } catch { return undefined; }
}

function NewBatchDialog({ cid, presetQ, presetF, onClose, onDone }: { cid: string; presetQ: string; presetF: string; onClose: () => void; onDone: () => void }) {
  const toast = useToast();
  const src = useSources(cid);
  const filters = useMemo(() => parseF(presetF), [presetF]);
  const [type, setType] = useState<SrcType>('search');
  const [q, setQ] = useState(presetQ);
  const [sid, setSid] = useState('');
  const [tid, setTid] = useState('');
  const [fid, setFid] = useState('');
  const [size, setSize] = useState(50);
  const [name, setName] = useState('Batch');
  const [reviewer, setReviewer] = useState('');
  const [families, setFamilies] = useState(true);
  const [dedupe, setDedupe] = useState(true);
  const [skipBatched, setSkipBatched] = useState(true);
  const [order, setOrder] = useState<'id' | 'date' | 'thread'>('date');
  const [busy, setBusy] = useState(false);
  const source: BatchSource | null = type === 'search' ? { type, search: { q, filters } }
    : type === 'saved_search' ? (sid ? { type, saved_search_id: Number(sid) } : null)
    : type === 'tag' ? (tid ? { type, tag_id: Number(tid) } : null) : (fid ? { type, folder_id: Number(fid) } : null);
  const submit = async () => {
    if (!source) return;
    setBusy(true);
    const body: BatchCreate = { name: name.trim() || 'Batch', source, size, reviewer: reviewer.trim() || undefined,
      options: { keep_families: families, exclude_duplicates: dedupe, order, exclude_batched: skipBatched } };
    try {
      const r = await rapi.createBatches(cid, body);
      toast.show({ title: `${r.batches.length} batch${r.batches.length === 1 ? '' : 'es'} created`, tone: 'success',
        description: `${fmtNum(r.documents)} documents` + (r.duplicates_excluded ? ` · ${fmtNum(r.duplicates_excluded)} duplicates left out` : '') + (r.already_batched_skipped ? ` · ${fmtNum(r.already_batched_skipped)} already batched` : '') });
      onDone();
    } catch (e) { toast.show({ title: 'No batches created', description: errText(e), tone: 'alert' }); } finally { setBusy(false); }
  };
  const sel = (value: string, set: (v: string) => void, opts: { id: number; name: string }[], label: string) => (
    <select className="rv-input" value={value} onChange={(e) => set(e.target.value)} aria-label={label}>
      <option value="">{opts.length ? `Choose ${label.toLowerCase()}…` : `No ${label.toLowerCase()}s in this case`}</option>
      {opts.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
    </select>
  );
  return (
    <Dialog open onClose={onClose} title="New review batches" size="md" description="Documents are split into batches in the chosen order. Folders, archives and mail stores are never batched."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!source || size < 1} onClick={submit}>Create batches</Button></>}>
      <div className="rv-form">
        <div className="rv-label">Documents from
          <PillSelect label="Source" value={type} onChange={setType} options={[{ value: 'search', label: filters ? 'Current search' : 'Search query' }, { value: 'saved_search', label: 'Saved search' }, { value: 'tag', label: 'Tag' }, { value: 'folder', label: 'Findings folder' }]} />
        </div>
        {type === 'search' && <label className="rv-label">Query{filters ? ' (filters of the current search are applied)' : ' (empty = every document)'}
          <input className="rv-input" value={q} onChange={(e) => setQ(e.target.value)} placeholder='e.g. invoice OR "bank transfer"  ·  cat:Email  ·  custodian:"Ravi Mehta"' /></label>}
        {type === 'saved_search' && sel(sid, setSid, src.saved, 'Saved search')}
        {type === 'tag' && sel(tid, setTid, src.tags, 'Tag')}
        {type === 'folder' && sel(fid, setFid, src.folders, 'Findings folder')}
        <div className="rv-formrow">
          <label className="rv-label">Batch size<input className="rv-input" type="number" min={1} max={5000} value={size} onChange={(e) => setSize(Number(e.target.value))} /></label>
          <label className="rv-label">Name prefix<input className="rv-input" value={name} onChange={(e) => setName(e.target.value)} /></label>
          <label className="rv-label">Assign to<input className="rv-input" value={reviewer} onChange={(e) => setReviewer(e.target.value)} placeholder="Reviewer name (optional)" /></label>
        </div>
        <div className="rv-label">Order
          <PillSelect label="Order" value={order} onChange={setOrder} options={[{ value: 'date', label: 'Document date' }, { value: 'thread', label: 'E-mail thread, then date' }, { value: 'id', label: 'Processing order' }]} />
        </div>
        <Checkbox checked={families} onChange={setFamilies} label="Keep families together (an e-mail and its attachments stay in one batch)" />
        <Checkbox checked={dedupe} onChange={setDedupe} label="Leave out exact duplicates (only the first copy is batched)" />
        <Checkbox checked={skipBatched} onChange={setSkipBatched} label="Skip documents that are already in a batch" />
      </div>
    </Dialog>
  );
}
