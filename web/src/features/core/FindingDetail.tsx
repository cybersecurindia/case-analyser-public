// Right-hand detail of a finding: editable narrative, the bookmarked content with its provenance snapshot, and the
// linked data (auto + examiner) with per-link "include in report" switches.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ArrowUpRight, ChevronDown, Fingerprint, Link2, MessageSquare, Network, Plus, RefreshCw, ShieldCheck, Trash2, UserRound, X,
} from 'lucide-react';
import {
  Button, Card, Chip, Dialog, EmptyState, IconButton, ListRow, MenuButton, PillSelect, PillTabs, RowList, SearchField,
  Skeleton, Toggle, cx,
} from '../../ui';
import { api } from '../../api/client';
import type { SearchResponse } from '../../api/types';
import { copyText } from '../../lib/clipboard';
import { displayPath, fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import {
  LINK_KIND_ORDER, SIGNIFICANCE, SIGNIFICANCE_LABEL, analyseItemHref, connectionsHref, coreApi, fk, linkKindLabel,
  useInvalidateFindings, type Finding, type FindingFolder, type FindingLink, type Significance,
} from './api';
import { orderFolders } from './BookmarkDialog';
import { ExcerptBlock, HashValue, ProvenanceTable, SignificanceBadge, TargetGlyph, targetKindLabel, targetName } from './parts';
import { TextArea } from './fields';
import { QaBadge } from '../qareview/QaReviewPage';
import { errMsg, useNotify } from './notify';

const UNFILED = 'unfiled';

export function FindingDetail({ cid, id, summary, folders, onDeleted }: {
  cid: string; id: number; summary?: Finding; folders: FindingFolder[]; onDeleted: () => void;
}) {
  const nav = useNavigate();
  const notify = useNotify();
  const qc = useQueryClient();
  const invalidate = useInvalidateFindings(cid);
  const q = useQuery({ queryKey: fk.detail(cid, id), queryFn: () => coreApi.finding(cid, id), placeholderData: summary });
  const f = q.data;

  // ------------------------------------------------ editable fields (explicit save keeps the audit trail tidy)
  const [title, setTitle] = useState(f?.title ?? '');
  const [comment, setComment] = useState(f?.comment ?? '');
  const [sig, setSig] = useState<Significance>(f?.significance ?? 'supporting');
  const [folder, setFolder] = useState<string>(f?.folder_id != null ? String(f.folder_id) : UNFILED);
  const base = useRef<string>('');
  const snapshot = (x: Finding) => JSON.stringify([x.title, x.comment ?? '', x.significance, x.folder_id ?? null]);
  useEffect(() => {
    if (!f) return;
    const s = snapshot(f);
    if (s === base.current) return;
    base.current = s;
    setTitle(f.title); setComment(f.comment ?? ''); setSig(f.significance); setFolder(f.folder_id != null ? String(f.folder_id) : UNFILED);
  }, [f]);
  const folderId = folder === UNFILED ? null : Number(folder);
  const dirty = !!f && (title.trim() !== f.title || comment !== (f.comment ?? '') || sig !== f.significance || folderId !== (f.folder_id ?? null));

  const save = useMutation({
    mutationFn: () => {
      const b: Parameters<typeof coreApi.updateFinding>[2] = {};
      if (title.trim() !== f!.title) b.title = title.trim();
      if (comment !== (f!.comment ?? '')) b.comment = comment;
      if (sig !== f!.significance) b.significance = sig;
      if (folderId !== (f!.folder_id ?? null)) b.folder_id = folderId;
      return coreApi.updateFinding(cid, id, b);
    },
    onSuccess: (nf) => { qc.setQueryData(fk.detail(cid, id), nf); invalidate(); notify({ title: 'Finding saved', tone: 'success' }); },
    onError: (e) => notify({ title: 'Could not save the finding', description: errMsg(e), tone: 'alert' }),
  });
  const discard = () => { if (!f) return; setTitle(f.title); setComment(f.comment ?? ''); setSig(f.significance); setFolder(f.folder_id != null ? String(f.folder_id) : UNFILED); };

  const [confirmDel, setConfirmDel] = useState(false);
  const del = useMutation({
    mutationFn: () => coreApi.deleteFinding(cid, id),
    onSuccess: () => { setConfirmDel(false); invalidate(); onDeleted(); notify({ title: 'Finding deleted', description: 'Recorded in the audit log.', tone: 'success' }); },
    onError: (e) => notify({ title: 'Could not delete the finding', description: errMsg(e), tone: 'alert' }),
  });
  const refresh = useMutation({
    mutationFn: () => coreApi.refreshLinks(cid, id),
    onSuccess: (nf) => {
      qc.setQueryData(fk.detail(cid, id), nf);
      invalidate();
      notify({ title: 'Linked data refreshed', description: `${nf.links?.length ?? 0} linked records · your exclusions and added links were kept`, tone: 'success' });
    },
    onError: (e) => notify({ title: 'Could not refresh links', description: errMsg(e), tone: 'alert' }),
  });

  const folderOpts = useMemo(() => [
    { value: UNFILED, label: 'Unfiled' },
    ...orderFolders(folders).map(({ f: x, depth }) => ({ value: String(x.id), label: `${depth ? '↳ '.padStart(depth * 2 + 2, ' ') : ''}${x.name}` })),
  ], [folders]);

  if (!f) return <Card variant="floating"><Skeleton lines={8} /></Card>;
  const p = f.provenance || {};
  const isPicture = (f.item?.category || p.category) === 'Picture' && f.item?.has_thumb;
  const openTarget = () => {
    if (f.item_id) nav(analyseItemHref(cid, f.item_id));
    else if (f.entity_id) nav(connectionsHref(cid, { entity: f.entity_id }));
  };

  return (
    <Card variant="floating" padding="none" className="fx-dcard" aria-label={`Finding: ${f.title}`}>
      <div className="fx-dcard__head">
        <TargetGlyph finding={f} size={40} />
        <div className="fx-dcard__kind">
          <span className="ui-micro ui-muted">{targetKindLabel(f)} · #{f.id}</span>
          <SignificanceBadge value={f.significance} />
          <QaBadge cid={cid} findingId={f.id} />
        </div>
        <span className="fx-grow" />
        <IconButton label={f.item_id ? 'Open in Analyse' : 'Show connections'} glyph="arrow" onClick={openTarget} />
        <MenuButton
          label="Finding actions"
          items={[
            ...(f.item_id ? [{ id: 'an', label: 'Open in Analyse', icon: <ArrowUpRight size={15} />, onSelect: () => nav(analyseItemHref(cid, f.item_id!)) }] : []),
            { id: 'conn', label: 'Show connections', icon: <Network size={15} />, onSelect: () => nav(f.entity_id ? connectionsHref(cid, { entity: f.entity_id }) : connectionsHref(cid, { item: f.item_id! })) },
            { id: 'refresh', label: 'Refresh linked data', icon: <RefreshCw size={15} />, onSelect: () => refresh.mutate() },
            { id: 'copy', label: 'Copy provenance', icon: <ShieldCheck size={15} />, onSelect: async () => { const ok = await copyText(provenanceText(f)); notify({ title: ok ? 'Provenance copied' : 'Copy failed', tone: ok ? 'success' : 'alert' }); } },
            { type: 'separator' },
            { id: 'del', label: 'Delete finding…', icon: <Trash2 size={15} />, danger: true, onSelect: () => setConfirmDel(true) },
          ]}
        />
      </div>

      <div className="fx-dcard__sec">
        <textarea
          ref={autoSize}
          className="fx-titleedit"
          value={title}
          rows={1}
          onInput={(e) => autoSize(e.currentTarget)}
          onChange={(e) => setTitle(e.target.value.replace(/\n/g, ' '))}
          aria-label="Finding title"
          maxLength={500}
        />
        <div className="fx-dcard__row">
          <PillTabs size="sm" aria-label="Significance" value={sig} onChange={(v) => setSig(v as Significance)} items={SIGNIFICANCE.map((s) => ({ id: s, label: SIGNIFICANCE_LABEL[s] }))} />
        </div>
        <div className="fx-dcard__row">
          <span className="ui-micro ui-muted">Folder</span>
          <PillSelect label="Folder" size="sm" value={folder} onChange={setFolder} options={folderOpts} />
        </div>
        <TextArea
          label="Examiner comment"
          value={comment}
          rows={4}
          placeholder="Explain the relevance of this finding. Printed under the finding in the report."
          onChange={(e) => setComment(e.target.value)}
          onKeyDown={(e) => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && dirty) { e.preventDefault(); save.mutate(); } }}
        />
        {dirty ? (
          <div className="fx-savebar">
            <span className="ui-small">Unsaved changes</span>
            <span className="fx-grow" />
            <Button size="sm" variant="ghost" onClick={discard}>Discard</Button>
            <Button size="sm" variant="primary" loading={save.isPending} disabled={!title.trim()} onClick={() => save.mutate()}>Save changes</Button>
          </div>
        ) : (
          <div className="ui-small ui-muted fx-meta">
            Bookmarked {fmtDate(f.created_at, { seconds: false })}{f.created_by ? ` by ${f.created_by}` : ''}
            {f.updated_at && f.updated_at !== f.created_at ? ` · edited ${fmtDate(f.updated_at, { seconds: false })}${f.updated_by ? ` by ${f.updated_by}` : ''}` : ''}
          </div>
        )}
      </div>

      <div className="fx-dcard__sec">
        <div className="fx-sechead"><span className="ui-micro ui-muted">Bookmarked content</span></div>
        <div className="fx-dtarget">
          {isPicture && f.item_id ? <img className="fx-thumb fx-thumb--detail" src={api.thumbUrl(cid, f.item_id)} alt="" /> : null}
          <div className="fx-dtarget__txt">
            <b className="fx-break">{targetName(f)}</b>
            {f.target_kind === 'entity'
              ? <span className="ui-small ui-muted">{(p.entity?.type || '').toUpperCase()} · <span className="ui-mono">{p.entity?.value}</span></span>
              : <span className="ui-small ui-muted fx-break">{displayPath(p.vpath)}</span>}
            {f.target_kind !== 'entity' && (
              <span className="fx-card__facts ui-small">
                {p.size != null && <span className="ui-tnum">{fmtBytes(p.size)}</span>}
                <HashValue label="SHA-256" value={p.sha256} />
              </span>
            )}
          </div>
        </div>
        {f.excerpt && <ExcerptBlock cid={cid} finding={f} />}
        {f.target_kind === 'artifact' && f.artifact && (
          <div className="fx-quote"><div className="fx-quote__text">{f.artifact.title || f.artifact.type}</div>
            <div className="fx-quote__foot"><span className="ui-micro ui-muted">{f.artifact.type} · {fmtDate(f.artifact.ts)}</span></div></div>
        )}
        <details className="fx-prov">
          <summary>
            <ShieldCheck size={15} aria-hidden="true" />
            <span className="fx-prov__t">Provenance snapshot<span className="ui-small ui-muted">captured {fmtDate(p.captured_at as string | undefined, { seconds: false })}{p.tool_version ? ` · ${p.tool_version}` : ''}</span></span>
            <ChevronDown size={15} className="fx-prov__chev" aria-hidden="true" />
          </summary>
          <ProvenanceTable p={p} />
        </details>
      </div>

      <LinkedData cid={cid} f={f} loading={q.isFetching && !f.links} refreshing={refresh.isPending} onRefresh={() => refresh.mutate()} />

      <div className="fx-dcard__foot">
        {f.item_id ? <Button size="sm" variant="secondary" leadingIcon={<ArrowUpRight size={15} />} onClick={() => nav(analyseItemHref(cid, f.item_id!))}>Open in Analyse</Button> : null}
        <Button size="sm" variant="secondary" leadingIcon={<Network size={15} />} onClick={() => nav(f.entity_id ? connectionsHref(cid, { entity: f.entity_id }) : connectionsHref(cid, { item: f.item_id! }))}>Show connections</Button>
        <span className="fx-grow" />
        <IconButton label="Delete finding" variant="ghost" icon={<Trash2 size={16} />} onClick={() => setConfirmDel(true)} />
      </div>

      <Dialog
        open={confirmDel}
        onClose={() => setConfirmDel(false)}
        size="sm"
        title="Delete this finding?"
        description={<>“{f.title}” and its linked-data selection will be removed. The evidence itself is not touched; the deletion (with a full snapshot) is recorded in the audit log.</>}
        footer={<>
          <Button variant="secondary" onClick={() => setConfirmDel(false)}>Cancel</Button>
          <Button variant="danger" loading={del.isPending} onClick={() => del.mutate()}>Delete finding</Button>
        </>}
      />
    </Card>
  );
}

/** Grow a textarea to its content (title editor). */
function autoSize(el: HTMLTextAreaElement | null) {
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = `${el.scrollHeight}px`;
}

function provenanceText(f: Finding): string {
  const p = f.provenance || {};
  const lines = [
    `Finding #${f.id}: ${f.title}`,
    `Significance: ${SIGNIFICANCE_LABEL[f.significance]}`,
    p.vpath ? `Path: ${p.vpath}` : '',
    p.item_id != null ? `Item ID: ${p.item_id}` : '',
    p.size != null ? `Size: ${p.size} bytes` : '',
    p.md5 ? `MD5: ${p.md5}` : '',
    p.sha1 ? `SHA-1: ${p.sha1}` : '',
    p.sha256 ? `SHA-256: ${p.sha256}` : '',
    p.locator ? `Locator: ${p.locator}` : '',
    p.excerpt_sha256 ? `Excerpt SHA-256: ${p.excerpt_sha256}` : '',
    p.entity ? `Entity: ${p.entity.type} ${p.entity.value}` : '',
    p.evidence ? `Evidence: ${p.evidence.label ?? ''} (${p.evidence.source_root ?? ''})` : '',
    p.evidence?.manifest_sha256 ? `Manifest SHA-256: ${p.evidence.manifest_sha256}` : '',
    p.custodian ? `Custodian: ${p.custodian}` : '',
    ...Object.entries(p.times || {}).filter(([, v]) => v).map(([k, v]) => `${k}: ${v}`),
    p.captured_at ? `Captured: ${p.captured_at}` : '',
    p.tool_version ? `Tool: ${p.tool_version}` : '',
  ];
  return lines.filter(Boolean).join('\n');
}

// ======================================================================== linked data

const GROUP_PREVIEW = 5;

function LinkedData({ cid, f, loading, refreshing, onRefresh }: { cid: string; f: Finding; loading: boolean; refreshing: boolean; onRefresh: () => void }) {
  const [adding, setAdding] = useState(false);
  const links = f.links;
  const groups = useMemo(() => {
    const m = new Map<string, FindingLink[]>();
    for (const l of links || []) {
      const k = l.source === 'examiner' ? 'related' : l.kind;
      if (!m.has(k)) m.set(k, []);
      m.get(k)!.push(l);
    }
    return [...m.entries()].sort((a, b) => (LINK_KIND_ORDER.indexOf(a[0]) + 100) % 100 - (LINK_KIND_ORDER.indexOf(b[0]) + 100) % 100);
  }, [links]);
  const included = (links || []).filter((l) => l.included).length;
  return (
    <div className="fx-dcard__sec fx-linked">
      <div className="fx-sechead">
        <Link2 size={16} aria-hidden="true" />
        <span className="fx-sechead__title">Linked data</span>
        <span className="fx-grow" />
        <IconButton size="sm" variant="ghost" label="Refresh linked data (keeps your exclusions and added links)" icon={<RefreshCw size={15} className={cx(refreshing && 'fx-spin')} />} onClick={onRefresh} disabled={refreshing} />
        <Button size="sm" variant="secondary" leadingIcon={<Plus size={15} />} onClick={() => setAdding(true)}>Add related…</Button>
      </div>
      {links && links.length > 0 && <div className="ui-small ui-muted ui-tnum fx-linked__count">{included} of {links.length} linked records included in the report — switch off what is not relevant.</div>}
      {loading || !links ? <Skeleton lines={5} /> : links.length === 0 ? (
        <div className="ui-small ui-muted fx-linked__empty">No linked records were found for this target. Use “Add related…” to link items yourself.</div>
      ) : (
        groups.map(([k, ls]) => <LinkGroup key={k} cid={cid} fid={f.id} kind={k} links={ls} />)
      )}
      {adding && <AddRelatedDialog cid={cid} f={f} onClose={() => setAdding(false)} />}
    </div>
  );
}

function LinkGroup({ cid, fid, kind, links }: { cid: string; fid: number; kind: string; links: FindingLink[] }) {
  const [open, setOpen] = useState(true);
  const [all, setAll] = useState(false);
  const inc = links.filter((l) => l.included).length;
  const shown = all ? links : links.slice(0, GROUP_PREVIEW);
  return (
    <div className={cx('fx-lgroup', !open && 'is-closed')}>
      <button type="button" className="fx-lgroup__head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <ChevronDown size={15} className="fx-lgroup__chev" aria-hidden="true" />
        <span className="fx-lgroup__name">{linkKindLabel(kind)}</span>
        <span className="ui-small ui-muted ui-tnum">{inc === links.length ? links.length : `${inc} of ${links.length}`}</span>
      </button>
      {open && (
        <div className="fx-lgroup__rows">
          {shown.map((l) => <LinkRow key={l.id} cid={cid} fid={fid} l={l} />)}
          {links.length > GROUP_PREVIEW && (
            <button type="button" className="fx-linkbtn ui-small" onClick={() => setAll((a) => !a)}>
              {all ? 'Show fewer' : `Show all ${links.length}`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function LinkRow({ cid, fid, l }: { cid: string; fid: number; l: FindingLink }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const notify = useNotify();
  const invalidate = useInvalidateFindings(cid);
  const patchLocal = (fn: (ls: FindingLink[]) => FindingLink[]) =>
    qc.setQueryData<Finding>(fk.detail(cid, fid), (old) => (old ? { ...old, links: fn(old.links || []) } : old));
  const toggle = useMutation({
    mutationFn: (v: boolean) => coreApi.setLinkIncluded(cid, fid, l.id, v),
    onMutate: (v) => patchLocal((ls) => ls.map((x) => (x.id === l.id ? { ...x, included: v } : x))),
    onError: (e) => { invalidate(); notify({ title: 'Could not update the link', description: errMsg(e), tone: 'alert' }); },
    onSuccess: () => invalidate(),
  });
  const remove = useMutation({
    mutationFn: () => coreApi.deleteLink(cid, fid, l.id),
    onSuccess: () => { patchLocal((ls) => ls.filter((x) => x.id !== l.id)); invalidate(); },
    onError: (e) => notify({ title: 'Could not remove the link', description: errMsg(e), tone: 'alert' }),
  });

  let glyph = <TargetGlyph category={l.item?.category} size={28} />;
  let name: string = l.item?.name || l.label || '';
  let sub: string | null = null;
  let open: (() => void) | null = null;
  if (l.item) {
    sub = displayPath(l.item.vpath);
    open = () => nav(analyseItemHref(cid, l.item_id!));
  } else if (l.artifact) {
    glyph = <span className="fx-glyph fx-glyph--sm" style={{ ['--_c' as string]: 'var(--series-1)' }} aria-hidden="true"><MessageSquare size={14} /></span>;
    const d = (l.artifact.data || {}) as Record<string, unknown>;
    name = d.sender && d.text ? `${d.sender}: ${d.text}` : l.artifact.title || l.label || `Artifact #${l.artifact_id}`;
    sub = `${l.artifact.item_name ?? ''} · ${fmtDate(l.artifact.ts, { seconds: false })}`;
    open = () => nav(analyseItemHref(cid, l.artifact!.item_id));
  } else if (l.entity) {
    glyph = <span className="fx-glyph fx-glyph--sm" style={{ ['--_c' as string]: 'var(--ink)' }} aria-hidden="true"><Fingerprint size={14} /></span>;
    name = l.label || l.entity.display;
    sub = `${l.entity.type.toUpperCase()} · ${fmtNum(l.entity.items ?? 0)} items`;
    open = () => nav(connectionsHref(cid, { entity: l.entity_id! }));
  } else {
    glyph = <span className="fx-glyph fx-glyph--sm" style={{ ['--_c' as string]: 'var(--ink-2)' }} aria-hidden="true"><UserRound size={14} /></span>;
    name = l.label || '—';
  }
  // label carries the reason for auto links (e.g. "shares IBAN …"); show it when it adds information
  const reason = l.label && l.label !== name && l.item ? l.label : null;
  return (
    <div className={cx('fx-link', !l.included && 'is-excluded')}>
      {glyph}
      <button type="button" className="fx-link__body" onClick={open ?? undefined} disabled={!open} title={open ? 'Open' : undefined}>
        <span className="fx-link__name ui-ellipsis">{name}</span>
        {reason && <span className="fx-link__reason ui-small">{reason}</span>}
        {sub && <span className="fx-link__sub ui-small ui-ellipsis">{sub}</span>}
      </button>
      {l.source === 'examiner' && (
        <IconButton size="sm" variant="ghost" label="Remove this link" icon={<X size={14} />} onClick={() => remove.mutate()} disabled={remove.isPending} />
      )}
      <Toggle size="sm" checked={l.included} onChange={(v) => toggle.mutate(v)} aria-label={`Include “${name}” in the report`} />
    </div>
  );
}

// ======================================================================== add related

function AddRelatedDialog({ cid, f, onClose }: { cid: string; f: Finding; onClose: () => void }) {
  const qc = useQueryClient();
  const notify = useNotify();
  const invalidate = useInvalidateFindings(cid);
  const [q, setQ] = useState('');
  const [dq, setDq] = useState('');
  const [note, setNote] = useState('');
  useEffect(() => { const t = setTimeout(() => setDq(q.trim()), 250); return () => clearTimeout(t); }, [q]);
  const res = useQuery<SearchResponse>({
    queryKey: ['case', cid, 'findings-add-related', dq],
    queryFn: ({ signal }) => api.search(cid, { q: dq, page: 1, page_size: 30, facets: false, sort: { field: 'score', dir: 'desc' } }, signal),
    enabled: dq.length > 0,
    meta: { silent: true },
  });
  const linked = new Set((f.links || []).filter((l) => l.source === 'examiner' && l.item_id).map((l) => l.item_id!));
  const add = useMutation({
    mutationFn: (itemId: number) => coreApi.addLink(cid, f.id, { item_id: itemId, label: note.trim() || undefined }),
    onSuccess: (link) => {
      qc.setQueryData<Finding>(fk.detail(cid, f.id), (old) => (old ? { ...old, links: [...(old.links || []), link] } : old));
      invalidate();
      notify({ title: 'Linked to the finding', description: link.item?.name ?? link.label ?? undefined, tone: 'success' });
    },
    onError: (e) => notify({ title: 'Could not add the link', description: errMsg(e), tone: 'alert' }),
  });
  return (
    <Dialog open onClose={onClose} size="lg" title="Add related items" description={<>Search the case and link items to “{f.title}”. Links you add are marked as examiner links in the report.</>}
      footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
      <div className="fx-dlg">
        <SearchField value={q} onChange={setQ} placeholder='Search items — e.g. "AULU5188300" from:laura ext:xlsx' label="Search items" size="lg" autoFocus />
        <input className="fx-input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Why is it related? (optional note shown with the link)" aria-label="Link note" maxLength={500} />
        <div className="fx-addrel ui-scroll">
          {!dq ? <EmptyState size="sm" title="Search to find related items" description="The query language is the same as in Analyse (quotes, from:, to:, ext:, AND/OR)." />
            : res.isLoading ? <Skeleton lines={6} />
            : res.data?.query_error ? <div className="ui-small" style={{ color: 'var(--red-text)' }}>{res.data.query_error}</div>
            : !res.data?.items.length ? <EmptyState size="sm" title="No matching items" />
            : (
              <RowList aria-label="Search results">
                {res.data.items.map((it) => {
                  const done = linked.has(it.id) || it.id === f.item_id;
                  return (
                    <ListRow
                      key={it.id}
                      dense
                      leading={<TargetGlyph category={it.category} size={30} />}
                      title={it.email?.subject || it.name}
                      secondary={displayPath(it.vpath)}
                      metrics={[fmtBytes(it.size), it.custodian || '—']}
                      status={done ? (it.id === f.item_id ? 'THE TARGET' : 'LINKED') : undefined}
                      onClick={() => { if (!done) add.mutate(it.id); }}
                      adornment={!done ? <Chip tone="lavender" size="sm" icon={<Plus size={12} />}>Add</Chip> : undefined}
                    />
                  );
                })}
              </RowList>
            )}
          {res.data && res.data.total > 30 && <div className="ui-small ui-muted">Showing 30 of {fmtNum(res.data.total)} — refine the search.</div>}
        </div>
      </div>
    </Dialog>
  );
}
