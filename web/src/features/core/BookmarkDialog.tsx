// "Add to findings" — BookmarkButton, the dialog, a Ctrl+B shortcut hook and a host for menu-driven opening.
import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { Bookmark, BookmarkPlus, FolderPlus } from 'lucide-react';
import { Button, Chip, Dialog, IconButton, PillTabs, Skeleton } from '../../ui';
import { api } from '../../api/client';
import { displayPath, fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import {
  SIGNIFICANCE, SIGNIFICANCE_LABEL, coreApi, fk, findingsHref, lastFolder, rememberFolder, useInvalidateFindings,
  type FindingTarget, type Significance,
} from './api';
import { ChatBubbles, HashValue, HexBlock, TargetGlyph } from './parts';
import { TextArea, TextInput } from './fields';
import { errMsg, useNotify } from './notify';
import './core.css';

export type BookmarkTarget = FindingTarget;

// ---------------------------------------------------------------- target preview

interface Preview { node: ReactNode; title?: string; loading: boolean }

function useTargetPreview(cid: string, t: BookmarkTarget, enabled: boolean): Preview {
  const itemId = t.kind === 'item' || t.kind === 'excerpt' ? t.item_id : null;
  const item = useQuery({ queryKey: ['case', cid, 'item', itemId], queryFn: () => api.item(cid, itemId!), enabled: enabled && itemId != null, meta: { silent: true } });
  const ex = t.kind === 'excerpt' ? t.excerpt : null;
  const text = useQuery({
    queryKey: ['case', cid, 'item', itemId, 'text', ''],
    queryFn: () => api.text(cid, itemId!),
    enabled: enabled && ex?.type === 'text',
    meta: { silent: true },
  });
  const chat = useQuery({
    queryKey: ['case', cid, 'artifacts', 'chat-of', itemId],
    queryFn: () => api.artifacts(cid, { item_id: itemId!, page_size: 1000, sort: 'ts', dir: 'asc' }),
    enabled: enabled && ex?.type === 'chat',
    meta: { silent: true },
  });
  const entityId = t.kind === 'entity' ? t.entity_id : null;
  const entity = useQuery({ queryKey: ['case', cid, 'entity', entityId], queryFn: () => api.entity(cid, entityId!), enabled: enabled && entityId != null, meta: { silent: true } });

  const d = item.data;
  const source = d ? (
    <div className="fx-prev__src">
      <div className="fx-prev__name">{d.name}</div>
      <div className="fx-prev__path ui-small">{displayPath(d.vpath)}</div>
      <div className="fx-prev__facts ui-small">
        <span className="ui-tnum">{fmtBytes(d.size)}</span>
        {d.custodian && <span>{d.custodian}</span>}
        <span className="ui-tnum">{fmtDate(d.doc_time || d.mtime, { seconds: false })}</span>
        <HashValue label="SHA-256" value={d.sha256} />
      </div>
    </div>
  ) : item.isLoading ? <Skeleton lines={3} /> : null;

  if (t.kind === 'item') {
    return {
      loading: item.isLoading,
      title: d?.email?.subject || d?.name,
      node: (
        <div className="fx-prev__row">
          {d?.has_thumb ? <img className="fx-thumb" src={api.thumbUrl(cid, t.item_id)} alt="" /> : <TargetGlyph category={d?.category} size={44} />}
          {source}
        </div>
      ),
    };
  }
  if (t.kind === 'entity') {
    const e = entity.data?.entity;
    return {
      loading: entity.isLoading,
      title: e?.display || e?.value,
      node: (
        <div className="fx-prev__row">
          <TargetGlyph kind="entity" size={44} />
          <div className="fx-prev__src">
            {e ? <>
              <div className="fx-prev__name">{e.display || e.value}</div>
              <div className="fx-prev__path ui-small">{e.type.toUpperCase()} · value <span className="ui-mono">{e.value}</span></div>
              <div className="fx-prev__facts ui-small"><span className="ui-tnum">{fmtNum(e.items)} items</span><span className="ui-tnum">{fmtNum(e.hits)} hits</span></div>
            </> : <Skeleton lines={2} />}
          </div>
        </div>
      ),
    };
  }
  if (t.kind === 'artifact') {
    return {
      loading: false,
      node: (
        <div className="fx-prev__row">
          <TargetGlyph size={44} />
          <div className="fx-prev__src"><div className="fx-prev__name">Artifact #{t.artifact_id}</div>
            <div className="fx-prev__path ui-small">The record is resolved and hashed by the server when you save.</div></div>
        </div>
      ),
    };
  }
  // excerpt
  let quote: ReactNode = null;
  let title: string | undefined;
  if (ex?.type === 'text') {
    const s = text.data?.text?.slice(ex.start, ex.end);
    title = s ? s.replace(/\s+/g, ' ').trim().slice(0, 80) : undefined;
    quote = text.isLoading ? <Skeleton lines={2} /> : (
      <div className="fx-quote fx-quote--text">
        <blockquote className="fx-quote__text is-clamped">{s || <span className="ui-faint">(text unavailable)</span>}</blockquote>
        <div className="fx-quote__foot"><span className="ui-micro ui-muted">characters {fmtNum(ex.start)}–{fmtNum(ex.end)}</span></div>
      </div>
    );
  } else if (ex?.type === 'chat') {
    const ids = new Set(ex.artifact_ids);
    const msgs = (chat.data?.items || []).filter((a) => ids.has(a.id)).map((a) => ({
      ts: a.ts,
      sender: String((a.data as Record<string, unknown> | null)?.sender ?? a.title?.split(':')[0] ?? 'unknown sender'),
      text: String((a.data as Record<string, unknown> | null)?.text ?? a.title ?? ''),
    }));
    title = msgs[0] ? `${msgs[0].sender}: ${msgs[0].text}`.replace(/\s+/g, ' ').slice(0, 80) : undefined;
    quote = chat.isLoading ? <Skeleton lines={3} /> : (
      <div className="fx-quote fx-quote--chat">
        {msgs.length ? <ChatBubbles lines={msgs} max={6} /> : <div className="ui-small ui-muted">{ex.artifact_ids.length} message(s)</div>}
        <div className="fx-quote__foot"><span className="ui-micro ui-muted">{ex.artifact_ids.length} message{ex.artifact_ids.length === 1 ? '' : 's'}</span></div>
      </div>
    );
  } else if (ex?.type === 'hex' && itemId != null) {
    title = `${d?.name ?? 'Item'} — bytes ${ex.offset}–${ex.offset + ex.length - 1}`;
    quote = (
      <div className="fx-quote fx-quote--hex">
        <HexBlock cid={cid} itemId={itemId} offset={ex.offset} length={ex.length} maxRows={6} />
        <div className="fx-quote__foot"><span className="ui-micro ui-muted">bytes {fmtNum(ex.offset)}–{fmtNum(ex.offset + ex.length - 1)} ({fmtBytes(ex.length)})</span></div>
      </div>
    );
  }
  return {
    loading: item.isLoading || text.isLoading || chat.isLoading,
    title,
    node: (
      <>
        {quote}
        <div className="fx-prev__row fx-prev__row--from">
          <TargetGlyph category={d?.category} size={32} />
          {source}
        </div>
      </>
    ),
  };
}

// ---------------------------------------------------------------- dialog

const NEW = '__new__';
const NONE = '__none__';

export interface BookmarkDialogProps {
  open: boolean;
  onClose: () => void;
  caseId: string;
  target: BookmarkTarget;
  defaultTitle?: string;
  /** Called with the new finding id after a successful save. */
  onSaved?: (findingId: number) => void;
}

export function BookmarkDialog({ open, onClose, caseId, target, defaultTitle, onSaved }: BookmarkDialogProps) {
  const cid = caseId;
  const nav = useNavigate();
  const notify = useNotify();
  const invalidate = useInvalidateFindings(cid);
  const folders = useQuery({ queryKey: fk.folders(cid), queryFn: () => coreApi.folders(cid), enabled: open, meta: { silent: true } });
  const preview = useTargetPreview(cid, target, open);

  const [title, setTitle] = useState(defaultTitle ?? '');
  const [touched, setTouched] = useState(false);
  const [folder, setFolder] = useState<string>(NONE);
  const [newFolder, setNewFolder] = useState('');
  const [sig, setSig] = useState<Significance>('supporting');
  const [comment, setComment] = useState('');
  const titleRef = useRef<HTMLInputElement>(null);
  const newRef = useRef<HTMLInputElement>(null);

  // reset each time it opens
  const key = JSON.stringify(target);
  useEffect(() => {
    if (!open) return;
    setTitle(defaultTitle ?? '');
    setTouched(false);
    setComment('');
    setSig('supporting');
    setNewFolder('');
    const last = lastFolder(cid);
    setFolder(last === undefined || last === null ? NONE : String(last));
  }, [open, key, cid, defaultTitle]);
  // prefill the title from the resolved target unless the examiner already typed one
  useEffect(() => {
    if (open && !touched && !defaultTitle && preview.title) setTitle(preview.title);
  }, [open, touched, defaultTitle, preview.title]);
  // a remembered folder that no longer exists → Unfiled
  useEffect(() => {
    if (folders.data && folder !== NONE && folder !== NEW && !folders.data.some((f) => String(f.id) === folder)) setFolder(NONE);
  }, [folders.data, folder]);
  useEffect(() => { if (folder === NEW) requestAnimationFrame(() => newRef.current?.focus()); }, [folder]);

  const save = useMutation({
    mutationFn: async () => {
      let folderId: number | null = null;
      if (folder === NEW) {
        const name = newFolder.trim();
        if (!name) throw new Error('Enter a name for the new folder.');
        folderId = (await coreApi.createFolder(cid, { name })).id;
      } else if (folder !== NONE) folderId = Number(folder);
      const f = await coreApi.createFinding(cid, {
        title: title.trim() || undefined,
        comment: comment.trim() || undefined,
        significance: sig,
        folder_id: folderId,
        target,
      });
      rememberFolder(cid, folderId);
      return f;
    },
    onSuccess: (f) => {
      invalidate();
      onClose();
      onSaved?.(f.id);
      notify({
        title: 'Added to findings',
        description: `${f.title}${f.links ? ` · ${f.links.length} linked record${f.links.length === 1 ? '' : 's'}` : ''}`,
        tone: 'success',
        action: { label: 'Open in Findings', onClick: () => nav(findingsHref(cid, f.id)) },
      });
    },
    onError: (e) => notify({ title: 'Could not add to findings', description: errMsg(e), tone: 'alert' }),
  });

  const canSave = !save.isPending && !(folder === NEW && !newFolder.trim());
  const flat = useMemo(() => orderFolders(folders.data || []), [folders.data]);

  return (
    <Dialog
      open={open}
      onClose={() => { if (!save.isPending) onClose(); }}
      size="md"
      title={<span className="fx-dlg-title"><BookmarkPlus size={20} strokeWidth={1.8} aria-hidden="true" /> Add to findings</span>}
      description="The examiner's bookmark. Provenance (path, hashes, times) and linked data are captured by the server."
      initialFocus={titleRef}
      footer={
        <>
          <span className="fx-dlg-hint ui-small ui-muted">Ctrl+Enter to save</span>
          <Button variant="secondary" onClick={onClose} disabled={save.isPending}>Cancel</Button>
          <Button variant="primary" leadingIcon={<Bookmark size={15} />} loading={save.isPending} disabled={!canSave} onClick={() => save.mutate()}>
            Save finding
          </Button>
        </>
      }
    >
      <div
        className="fx-dlg"
        onKeyDown={(e) => {
          if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && canSave) { e.preventDefault(); save.mutate(); }
        }}
      >
        <div className="fx-prev" aria-label="Bookmarked content">{preview.node}</div>

        <TextInput
          ref={titleRef}
          label="Title"
          value={title}
          placeholder={preview.title || 'Title (defaults to the item name or excerpt)'}
          onChange={(e) => { setTitle(e.target.value); setTouched(true); }}
          maxLength={300}
        />

        <div className="fx-field">
          <span className="fx-field__label ui-micro" id="fx-folder-label">Folder</span>
          <div className="fx-folderpick" role="group" aria-labelledby="fx-folder-label">
            <Chip tone="outline" onClick={() => setFolder(NONE)} selected={folder === NONE} className="fx-pick">Unfiled</Chip>
            {flat.map(({ f, depth }) => (
              <Chip key={f.id} tone="outline" onClick={() => setFolder(String(f.id))} selected={folder === String(f.id)} className="fx-pick">
                {depth > 0 ? '↳ ' : ''}{f.name}
              </Chip>
            ))}
            <Chip tone="outline" icon={<FolderPlus size={14} />} onClick={() => setFolder(NEW)} selected={folder === NEW} className="fx-pick">New folder…</Chip>
          </div>
          {folder === NEW && (
            <TextInput ref={newRef} value={newFolder} placeholder="e.g. 1. Bribery of dock gate officer" onChange={(e) => setNewFolder(e.target.value)} aria-label="New folder name" maxLength={200} />
          )}
        </div>

        <div className="fx-field">
          <span className="fx-field__label ui-micro">Significance</span>
          <PillTabs
            aria-label="Significance"
            value={sig}
            onChange={(v) => setSig(v as Significance)}
            items={SIGNIFICANCE.map((s) => ({ id: s, label: SIGNIFICANCE_LABEL[s] }))}
          />
        </div>

        <TextArea
          label="Examiner comment"
          value={comment}
          rows={3}
          placeholder="Why this matters — appears under the finding in the report."
          onChange={(e) => setComment(e.target.value)}
        />
      </div>
    </Dialog>
  );
}

/** Depth-first folder order (parent before children, by position). */
export function orderFolders<T extends { id: number; parent_id: number | null; position: number }>(xs: T[]): { f: T; depth: number }[] {
  const by = new Map<number | null, T[]>();
  for (const f of xs) {
    const k = f.parent_id != null && xs.some((p) => p.id === f.parent_id) ? f.parent_id : null;
    if (!by.has(k)) by.set(k, []);
    by.get(k)!.push(f);
  }
  for (const l of by.values()) l.sort((a, b) => a.position - b.position || a.id - b.id);
  const out: { f: T; depth: number }[] = [];
  const walk = (k: number | null, depth: number) => (by.get(k) || []).forEach((f) => { out.push({ f, depth }); walk(f.id, depth + 1); });
  walk(null, 0);
  return out;
}

// ---------------------------------------------------------------- button

/** Button that opens the "Add to findings" dialog for a target (item, artifact, entity or excerpt). */
export function BookmarkButton({ caseId, target, defaultTitle, compact }: { caseId: string; target: BookmarkTarget; defaultTitle?: string; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      {compact ? (
        <IconButton
          label="Add to findings (Ctrl+B)"
          variant="soft"
          size="sm"
          icon={<BookmarkPlus size={16} strokeWidth={1.8} aria-hidden="true" />}
          onClick={(e) => { e.stopPropagation(); setOpen(true); }}
        />
      ) : (
        <Button
          size="sm"
          variant="secondary"
          leadingIcon={<BookmarkPlus size={15} strokeWidth={1.8} />}
          onClick={(e) => { e.stopPropagation(); setOpen(true); }}
          title="Add to findings (Ctrl+B)"
        >
          Add to findings
        </Button>
      )}
      {open && <BookmarkDialog open={open} onClose={() => setOpen(false)} caseId={caseId} target={target} defaultTitle={defaultTitle} />}
    </>
  );
}

// ---------------------------------------------------------------- programmatic opening (menus, Ctrl+B)

interface Req { caseId: string; target: BookmarkTarget; defaultTitle?: string; seq: number }
let current: Req | null = null;
let seq = 0;
const subs = new Set<() => void>();
const emit = () => subs.forEach((f) => f());
const hosts: number[] = [];
let hostSeq = 0;

/** Open the "Add to findings" dialog from anywhere (menu item, keyboard shortcut). Needs one <BookmarkDialogHost/>. */
export function openBookmarkDialog(caseId: string, target: BookmarkTarget, defaultTitle?: string) {
  current = { caseId, target, defaultTitle, seq: ++seq };
  emit();
}
const closeBookmarkDialog = () => { current = null; emit(); };
const subscribe = (f: () => void) => { subs.add(f); return () => subs.delete(f); };

/** Renders the dialog requested via openBookmarkDialog / useBookmarkShortcut. Safe to mount more than once — only
 *  the first mounted host renders. */
export function BookmarkDialogHost() {
  const req = useSyncExternalStore(subscribe, () => current, () => current);
  const [id] = useState(() => ++hostSeq);
  const [, force] = useState(0);
  useEffect(() => {
    hosts.push(id);
    force((n) => n + 1);
    const tick = () => force((n) => n + 1);
    subs.add(tick);
    return () => { hosts.splice(hosts.indexOf(id), 1); subs.delete(tick); emit(); };
  }, [id]);
  if (!req || hosts[0] !== id) return null;
  return <BookmarkDialog key={req.seq} open onClose={closeBookmarkDialog} caseId={req.caseId} target={req.target} defaultTitle={req.defaultTitle} />;
}

const isTyping = (el: EventTarget | null) => {
  const t = el as HTMLElement | null;
  return !!t?.closest?.('input, textarea, select, [contenteditable="true"], [role="dialog"]');
};

/**
 * Ctrl+B (⌘B) opens "Add to findings" for `target` (pass null when nothing is selected). Returns the dialog host
 * element — render it once in the calling component: `const bm = useBookmarkShortcut(cid, t); … {bm}`.
 * Skip this hook if the Examiner menu already binds Ctrl+B to openBookmarkDialog().
 */
export function useBookmarkShortcut(caseId: string, target: BookmarkTarget | null, defaultTitle?: string): ReactNode {
  const ref = useRef({ caseId, target, defaultTitle });
  ref.current = { caseId, target, defaultTitle };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.key.toLowerCase() !== 'b') return;
      if (e.defaultPrevented || isTyping(e.target)) return;
      const { caseId: c, target: t, defaultTitle: d } = ref.current;
      if (!c || !t) return;
      e.preventDefault();
      openBookmarkDialog(c, t, d);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  return <BookmarkDialogHost />;
}
