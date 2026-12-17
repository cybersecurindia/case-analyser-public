// Route /cases/:caseId/hashsets — hash-set library (shared by all cases), matching this case, and hits.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query';
import { EyeOff, Fingerprint, FolderOpen, Play, ShieldAlert, ShieldCheck, Upload } from 'lucide-react';
import {
  Badge, Button, Card, Dialog, EmptyState, ListRow, MenuButton, PillTabs, RowList, Skeleton, SkeletonGroup, StatNumber, StripedProgress, cx,
} from '../../ui';
import type { SearchFilters } from '../../api/types';
import { qk, useCaseId, useTrackJob } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { bridge, baseName } from '../../lib/desktop';
import { copyText } from '../../lib/clipboard';
import { fmtBytes, fmtNum } from '../../lib/format';
import { HASH_CATEGORIES, HASH_CATEGORY_LABEL, xapi, type HashHits, type HashSet, type LibraryJob } from './api';
import { HashBadge, hashTone } from './HashBadge';
import { PageHeader, fmtDate, useNotify, useTz } from './shared';

const CATEGORY_HELP: Record<string, string> = {
  known_bad: 'Contraband or illicit files (e.g. Project VIC / CAID exports). Hits are flagged in red and raised as an overview insight.',
  alert: 'Files of interest to this investigation (malware, leaked documents, …). Flagged for review.',
  custom: 'Any other reference list. Hits are labelled but not prioritised.',
  known_good: 'Known operating-system and application files (e.g. NSRL). Can be hidden in Analyse to reduce noise.',
};
const FORMATS = 'Plain hash list (MD5 / SHA-1 / SHA-256, one per line), CSV with a hash column, md5sum/sha256sum output, hashdeep, NSRL RDSv3 SQLite or NSRLFile.txt, Project VIC VICS / CAID JSON.';

type PickFile = (title?: string) => Promise<string | null>;
const pickFile = (): PickFile | null => {
  const b = bridge() as unknown as Record<string, unknown> | null;
  const f = b && (b.pick_file ?? b.open_file);
  return typeof f === 'function' ? (f as PickFile).bind(b) : null;
};

function CategoryIcon({ category, size = 38 }: { category: string; size?: number }) {
  const tone = category === 'known_bad' || category === 'alert' ? 'red' : category === 'known_good' ? 'neutral' : 'lavender';
  const Icon = category === 'known_good' ? ShieldCheck : category === 'custom' ? Fingerprint : ShieldAlert;
  return <span className={cx('xa-platform', `xa-tone-${tone}`)} style={{ width: size, height: size }} aria-hidden="true"><Icon size={Math.round(size * 0.46)} strokeWidth={1.9} /></span>;
}

// ------------------------------------------------------------------------------------------- import dialog
function ImportDialog({ open, onClose, onImported }: { open: boolean; onClose: () => void; onImported: (set: HashSet | null) => void }) {
  const notify = useNotify();
  const [path, setPath] = useState('');
  const [name, setName] = useState('');
  const [nameTouched, setNameTouched] = useState(false);
  const [category, setCategory] = useState<string>('known_bad');
  const [description, setDescription] = useState('');
  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<LibraryJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const pathRef = useRef<HTMLInputElement>(null);
  const picker = pickFile();

  useEffect(() => {
    if (!open) return;
    setPath(''); setName(''); setNameTouched(false); setCategory('known_bad'); setDescription('');
    setJobId(null); setJob(null); setError(null); setBusy(false);
  }, [open]);
  useEffect(() => {
    if (!nameTouched && path.trim()) setName(baseName(path.trim().replace(/^"|"$/g, '')).replace(/\.[a-z0-9]{1,6}$/i, ''));
  }, [path, nameTouched]);

  useEffect(() => {
    if (!jobId) return;
    let live = true;
    const tick = async () => {
      try {
        const j = await xapi.hashsetJob(jobId);
        if (!live) return;
        setJob(j);
        if (j.status === 'running' || j.status === 'queued') window.setTimeout(tick, 600);
        else if (j.status === 'done') {
          notify('success', 'Hash set imported', j.message || undefined);
          onImported((j.result as unknown as HashSet) ?? null);
        }
      } catch (e) {
        if (live) setError((e as Error).message);
      }
    };
    void tick();
    return () => { live = false; };
  }, [jobId]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async () => {
    setError(null);
    setBusy(true);
    try {
      const r = await xapi.importHashset({ path: path.trim().replace(/^"|"$/g, ''), name: name.trim(), category, description: description.trim() || undefined });
      setJobId(r.job_id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const running = !!job && (job.status === 'running' || job.status === 'queued');
  const done = job?.status === 'done';
  const failed = job && (job.status === 'failed' || job.status === 'cancelled');
  const stats = (job?.result as { stats?: Record<string, unknown> } | null)?.stats as Record<string, number> | undefined;

  return (
    <Dialog
      open={open}
      onClose={() => { if (!running) onClose(); }}
      dismissible={!running}
      title="Import hash set"
      description="The set is added to the library on this computer and can be matched against any case. The file's SHA-256 is recorded for the chain of custody."
      size="md"
      initialFocus={pathRef as React.RefObject<HTMLElement>}
      footer={
        done ? <Button variant="primary" onClick={onClose}>Done</Button> : (
          <>
            <Button variant="ghost" onClick={onClose} disabled={running}>Cancel</Button>
            <Button variant="primary" leadingIcon={<Upload size={15} />} onClick={submit} loading={busy || running} disabled={!path.trim() || !name.trim() || running}>
              {running ? 'Importing…' : 'Import'}
            </Button>
          </>
        )
      }
    >
      <div className="xa-form">
        <label className="xa-field">
          <span className="xa-field__label">Hash file</span>
          <span className="xa-field__row">
            <input ref={pathRef} className="xa-input ui-mono" value={path} onChange={(e) => setPath(e.target.value)} placeholder={'C:\\HashSets\\ProjectVIC_2026-11.json'} disabled={running || done} spellCheck={false} />
            {picker && (
              <Button leadingIcon={<FolderOpen size={15} />} disabled={running || done} onClick={async () => { const p = await picker('Choose a hash set file'); if (p) setPath(p); }}>Browse…</Button>
            )}
          </span>
          <span className="xa-field__help">{picker ? 'Choose the file, or paste its full path.' : 'Full path of the file on this computer — the analyser service reads it directly.'} {FORMATS}</span>
        </label>
        <label className="xa-field">
          <span className="xa-field__label">Name</span>
          <input className="xa-input" value={name} onChange={(e) => { setName(e.target.value); setNameTouched(true); }} placeholder="Project VIC 2026-11" disabled={running || done} />
        </label>
        <div className="xa-field">
          <span className="xa-field__label" id="xa-cat-l">Category</span>
          <PillTabs
            aria-label="Category"
            size="sm"
            value={category}
            onChange={(v) => { if (!running && !done) setCategory(v); }}
            items={HASH_CATEGORIES.map((c) => ({ id: c, label: HASH_CATEGORY_LABEL[c] }))}
          />
          <span className="xa-field__help">{CATEGORY_HELP[category]}</span>
        </div>
        <label className="xa-field">
          <span className="xa-field__label">Description <span className="ui-muted">(optional)</span></span>
          <textarea className="xa-input xa-textarea" rows={2} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Source, version, who supplied it" disabled={running || done} />
        </label>
        {job && (
          <div className={cx('xa-jobbox', failed && 'is-failed', done && 'is-done')} role="status" aria-live="polite">
            <div className="xa-jobbox__head">
              <span className="ui-small"><b>{done ? 'Imported' : failed ? 'Import failed' : job.phase ? job.phase[0].toUpperCase() + job.phase.slice(1) : 'Starting'}</b>{job.message ? ` — ${job.message}` : ''}</span>
              {job.total > 0 && !done && <span className="ui-small ui-tnum ui-muted">{fmtNum(job.done)} / {fmtNum(job.total)}</span>}
            </div>
            {!done && !failed && <StripedProgress value={job.total > 0 ? (job.done / job.total) * 100 : undefined} tone="cyan" height={14} label="Import progress" />}
            {done && stats && (
              <div className="xa-jobbox__stats ui-small ui-tnum">
                {Object.entries(stats).filter(([, v]) => typeof v === 'number').slice(0, 6).map(([k, v]) => <span key={k}><span className="ui-muted">{k.replace(/_/g, ' ')}</span> {fmtNum(v)}</span>)}
              </div>
            )}
          </div>
        )}
        {error && <div className="xa-error" role="alert">{error}</div>}
      </div>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------- page
export function HashSetsPage() {
  useTz();
  const cid = useCaseId();
  const nav = useNavigate();
  const qc = useQueryClient();
  const notify = useNotify();
  const [importOpen, setImportOpen] = useState(false);
  const [confirmDel, setConfirmDel] = useState<HashSet | null>(null);
  const [cat, setCat] = useState<string>('all');
  const [setFilter, setSetFilter] = useState<string | null>(null);
  const [matchJob, setMatchJob] = useState<number | null>(null);

  const sets = useQuery({ queryKey: ['x-hashsets'], queryFn: xapi.hashsets });
  const summary = useQuery({ queryKey: qk.sub(cid, 'x-hash-hits', 'summary'), queryFn: () => xapi.hashHits(cid, { page_size: 1 }) });
  const hits = useInfiniteQuery({
    queryKey: qk.sub(cid, 'x-hash-hits', cat, setFilter),
    queryFn: ({ pageParam }) => xapi.hashHits(cid, { category: cat === 'all' ? undefined : cat, set_uid: setFilter ?? undefined, page: pageParam, page_size: 50 }),
    initialPageParam: 1,
    getNextPageParam: (last: HashHits, all) => (all.reduce((n, p) => n + p.items.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const job = useTrackJob(matchJob);
  const jobActive = job.data && (job.data.status === 'running' || job.data.status === 'queued');

  useEffect(() => {
    const j = job.data;
    if (!j || !matchJob) return;
    if (j.status === 'done') {
      notify('success', 'Matching finished', j.message || undefined);
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'x-hash-hits') });
      qc.invalidateQueries({ queryKey: qk.sub(cid, 'search') });
      setMatchJob(null);
    } else if (j.status === 'failed' || j.status === 'cancelled') {
      notify('alert', 'Matching failed', j.message || undefined);
      setMatchJob(null);
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  const match = async (uids?: string[]) => {
    try {
      const r = await xapi.matchHashsets(cid, uids);
      setMatchJob(r.job_id);
    } catch (e) {
      notify('alert', 'Could not start matching', (e as Error).message);
    }
  };
  const remove = async (s: HashSet) => {
    try {
      await xapi.deleteHashset(s.uid);
      notify('success', `Deleted '${s.name}' from the library`, 'Hits already recorded in cases are kept.');
      qc.invalidateQueries({ queryKey: ['x-hashsets'] });
    } catch (e) {
      notify('alert', 'Delete failed', (e as Error).message);
    }
    setConfirmDel(null);
  };

  const lib = sets.data ?? [];
  const totalHashes = lib.reduce((n, s) => n + (s.entry_count || 0), 0);
  const hitSets = summary.data?.sets ?? [];
  const byCat = useMemo(() => {
    const m = new Map<string, { items: number; sets: typeof hitSets }>();
    for (const s of hitSets) {
      const e = m.get(s.category) ?? { items: 0, sets: [] };
      e.items += s.items; // per-set counts; an item hit by two sets of one category counts twice (shown as "matches")
      e.sets.push(s);
      m.set(s.category, e);
    }
    return m;
  }, [hitSets]);
  const libByCat = useMemo(() => {
    const m = new Map<string, number>();
    lib.forEach((s) => m.set(s.category, (m.get(s.category) ?? 0) + 1));
    return m;
  }, [lib]);
  const cats = HASH_CATEGORIES.filter((c) => c === 'known_bad' || c === 'known_good' || byCat.has(c) || libByCat.has(c));
  const hitRows = hits.data?.pages.flatMap((p) => p.items) ?? [];
  const hitTotal = hits.data?.pages[0]?.total ?? 0;
  const lastMatched = hitSets.reduce<string | null>((a, s) => { const t = (s as { matched_at?: string | null }).matched_at ?? null; return t && (!a || t > a) ? t : a; }, null);

  return (
    <div className="xa-page ui-scroll">
      <PageHeader
        title="Hash sets"
        subtitle={<>Reference hash libraries shared by all cases on this computer · {fmtNum(lib.length)} {lib.length === 1 ? 'set' : 'sets'} · {fmtNum(totalHashes)} hashes{lastMatched ? <> · last matched {fmtDate(lastMatched)}</> : null}</>}
        actions={
          <>
            <Button leadingIcon={<Upload size={15} />} onClick={() => setImportOpen(true)}>Import hash set…</Button>
            <Button variant="primary" leadingIcon={<Play size={15} />} onClick={() => match()} loading={!!jobActive} disabled={!lib.length || !!jobActive}>Match against this case</Button>
          </>
        }
      />

      {matchJob && job.data && (
        <Card variant="raised" padding="sm" className="xa-jobcard" aria-live="polite">
          <div className="xa-jobbox__head">
            <span className="ui-small"><b>Matching this case</b>{job.data.message ? ` — ${job.data.message}` : ''}</span>
            {job.data.total > 0 && <span className="ui-small ui-tnum ui-muted">{fmtNum(job.data.done)} / {fmtNum(job.data.total)}</span>}
          </div>
          <StripedProgress value={job.data.total > 0 ? (job.data.done / job.data.total) * 100 : undefined} tone="lime" height={14} label="Matching progress" />
        </Card>
      )}

      <div className="xa-hitcards">
        {cats.map((c) => {
          const e = byCat.get(c);
          const tone = c === 'known_bad' ? 'bad' : c === 'alert' ? 'alert' : c === 'known_good' ? 'good' : 'custom';
          const items = e?.items ?? 0;
          return (
            <Card
              key={c}
              className={cx('xa-hitcard', `xa-hitcard--${tone}`, items > 0 && 'has-hits')}
              eyebrow={HASH_CATEGORY_LABEL[c]}
              title={undefined}
              action={items > 0 ? (
                <Button size="sm" variant="secondary" onClick={() => nav(analyseHref(cid, { q: `hash:${c}` }))}>Open in Analyse</Button>
              ) : undefined}
            >
              <StatNumber value={fmtNum(items)} size="l" label={items === 1 ? 'item matched' : 'items matched'} labelPosition="right" />
              <div className="xa-hitcard__sets ui-small">
                {e?.sets.length ? e.sets.map((s) => (
                  <button key={s.set_uid} type="button" className="xa-hitcard__set" onClick={() => { setCat(c); setSetFilter(s.set_uid); }}>
                    <span className="ui-ellipsis">{s.set_name}</span><span className="ui-tnum">{fmtNum(s.items)}</span>
                  </button>
                )) : <span className="ui-muted">{libByCat.get(c) ? `No matches in ${libByCat.get(c)} ${libByCat.get(c) === 1 ? 'set' : 'sets'}` : 'No sets in the library'}</span>}
              </div>
            </Card>
          );
        })}
      </div>

      <div className="xa-hs-grid">
        <Card title="Library" subtitle="Imported sets are read-only; cases keep a snapshot of every hit." padding="md" className="xa-hs-lib">
          {sets.isLoading ? (
            <SkeletonGroup label="Loading library">{[0, 1, 2].map((i) => <div key={i} className="xa-skelrow"><Skeleton variant="circle" width={38} height={38} /><Skeleton lines={2} /></div>)}</SkeletonGroup>
          ) : !lib.length ? (
            <EmptyState icon={<Fingerprint size={22} />} title="No hash sets yet" description="Import a known-bad list (e.g. Project VIC / CAID) or a known-good reference set (NSRL)." actions={<Button size="sm" variant="primary" onClick={() => setImportOpen(true)}>Import hash set…</Button>} />
          ) : (
            <RowList aria-label="Hash sets in the library">
              {lib.map((s) => {
                const t = hashTone(s.category);
                return (
                  <ListRow
                    key={s.uid}
                    dense
                    selected={setFilter === s.uid}
                    leading={<CategoryIcon category={s.category} />}
                    title={s.name}
                    badge={<Badge tone={t.tone} variant={t.variant} size="sm">{HASH_CATEGORY_LABEL[s.category] ?? s.category}</Badge>}
                    metrics={[
                      <span key="n">{fmtNum(s.entry_count)} hashes</span>,
                      <span key="m" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
                        <MenuButton
                          label={`Actions for ${s.name}`}
                          size="sm"
                          variant="ghost"
                          items={[
                            { id: 'match', label: 'Match this set against the case', onSelect: () => match([s.uid]) },
                            { id: 'hits', label: 'Show hits of this set', onSelect: () => { setCat('all'); setSetFilter(s.uid); } },
                            { id: 'sha', label: 'Copy source file SHA-256', disabled: !s.source_sha256, description: s.source_sha256 ? `${s.source_sha256.slice(0, 16)}…` : undefined, onSelect: () => { void copyText(s.source_sha256 || '').then((ok) => ok && notify('success', 'SHA-256 copied')); } },
                            { type: 'separator' },
                            { id: 'del', label: 'Delete from library…', danger: true, onSelect: () => setConfirmDel(s) },
                          ]}
                        />
                      </span>,
                    ]}
                    secondary={<span className="ui-mono ui-ellipsis xa-path" title={s.source_file || ''}>{s.source_file || '—'}</span>}
                    tertiary={<span className="ui-ellipsis">{s.description || `${(s.format || 'hash list').replace(/_/g, ' ')}${s.source_size ? ` · ${fmtBytes(s.source_size)}` : ''}`}</span>}
                    status={s.imported_at ? `Imported ${fmtDate(s.imported_at, { seconds: false, zone: false })}${s.imported_by ? ` · ${s.imported_by}` : ''}` : undefined}
                    onClick={() => setSetFilter((f) => (f === s.uid ? null : s.uid))}
                  />
                );
              })}
            </RowList>
          )}
        </Card>

        <Card
          title="Hits in this case"
          subtitle={hitTotal ? `${fmtNum(hitTotal)} ${hitTotal === 1 ? 'item' : 'items'}${setFilter ? ` in ${lib.find((s) => s.uid === setFilter)?.name ?? hitSets.find((s) => s.set_uid === setFilter)?.set_name ?? 'one set'}` : ''} · click to open in Analyse` : 'Items whose hash appears in a library set'}
          action={setFilter ? <Button size="sm" variant="ghost" onClick={() => setSetFilter(null)}>All sets</Button> : undefined}
          className="xa-hs-hits"
        >
          <PillTabs
            aria-label="Hit category"
            size="sm"
            value={cat}
            onChange={(v) => { setCat(v); setSetFilter(null); }}
            items={[{ id: 'all', label: 'All' }, ...cats.map((c) => ({ id: c, label: HASH_CATEGORY_LABEL[c], count: byCat.get(c)?.items ?? 0 }))]}
          />
          {hits.isLoading ? (
            <SkeletonGroup label="Loading hits">{[0, 1, 2].map((i) => <div key={i} className="xa-skelrow"><Skeleton lines={2} /></div>)}</SkeletonGroup>
          ) : !hitRows.length ? (
            <EmptyState size="sm" icon={<ShieldCheck size={20} />} title="No hits" description={lib.length ? 'No item of this case matches the selected sets. Run “Match against this case” after importing new sets.' : 'Import a hash set, then match it against this case.'} />
          ) : (
            <RowList aria-label="Items matching hash sets">
              {hitRows.map((it) => (
                <ListRow
                  key={it.id}
                  dense
                  title={it.name}
                  badge={<HashBadge hits={it.hash_hits ?? []} />}
                  metrics={[fmtBytes(it.size), it.custodian || '—']}
                  secondary={<span className="ui-mono ui-ellipsis xa-path" title={it.vpath}>{it.vpath}</span>}
                  tertiary={<span className="ui-ellipsis">{(it.hash_hits ?? []).map((h) => `${h.set_name}${(h as { matched_on?: string }).matched_on ? ` (${(h as { matched_on?: string }).matched_on?.toUpperCase()})` : ''}${h.label ? ` — ${h.label}` : ''}`).join(' · ')}</span>}
                  status={it.category}
                  onClick={() => nav(analyseHref(cid, { item: it.id }))}
                />
              ))}
            </RowList>
          )}
          {hits.hasNextPage && <div className="xa-center"><Button size="sm" onClick={() => hits.fetchNextPage()} loading={hits.isFetchingNextPage}>Load more</Button></div>}
        </Card>
      </div>

      <Card variant="nested" className="xa-knowngood" padding="md">
        <div className="xa-knowngood__body">
          <span className="xa-knowngood__icon" aria-hidden="true"><EyeOff size={18} /></span>
          <div>
            <div className="xa-knowngood__title">Hide known-good in Analyse</div>
            <p className="ui-small ui-muted">
              Files matching a <b>known-good</b> set (operating-system and application files such as NSRL) carry no evidential value in most cases.
              In Analyse, turn on the <b>Hide known-good</b> filter to remove them from the results, or search <code className="ui-mono">hash:known_good</code> to
              list them. <code className="ui-mono">hash:known_bad</code> lists contraband matches. Hidden items stay in the case and in every export.
            </p>
          </div>
          <div className="xa-knowngood__actions">
            <Button size="sm" onClick={() => nav(analyseHref(cid, { filters: { hide_known_good: true } as SearchFilters }))}>Analyse without known-good</Button>
            <Button size="sm" variant="ghost" onClick={() => nav(analyseHref(cid, { q: 'hash:known_good' }))}>List known-good items</Button>
          </div>
        </div>
      </Card>

      <ImportDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={() => { qc.invalidateQueries({ queryKey: ['x-hashsets'] }); }}
      />
      <Dialog
        open={!!confirmDel}
        onClose={() => setConfirmDel(null)}
        title={`Delete '${confirmDel?.name ?? ''}'?`}
        description="The set is removed from the library on this computer (for all cases). Hits already recorded in cases are kept as a snapshot. The deletion is recorded in the library audit log."
        size="sm"
        footer={<><Button variant="ghost" onClick={() => setConfirmDel(null)}>Cancel</Button><Button variant="danger" onClick={() => confirmDel && remove(confirmDel)}>Delete set</Button></>}
      />
    </div>
  );
}
