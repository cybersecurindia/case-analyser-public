// Findings board (route /cases/:caseId/findings): folders = report outline, finding cards in order, detail with
// linked data. URL state: ?folder=all|unfiled|<id>&finding=<id>&sig=key|supporting|review&q=
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent, type MouseEvent } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookmarkPlus, FileText, Folder, FolderOpen, FolderPlus, GripVertical, Inbox, Layers, Link2, Pencil, Trash2,
} from 'lucide-react';
import {
  Button, Card, Chip, Dialog, EmptyState, Menu, MenuButton, NavTree, SearchField, SegmentedPillBar, Skeleton,
  cx, type MenuEntry, type NavItem, type PopoverAnchor,
} from '../../ui';
import { api } from '../../api/client';
import { useCaseId } from '../../lib/hooks';
import { QaBadge } from '../qareview/QaReviewPage';
import { displayPath, fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import {
  SIGNIFICANCE, SIGNIFICANCE_LABEL, coreApi, fk, linkCounts, linkKindLabel, totalLinks, useInvalidateFindings,
  type Finding, type FindingFolder, type Significance,
} from './api';
import { orderFolders } from './BookmarkDialog';
import { FindingDetail } from './FindingDetail';
import { ExcerptBlock, HashValue, SignificanceBadge, TargetGlyph, targetKindLabel, targetName } from './parts';
import { TextInput } from './fields';
import { errMsg, useNotify } from './notify';
import './core.css';

const MIME_FINDING = 'application/x-ca-finding';
const MIME_FOLDER = 'application/x-ca-folder';
type FolderKey = 'all' | 'unfiled' | number;

const parseFolder = (v: string | null): FolderKey => (v === 'unfiled' ? 'unfiled' : v && Number(v) > 0 ? Number(v) : 'all');

function matches(f: Finding, q: string): boolean {
  if (!q) return true;
  const s = q.toLowerCase();
  const p = f.provenance || {};
  return [f.title, f.comment, f.excerpt?.text as string | undefined, p.vpath, p.name, p.sha256, p.md5, p.entity?.display, p.custodian]
    .some((x) => typeof x === 'string' && x.toLowerCase().includes(s));
}

// ======================================================================== page

export function FindingsPage() {
  const cid = useCaseId();
  const nav = useNavigate();
  const notify = useNotify();
  const qc = useQueryClient();
  const invalidate = useInvalidateFindings(cid);
  const [params, setParams] = useSearchParams();
  const folderKey = parseFolder(params.get('folder'));
  const selId = Number(params.get('finding')) || null;
  const sig = (SIGNIFICANCE as string[]).includes(params.get('sig') || '') ? (params.get('sig') as Significance) : null;
  const [q, setQ] = useState(params.get('q') || '');

  const setParam = useCallback((patch: Record<string, string | null>, replace = false) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) { if (v == null || v === '') p.delete(k); else p.set(k, v); }
    setParams(p, { replace });
  }, [params, setParams]);
  useEffect(() => { const t = setTimeout(() => { if ((params.get('q') || '') !== q) setParam({ q: q || null }, true); }, 250); return () => clearTimeout(t); }, [q]); // eslint-disable-line react-hooks/exhaustive-deps

  const folders = useQuery({ queryKey: fk.folders(cid), queryFn: () => coreApi.folders(cid) });
  const all = useQuery({ queryKey: fk.list(cid, 'all'), queryFn: () => coreApi.findings(cid, {}) });
  const tree = useMemo(() => orderFolders(folders.data || []), [folders.data]);
  const folderById = useMemo(() => new Map((folders.data || []).map((f) => [f.id, f])), [folders.data]);

  const findings = all.data?.items || [];
  const visible = useMemo(() => findings.filter((f) => (!sig || f.significance === sig) && matches(f, q.trim())), [findings, sig, q]);
  const filtered = !!sig || !!q.trim();
  const unfiledCount = findings.filter((f) => f.folder_id == null).length;
  const sigCounts = useMemo(() => {
    const m: Record<string, number> = { key: 0, supporting: 0, review: 0 };
    findings.forEach((f) => { m[f.significance] = (m[f.significance] || 0) + 1; });
    return m;
  }, [findings]);

  // sections shown on the board
  const sections = useMemo(() => {
    const byFolder = new Map<number | null, Finding[]>();
    for (const f of visible) {
      const k = f.folder_id != null && folderById.has(f.folder_id) ? f.folder_id : null;
      if (!byFolder.has(k)) byFolder.set(k, []);
      byFolder.get(k)!.push(f);
    }
    for (const l of byFolder.values()) l.sort((a, b) => a.position - b.position || a.id - b.id);
    const out: { key: number | null; folder: FindingFolder | null; depth: number; items: Finding[] }[] = [];
    if (folderKey === 'all') {
      tree.forEach(({ f, depth }) => out.push({ key: f.id, folder: f, depth, items: byFolder.get(f.id) || [] }));
      if ((byFolder.get(null) || []).length || !tree.length) out.push({ key: null, folder: null, depth: 0, items: byFolder.get(null) || [] });
    } else if (folderKey === 'unfiled') {
      out.push({ key: null, folder: null, depth: 0, items: byFolder.get(null) || [] });
    } else {
      const f = folderById.get(folderKey);
      if (f) out.push({ key: f.id, folder: f, depth: 0, items: byFolder.get(f.id) || [] });
    }
    return out;
  }, [visible, folderById, tree, folderKey]);
  const boardOrder = useMemo(() => sections.flatMap((s) => s.items.map((f) => f.id)), [sections]);

  // selected folder vanished (deleted elsewhere) → all
  useEffect(() => {
    if (typeof folderKey === 'number' && folders.data && !folderById.has(folderKey)) setParam({ folder: null }, true);
  }, [folderKey, folders.data, folderById, setParam]);

  const select = (id: number | null) => setParam({ finding: id ? String(id) : null }, true);

  // ---------------------------------------------------------------- mutations
  const moveFinding = useMutation({
    mutationFn: (v: { id: number; folder_id: number | null; position?: number }) =>
      coreApi.updateFinding(cid, v.id, { folder_id: v.folder_id, ...(v.position != null ? { position: v.position } : {}) }),
    onMutate: async (v) => {
      // optimistic: move the card locally so the board doesn't jump while the server renumbers
      await qc.cancelQueries({ queryKey: fk.list(cid, 'all') });
      const prev = qc.getQueryData<{ total: number; items: Finding[] }>(fk.list(cid, 'all'));
      if (prev) {
        const items = prev.items.map((f) => ({ ...f }));
        const me = items.find((f) => f.id === v.id);
        if (me) {
          const from = me.folder_id;
          const target = items.filter((f) => f.folder_id === v.folder_id && f.id !== v.id).sort((a, b) => a.position - b.position);
          const idx = v.position == null ? target.length : Math.min(v.position, target.length);
          target.splice(idx, 0, me);
          me.folder_id = v.folder_id;
          target.forEach((f, i) => { f.position = i; });
          if (from !== v.folder_id) items.filter((f) => f.folder_id === from).sort((a, b) => a.position - b.position).forEach((f, i) => { f.position = i; });
          qc.setQueryData(fk.list(cid, 'all'), { ...prev, items });
        }
      }
      return { prev };
    },
    onError: (e, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(fk.list(cid, 'all'), ctx.prev);
      notify({ title: 'Could not move the finding', description: errMsg(e), tone: 'alert' });
    },
    onSettled: () => invalidate(),
  });

  const moveFolder = useMutation({
    mutationFn: (v: { id: number; parent_id: number | null; position: number }) => coreApi.updateFolder(cid, v.id, { parent_id: v.parent_id, position: v.position }),
    onError: (e) => notify({ title: 'Could not move the folder', description: errMsg(e), tone: 'alert' }),
    onSettled: () => invalidate(),
  });

  // ---------------------------------------------------------------- folder dialogs
  const [folderDlg, setFolderDlg] = useState<{ mode: 'create' | 'rename'; folder?: FindingFolder; parent?: number | null } | null>(null);
  const [delFolder, setDelFolder] = useState<FindingFolder | null>(null);
  const deleteFolder = useMutation({
    mutationFn: (f: FindingFolder) => coreApi.deleteFolder(cid, f.id),
    onSuccess: (_r, f) => {
      setDelFolder(null);
      if (folderKey === f.id) setParam({ folder: null });
      notify({ title: `Folder “${f.name}” deleted`, description: 'Its findings were moved to Unfiled.', tone: 'success' });
    },
    onError: (e) => notify({ title: 'Could not delete the folder', description: errMsg(e), tone: 'alert' }),
    onSettled: () => invalidate(),
  });

  // ---------------------------------------------------------------- nav tree
  const navSections = useMemo(() => {
    const build = (parent: number | null): NavItem[] =>
      (folders.data || [])
        .filter((f) => (f.parent_id != null && folderById.has(f.parent_id) ? f.parent_id : null) === parent)
        .sort((a, b) => a.position - b.position || a.id - b.id)
        .map((f) => {
          const kids = build(f.id);
          return { id: String(f.id), label: <span className="fx-navlabel" title={f.name} data-folder-id={f.id} draggable onDragStart={(e) => { e.dataTransfer.setData(MIME_FOLDER, String(f.id)); e.dataTransfer.effectAllowed = 'move'; }}>{f.name}</span>, icon: <Folder />, count: f.count, children: kids.length ? kids : undefined };
        });
    return [
      { id: 'views', items: [
        { id: 'all', label: 'All findings', icon: <Layers />, count: findings.length },
        { id: 'unfiled', label: <span className="fx-navlabel" data-folder-id="unfiled">Unfiled</span>, icon: <Inbox />, count: unfiledCount },
      ] },
      { id: 'folders', label: 'Folders · report outline', items: build(null) },
    ];
  }, [folders.data, folderById, findings.length, unfiledCount]);

  const [dropNav, setDropNav] = useState<string | null>(null);
  const treeRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // highlight the folder row under the dragged card (NavTree renders the rows, so mark it in the DOM)
    const row = dropNav ? treeRef.current?.querySelector(`[data-nav-id="${CSS.escape(dropNav)}"] > .ui-navtree__row`) : null;
    row?.classList.add('fx-drop-target');
    return () => row?.classList.remove('fx-drop-target');
  }, [dropNav]);
  const navTarget = (e: { target: EventTarget | null }) => (e.target as HTMLElement | null)?.closest?.('[data-nav-id]')?.getAttribute('data-nav-id') ?? null;
  const onNavDragOver = (e: DragEvent) => {
    const id = navTarget(e);
    const isF = e.dataTransfer.types.includes(MIME_FINDING);
    const isD = e.dataTransfer.types.includes(MIME_FOLDER);
    if (!id || id === 'all' || (!isF && !isD) || (isD && id === 'unfiled')) { setDropNav(null); return; }
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    setDropNav(id);
  };
  const onNavDrop = (e: DragEvent) => {
    const id = navTarget(e);
    setDropNav(null);
    if (!id || id === 'all') return;
    const fid = Number(e.dataTransfer.getData(MIME_FINDING));
    if (fid) {
      e.preventDefault();
      const folder_id = id === 'unfiled' ? null : Number(id);
      const cur = findings.find((f) => f.id === fid);
      if (cur && cur.folder_id === folder_id) return;
      moveFinding.mutate({ id: fid, folder_id });
      notify({ title: 'Finding moved', description: `to ${folder_id == null ? 'Unfiled' : folderById.get(folder_id)?.name}`, tone: 'success' });
      return;
    }
    const did = Number(e.dataTransfer.getData(MIME_FOLDER));
    if (did && id !== 'unfiled' && Number(id) !== did) {
      e.preventDefault();
      const target = folderById.get(Number(id));
      if (!target) return;
      // drop a folder on another folder → place it before that folder (same level)
      const sibs = (folders.data || []).filter((f) => f.parent_id === target.parent_id && f.id !== did).sort((a, b) => a.position - b.position);
      moveFolder.mutate({ id: did, parent_id: target.parent_id, position: Math.max(0, sibs.findIndex((f) => f.id === target.id)) });
    }
  };

  const [menu, setMenu] = useState<{ anchor: PopoverAnchor; items: MenuEntry[] } | null>(null);
  const folderMenu = (f: FindingFolder): MenuEntry[] => {
    const sibs = (folders.data || []).filter((x) => x.parent_id === f.parent_id).sort((a, b) => a.position - b.position);
    const i = sibs.findIndex((x) => x.id === f.id);
    return [
      { id: 'rename', label: 'Rename…', icon: <Pencil size={15} />, onSelect: () => setFolderDlg({ mode: 'rename', folder: f }) },
      { id: 'sub', label: 'New sub-folder…', icon: <FolderPlus size={15} />, onSelect: () => setFolderDlg({ mode: 'create', parent: f.id }) },
      { type: 'separator' },
      { id: 'up', label: 'Move up', disabled: i <= 0, onSelect: () => moveFolder.mutate({ id: f.id, parent_id: f.parent_id, position: i - 1 }) },
      { id: 'down', label: 'Move down', disabled: i < 0 || i >= sibs.length - 1, onSelect: () => moveFolder.mutate({ id: f.id, parent_id: f.parent_id, position: i + 1 }) },
      ...(f.parent_id != null ? [{ id: 'top', label: 'Move to top level', onSelect: () => moveFolder.mutate({ id: f.id, parent_id: null, position: 1 << 20 }) }] : []),
      { type: 'separator' },
      { id: 'del', label: 'Delete folder…', icon: <Trash2 size={15} />, danger: true, onSelect: () => setDelFolder(f) },
    ];
  };
  const onNavContext = (e: MouseEvent) => {
    const id = navTarget(e);
    const f = id ? folderById.get(Number(id)) : null;
    if (!f) return;
    e.preventDefault();
    setMenu({ anchor: { x: e.clientX, y: e.clientY }, items: folderMenu(f) });
  };

  // ---------------------------------------------------------------- board drag & drop
  const [drag, setDrag] = useState<number | null>(null);
  const [armed, setArmed] = useState<number | null>(null);
  const [dropAt, setDropAt] = useState<{ folder: number | null; index: number } | null>(null);
  const endDrag = () => { setDrag(null); setArmed(null); setDropAt(null); setDropNav(null); };

  const onCardDragOver = (e: DragEvent, section: number | null, index: number) => {
    if (!e.dataTransfer.types.includes(MIME_FINDING)) return;
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = 'move';
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    const after = e.clientY > r.top + r.height / 2;
    const at = { folder: section, index: index + (after ? 1 : 0) };
    if (!dropAt || dropAt.folder !== at.folder || dropAt.index !== at.index) setDropAt(at);
  };
  const onSectionDragOver = (e: DragEvent, section: number | null, count: number) => {
    if (!e.dataTransfer.types.includes(MIME_FINDING)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    if (!dropAt || dropAt.folder !== section) setDropAt({ folder: section, index: count });
  };
  const onBoardDrop = (e: DragEvent, sectionItems: Finding[]) => {
    const fid = Number(e.dataTransfer.getData(MIME_FINDING));
    const at = dropAt;
    endDrag();
    if (!fid || !at) return;
    e.preventDefault();
    // index among the section's cards without the dragged one
    const before = sectionItems.slice(0, at.index).filter((f) => f.id !== fid).length;
    const me = findings.find((f) => f.id === fid);
    if (!me) return;
    // filters can hide cards; translate the visible index into the folder's full order
    const full = findings.filter((f) => f.folder_id === at.folder && f.id !== fid).sort((a, b) => a.position - b.position);
    const anchor = sectionItems.filter((f) => f.id !== fid)[before];
    const position = anchor ? full.findIndex((f) => f.id === anchor.id) : full.length;
    if (me.folder_id === at.folder && position === full.filter((f) => f.position < me.position).length) return;
    moveFinding.mutate({ id: fid, folder_id: at.folder, position: Math.max(0, position) });
  };

  const onCardKey = (e: KeyboardEvent, f: Finding) => {
    if (e.target !== e.currentTarget) return;
    if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
      e.preventDefault();
      const order = findings.filter((x) => x.folder_id === f.folder_id).sort((a, b) => a.position - b.position);
      const i = order.findIndex((x) => x.id === f.id);
      const j = e.key === 'ArrowUp' ? i - 1 : i + 1;
      if (i < 0 || j < 0 || j >= order.length) return;
      moveFinding.mutate({ id: f.id, folder_id: f.folder_id, position: j });
      requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-finding-id="${f.id}"]`)?.focus());
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const i = boardOrder.indexOf(f.id);
      const next = boardOrder[e.key === 'ArrowDown' ? i + 1 : i - 1];
      if (next) { select(next); document.querySelector<HTMLElement>(`[data-finding-id="${next}"]`)?.focus(); }
      return;
    }
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(f.id); }
  };

  // ---------------------------------------------------------------- render
  const selFolder = typeof folderKey === 'number' ? folderById.get(folderKey) : null;
  const total = findings.length;
  const loading = all.isLoading || folders.isLoading;
  const selected = selId ? findings.find((f) => f.id === selId) : null;

  return (
    <div className="fx-page fx-findings ui-app">
      <header className="fx-head">
        <div className="fx-head__title">
          <h1 className="ui-display-l">Findings</h1>
          <div className="ui-muted fx-head__sub">
            <span className="ui-tnum">{fmtNum(total)}</span> finding{total === 1 ? '' : 's'} in <span className="ui-tnum">{fmtNum(folders.data?.length ?? 0)}</span> folder{folders.data?.length === 1 ? '' : 's'} · the report follows this outline
          </div>
        </div>
        {total > 0 && (
          <SegmentedPillBar
            className="fx-head__dist"
            aria-label="Findings by significance — click to filter"
            height={38}
            minPillWidth={62}
            selectedIndex={sig ? SIGNIFICANCE.indexOf(sig) : undefined}
            onSegmentClick={(_s, i) => setParam({ sig: sig === SIGNIFICANCE[i] ? null : SIGNIFICANCE[i] })}
            segments={[
              { id: 'key', label: 'Key evidence', value: sigCounts.key, style: 'solid', inside: String(sigCounts.key) },
              { id: 'supporting', label: 'Supporting', value: sigCounts.supporting, style: 'lavender', inside: String(sigCounts.supporting) },
              { id: 'review', label: 'For review', value: sigCounts.review, style: 'outline', inside: String(sigCounts.review) },
            ]}
          />
        )}
        <div className="fx-head__actions">
          <SearchField value={q} onChange={setQ} placeholder="Filter findings…" label="Filter findings" size="md" className="fx-head__search" />
          <Button variant="primary" leadingIcon={<FileText size={16} />} onClick={() => nav(`/cases/${encodeURIComponent(cid)}/reports`)}>Build report</Button>
        </div>
      </header>

      <div className="fx-cols">
        {/* -------- folders */}
        <Card className="fx-side" padding="sm" gap={10} as="aside" aria-label="Finding folders">
          <div ref={treeRef} className="fx-side__tree ui-scroll" onDragOver={onNavDragOver} onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setDropNav(null); }} onDrop={onNavDrop} onContextMenu={onNavContext} data-drop={dropNav ?? undefined}>
            {loading ? <Skeleton lines={6} /> : (
              <NavTree
                aria-label="Finding folders"
                sections={navSections}
                value={folderKey === 'all' ? 'all' : folderKey === 'unfiled' ? 'unfiled' : String(folderKey)}
                onSelect={(id) => setParam({ folder: id === 'all' ? null : id, finding: null })}
                collapsible={false}
                className={cx('fx-navtree', dropNav && 'is-dropping')}
              />
            )}
          </div>
          <div className="fx-side__foot">
            <Button size="sm" variant="secondary" block leadingIcon={<FolderPlus size={15} />} onClick={() => setFolderDlg({ mode: 'create', parent: null })}>New folder</Button>
            <div className="ui-small ui-muted fx-side__hint">Drag cards onto a folder to file them. Right-click a folder to rename, nest or delete it.</div>
          </div>
        </Card>

        {/* -------- board */}
        <section className="fx-board ui-scroll" aria-label="Findings board" onDragEnd={endDrag}>
          {loading ? (
            <div className="fx-board__inner">{[0, 1, 2].map((i) => <Card key={i}><Skeleton lines={4} /></Card>)}</div>
          ) : total === 0 ? (
            <Card className="fx-board__empty">
              <EmptyState
                icon={<BookmarkPlus />}
                title="No findings yet"
                description={<>
                  Bookmark what matters while you examine: select an item in <b>Analyse</b> and press <kbd className="fx-kbd">Ctrl+B</kbd> or
                  use <b>Add to findings</b> in the detail pane. You can also bookmark a text selection, a run of chat messages, a byte
                  range in the hex view, or an entity such as an IBAN. Each finding keeps its provenance (path, hashes, times) and its
                  linked data, and folders become the chapters of the court report.
                </>}
                actions={<>
                  <Button variant="primary" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/analyse`)}>Go to Analyse</Button>
                  <Button variant="secondary" leadingIcon={<FolderPlus size={15} />} onClick={() => setFolderDlg({ mode: 'create', parent: null })}>Create a folder</Button>
                </>}
              />
            </Card>
          ) : (
            <div className="fx-board__inner">
              {filtered && (
                <div className="fx-filterbar">
                  <span className="ui-small ui-muted">Showing <b className="ui-tnum">{visible.length}</b> of {total}</span>
                  {sig && <Chip tone="dark" onRemove={() => setParam({ sig: null })} removeLabel="Clear significance filter">{SIGNIFICANCE_LABEL[sig]}</Chip>}
                  {q.trim() && <Chip tone="neutral" onRemove={() => setQ('')} removeLabel="Clear text filter">“{q.trim()}”</Chip>}
                </div>
              )}
              {sections.map((s) => (
                <section
                  key={s.key ?? 'unfiled'}
                  className={cx('fx-section', s.depth > 0 && 'is-nested', dropAt && dropAt.folder === s.key && 'is-drop')}
                  onDragOver={(e) => onSectionDragOver(e, s.key, s.items.length)}
                  onDrop={(e) => onBoardDrop(e, s.items)}
                  aria-label={s.folder ? s.folder.name : 'Unfiled'}
                >
                  <header className="fx-section__head">
                    {s.folder ? <FolderOpen size={18} strokeWidth={1.7} aria-hidden="true" /> : <Inbox size={18} strokeWidth={1.7} aria-hidden="true" />}
                    <h2 className="fx-section__title">{s.folder ? s.folder.name : 'Unfiled'}</h2>
                    <span className="ui-small ui-muted ui-tnum">{s.items.length}{filtered && s.folder ? ` of ${s.folder.count}` : ''}</span>
                    {s.folder?.description && <span className="ui-small ui-muted ui-ellipsis">· {s.folder.description}</span>}
                    <span className="fx-grow" />
                    {s.folder && (
                      <MenuButton label={`Folder actions: ${s.folder.name}`} size="sm" variant="ghost" items={folderMenu(s.folder)} />
                    )}
                  </header>
                  {s.items.length === 0 ? (
                    <div className={cx('fx-dropzone', dropAt?.folder === s.key && 'is-active')}>
                      {filtered ? 'No findings in this folder match the filter.' : 'Empty folder — drag findings here, or choose this folder when you bookmark.'}
                    </div>
                  ) : (
                    <div className="fx-cards" role="listbox" aria-label={`Findings in ${s.folder ? s.folder.name : 'Unfiled'}`}>
                      {s.items.map((f, i) => (
                        <div key={f.id} className="fx-cardslot">
                          {dropAt && dropAt.folder === s.key && dropAt.index === i && drag !== f.id && <div className="fx-insert" aria-hidden="true" />}
                          <FindingCard
                            cid={cid}
                            f={f}
                            index={i}
                            selected={f.id === selId}
                            dragging={drag === f.id}
                            draggable={armed === f.id}
                            onArm={() => setArmed(f.id)}
                            onSelect={() => select(f.id)}
                            onKeyDown={(e) => onCardKey(e, f)}
                            onDragStart={(e) => { e.dataTransfer.setData(MIME_FINDING, String(f.id)); e.dataTransfer.effectAllowed = 'move'; setDrag(f.id); }}
                            onDragOver={(e) => onCardDragOver(e, s.key, i)}
                          />
                          {dropAt && dropAt.folder === s.key && dropAt.index === s.items.length && i === s.items.length - 1 && drag !== f.id && <div className="fx-insert" aria-hidden="true" />}
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              ))}
              {folderKey !== 'all' && !selFolder && folderKey !== 'unfiled' && <EmptyState title="Folder not found" />}
            </div>
          )}
        </section>

        {/* -------- detail */}
        <aside className="fx-detail ui-scroll" aria-label="Finding detail">
          {selected ? (
            <FindingDetail key={selected.id} cid={cid} id={selected.id} summary={selected} folders={folders.data || []} onDeleted={() => select(null)} />
          ) : (
            <Card variant="floating" className="fx-detail__empty">
              <EmptyState
                icon={<Link2 />}
                size="sm"
                title={total ? 'Select a finding' : 'Linked data appears here'}
                description={total
                  ? 'See its provenance, edit the narrative, and choose which linked records (thread, family, participants, identifiers, connected items) go into the report. Alt+↑/↓ reorders the focused card.'
                  : 'Every finding is linked automatically to its family, thread, conversation, participants and to other items that share an IBAN, card, wallet, phone or e-mail.'}
              />
            </Card>
          )}
        </aside>
      </div>

      <Menu open={!!menu} onClose={() => setMenu(null)} anchor={menu?.anchor ?? null} items={menu?.items ?? []} aria-label="Folder actions" />
      {folderDlg && <FolderDialog cid={cid} {...folderDlg} folders={folders.data || []} onClose={() => setFolderDlg(null)} onCreated={(id) => setParam({ folder: String(id), finding: null })} />}
      <Dialog
        open={!!delFolder}
        onClose={() => setDelFolder(null)}
        size="sm"
        title="Delete folder?"
        description={delFolder ? <>“{delFolder.name}” and its sub-folders will be removed. Its {delFolder.count} finding{delFolder.count === 1 ? '' : 's'} move to <b>Unfiled</b> — no finding is deleted. The change is recorded in the audit log.</> : null}
        footer={<>
          <Button variant="secondary" onClick={() => setDelFolder(null)}>Cancel</Button>
          <Button variant="danger" loading={deleteFolder.isPending} onClick={() => delFolder && deleteFolder.mutate(delFolder)}>Delete folder</Button>
        </>}
      />
    </div>
  );
}

// ======================================================================== card

/** Keep the end of long paths (file name and nearest folders are what identify an item). */
const tailPath = (s: string, max = 84) => (s.length > max ? `…${s.slice(s.length - max + 1)}` : s);

interface CardProps {
  cid: string;
  f: Finding;
  index: number;
  selected: boolean;
  dragging: boolean;
  draggable: boolean;
  onArm: () => void;
  onSelect: () => void;
  onKeyDown: (e: KeyboardEvent) => void;
  onDragStart: (e: DragEvent) => void;
  onDragOver: (e: DragEvent) => void;
}

function FindingCard({ cid, f, index, selected, dragging, draggable, onArm, onSelect, onKeyDown, onDragStart, onDragOver }: CardProps) {
  const p = f.provenance || {};
  const isPicture = (f.item?.category || p.category) === 'Picture' && f.item?.has_thumb && f.target_kind !== 'excerpt';
  const counts = linkCounts(f);
  const nLinks = totalLinks(f);
  const isEntity = f.target_kind === 'entity';
  return (
    <article
      className={cx('fx-card', selected && 'is-selected', dragging && 'is-dragging', `is-${f.significance}`)}
      data-finding-id={f.id}
      role="option"
      aria-selected={selected}
      tabIndex={selected || (index === 0 && !selected) ? 0 : -1}
      draggable={draggable}
      onDragStart={onDragStart}
      onDragOver={onDragOver}
      onClick={onSelect}
      onKeyDown={onKeyDown}
    >
      <div className="fx-card__grip" onPointerDown={onArm} title="Drag to reorder or move to another folder (keyboard: Alt+↑/↓)" aria-hidden="true">
        <GripVertical size={16} />
        <span className="ui-tnum">{index + 1}</span>
      </div>
      <div className="fx-card__body">
        <div className="fx-card__line1">
          <h3 className="fx-card__title">{f.title}</h3>
          <SignificanceBadge value={f.significance} />
          <QaBadge findingId={f.id} />
          <span className="fx-grow" />
          <span className="ui-small ui-muted ui-tnum fx-card__date" title={`Created ${fmtDate(f.created_at)}${f.created_by ? ` by ${f.created_by}` : ''}`}>
            {fmtDate(f.created_at, { seconds: false, zone: false })}
          </span>
        </div>
        {f.comment && <p className="fx-card__comment">{f.comment}</p>}

        <div className="fx-card__target">
          <TargetGlyph finding={f} size={34} />
          <div className="fx-card__src">
            <div className="fx-card__srcname">
              <b className="ui-ellipsis">{targetName(f)}</b>
              <span className="ui-micro ui-muted">{targetKindLabel(f)}</span>
            </div>
            {isEntity ? (
              <div className="ui-small ui-muted">
                {p.entity?.value && <span className="ui-mono">{p.entity.value}</span>}
                {typeof p.entity?.items === 'number' && <> · in {fmtNum(p.entity.items as number)} items</>}
                {Array.isArray(p.entity?.custodians) && (p.entity!.custodians as string[]).length > 0 && <> · {(p.entity!.custodians as string[]).join(', ')}</>}
              </div>
            ) : (
              <>
                <div className="fx-card__path ui-small" title={displayPath(p.vpath)}>{tailPath(displayPath(p.vpath))}</div>
                <div className="fx-card__facts ui-small">
                  {p.size != null && <span className="ui-tnum">{fmtBytes(p.size)}</span>}
                  {p.custodian && <span>{p.custodian}</span>}
                  <HashValue label="SHA-256" value={p.sha256} n={6} />
                </div>
              </>
            )}
          </div>
          {isPicture && f.item_id && <img className="fx-thumb fx-thumb--card" src={api.thumbUrl(cid, f.item_id)} alt={`Thumbnail of ${targetName(f)}`} loading="lazy" />}
        </div>

        {f.excerpt && <ExcerptBlock cid={cid} finding={f} compact />}

        {(nLinks > 0 || counts.length > 0) && (
          <div className="fx-card__links">
            <span className="ui-micro ui-muted"><Link2 size={12} aria-hidden="true" /> Linked</span>
            {counts.length ? counts.map(([k, n]) => <Chip key={k} tone="lavender" size="sm">{linkKindLabel(k)} <b className="ui-tnum">{n}</b></Chip>)
              : <Chip tone="lavender" size="sm"><b className="ui-tnum">{fmtNum(nLinks)}</b> linked record{nLinks === 1 ? '' : 's'}</Chip>}
          </div>
        )}
      </div>
    </article>
  );
}

// ======================================================================== folder dialog

function FolderDialog({ cid, mode, folder, parent, folders, onClose, onCreated }: {
  cid: string; mode: 'create' | 'rename'; folder?: FindingFolder; parent?: number | null; folders: FindingFolder[];
  onClose: () => void; onCreated: (id: number) => void;
}) {
  const notify = useNotify();
  const invalidate = useInvalidateFindings(cid);
  const [name, setName] = useState(folder?.name ?? '');
  const [desc, setDesc] = useState(folder?.description ?? '');
  const ref = useRef<HTMLInputElement>(null);
  const parentName = parent ? folders.find((f) => f.id === parent)?.name : null;
  const save = useMutation({
    mutationFn: () => (mode === 'create'
      ? coreApi.createFolder(cid, { name: name.trim(), parent_id: parent ?? null, description: desc.trim() || undefined })
      : coreApi.updateFolder(cid, folder!.id, { name: name.trim(), description: desc.trim() })),
    onSuccess: (f) => { invalidate(); onClose(); if (mode === 'create') onCreated(f.id); },
    onError: (e) => notify({ title: mode === 'create' ? 'Could not create the folder' : 'Could not rename the folder', description: errMsg(e), tone: 'alert' }),
  });
  return (
    <Dialog
      open
      onClose={onClose}
      size="sm"
      initialFocus={ref}
      title={mode === 'create' ? (parentName ? `New folder in “${parentName}”` : 'New folder') : 'Rename folder'}
      description="Folders are the chapters of the report, in this order. Number them if you like (e.g. “1. Bribery of dock gate officer”)."
      footer={<>
        <Button variant="secondary" onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={save.isPending} disabled={!name.trim()} onClick={() => save.mutate()}>{mode === 'create' ? 'Create folder' : 'Save'}</Button>
      </>}
    >
      <form className="fx-dlg" onSubmit={(e) => { e.preventDefault(); if (name.trim()) save.mutate(); }}>
        <TextInput ref={ref} label="Name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />
        <TextInput label="Description (optional)" value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="Shown under the chapter heading" />
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}
