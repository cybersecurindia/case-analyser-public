// Route /cases/:caseId/raw-search — RAW search of disk images (X-Ways / EnCase "physical / logical search"): the bytes
// of the whole image, or chosen areas of chosen volumes (allocated, unallocated, file slack, everything) and the media
// outside every partition, independent of the file index. Terms: text in several encodings at once (ASCII/Latin-1,
// UTF-8, UTF-16LE/BE — Indic scripts via UTF-8 / UTF-16), regular expressions, hex patterns with ?? wildcards.
// Hits list with location badges (file / deleted / slack / unallocated / outside …), hex + text preview read live
// from the image (context SHA-256 verified), open the owning item, bookmark as a finding, carve around the hit,
// CSV / Excel export. Backend: analyser/features/rawsearch.py. Read-only cases: viewing only.
import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import {
  Binary, Bookmark, ExternalLink, FileSpreadsheet, FileText, Lock, Play, Plus, Scissors, ShieldCheck, ShieldX, Square, Trash2, X,
} from 'lucide-react';
import { Badge, Button, Card, Checkbox, EmptyState, IconButton, PillSelect, Skeleton, cx } from '../../ui';
import { api } from '../../api/client';
import { useCaseDetail, useCaseId, useDebounced, useTrackJob } from '../../lib/hooks';
import { fmtBytes, fmtNum } from '../../lib/format';
import { analyseHref } from '../../lib/searchState';
import { toast } from '../../components/ui';
import { Page, PageHead, Pager, TextInput } from '../../pages/screenKit';
import {
  AREA_LABEL, ENC_LABEL, LOCATION_INFO, downloadHits, rsApi, rsKey,
  type RsArea, type RsEncoding, type RsEvidence, type RsHit, type RsLocation, type RsRun, type RsScope, type RsTerm, type RsTermType,
} from './api';
import './rawsearch.css';

const PAGE = 200;
const ENCODINGS: RsEncoding[] = ['latin1', 'utf8', 'utf16le', 'utf16be'];
const AREAS: RsArea[] = ['all', 'allocated', 'unallocated', 'slack'];
const TYPE_OPTS: { value: RsTermType; label: string }[] = [{ value: 'literal', label: 'Text' }, { value: 'regex', label: 'GREP / regex' }, { value: 'hex', label: 'Hex' }];
const hex = (n: number | null | undefined) => (n == null ? '—' : `0x${n.toString(16).toUpperCase()}`);
const newTerm = (): RsTerm => ({ term: '', type: 'literal', encodings: ['latin1', 'utf8', 'utf16le'], case_sensitive: false, whole_word: false });
const errMsg = (e: unknown) => (e as Error)?.message || String(e);

export function LocationBadge({ loc, fragmented }: { loc: RsLocation; fragmented?: boolean }) {
  const i = LOCATION_INFO[loc] || LOCATION_INFO.volume;
  return (
    <span className="rs-badges">
      <Badge size="sm" tone={i.tone} variant="soft" title={i.hint} data-testid="loc-badge">{i.label}</Badge>
      {fragmented ? <Badge size="sm" tone="info" variant="outline" title="Found across two non-adjacent data runs of the file (logical search)">Fragmented</Badge> : null}
    </span>
  );
}

// ------------------------------------------------------------------ search form
function TermRow({ t, onChange, onRemove, canRemove }: { t: RsTerm; onChange: (t: RsTerm) => void; onRemove: () => void; canRemove: boolean }) {
  return (
    <li className="rs-term" data-testid="term-row">
      <TextInput value={t.term} placeholder={t.type === 'hex' ? '4D 5A ?? 00' : t.type === 'regex' ? '[6-9][0-9]{9}' : 'Search term (any script)'}
        onChange={(e) => onChange({ ...t, term: e.target.value })} aria-label="Search term" className={cx(t.type !== 'literal' && 'ui-mono')} />
      <PillSelect size="sm" label="Term type" value={t.type} options={TYPE_OPTS} onChange={(v) => onChange({ ...t, type: v })} />
      {t.type !== 'hex' && <Checkbox checked={t.case_sensitive} onChange={(v) => onChange({ ...t, case_sensitive: v })} label="Match case" />}
      {t.type !== 'hex' && <Checkbox checked={t.whole_word} onChange={(v) => onChange({ ...t, whole_word: v })} label="Whole word" />}
      {canRemove && <IconButton size="sm" variant="ghost" label="Remove term" icon={<X size={14} />} onClick={onRemove} />}
    </li>
  );
}

function ScopePicker({ ev, scope, setScope }: { ev: RsEvidence; scope: RsScope; setScope: (s: RsScope) => void }) {
  const vols = scope.volumes || {};
  const toggle = (vid: string, a: RsArea, on: boolean) => {
    const cur = new Set(vols[vid] || []);
    if (on) cur.add(a); else cur.delete(a);
    setScope({ ...scope, volumes: { ...vols, [vid]: AREAS.filter((x) => cur.has(x)) } });
  };
  return (
    <div className="rs-scope">
      <div className="rs-scope__modes" role="radiogroup" aria-label="Search scope">
        <label><input type="radio" checked={scope.mode === 'physical'} onChange={() => setScope({ mode: 'physical' })} /> Physical — the entire image ({fmtBytes(ev.media_size)})</label>
        <label><input type="radio" checked={scope.mode === 'areas'} onChange={() => setScope({ mode: 'areas', volumes: {}, outside: false })} /> Chosen volumes / areas</label>
      </div>
      {scope.mode === 'areas' && (
        <table className="rs-scope__table">
          <thead><tr><th>Volume</th>{AREAS.map((a) => <th key={a}>{AREA_LABEL[a]}</th>)}</tr></thead>
          <tbody>
            {ev.volumes.map((v) => (
              <tr key={v.id}>
                <td><b>{v.name || v.id}</b> <span className="rs-faint">{fmtBytes(v.size)}{v.encrypted ? ` · ${v.encrypted}${v.unlocked ? '' : ' (locked)'}` : ''}</span></td>
                {AREAS.map((a) => <td key={a}><Checkbox aria-label={`${v.id} ${AREA_LABEL[a]}`} checked={(vols[v.id] || []).includes(a)} onChange={(on) => toggle(v.id, a, on)} /></td>)}
              </tr>
            ))}
            <tr>
              <td><b>Outside partitions</b> <span className="rs-faint">{fmtBytes(ev.outside_bytes)} — gaps and unpartitioned space</span></td>
              <td colSpan={4}><Checkbox aria-label="Outside partitions" checked={!!scope.outside} onChange={(on) => setScope({ ...scope, outside: on })} /></td>
            </tr>
          </tbody>
        </table>
      )}
    </div>
  );
}

function SearchForm({ cid, evs, readOnly, onStarted }: { cid: string; evs: RsEvidence[]; readOnly: boolean; onStarted: (rid: number) => void }) {
  const [evId, setEvId] = useState<number | null>(evs.find((e) => e.available)?.evidence_id ?? evs[0]?.evidence_id ?? null);
  const [terms, setTerms] = useState<RsTerm[]>([newTerm()]);
  const [encs, setEncs] = useState<RsEncoding[]>(['latin1', 'utf8', 'utf16le']);
  const [scope, setScope] = useState<RsScope>({ mode: 'physical' });
  const [fragments, setFragments] = useState(true);
  const [maxHits, setMaxHits] = useState('100000');
  const ev = evs.find((e) => e.evidence_id === evId);
  const valid = terms.filter((t) => t.term.trim());
  const start = useMutation({
    mutationFn: () => rsApi.start(cid, {
      evidence_id: evId!, terms: valid.map((t) => ({ ...t, encodings: encs })), scope,
      options: { fragments, max_hits: Number(maxHits) || 100000 },
    }),
    onSuccess: (r) => { toast('success', 'Raw search started', `Search #${r.run_id}`); onStarted(r.run_id); },
    onError: (e) => toast('error', 'Raw search not started', errMsg(e)),
  });
  return (
    <Card padding="md" className="rs-form" data-testid="rs-form">
      <div className="rs-row">
        <label className="rs-lbl" htmlFor="rs-ev">Disk image</label>
        <select id="rs-ev" className="rs-select" value={evId ?? ''} onChange={(e) => { setEvId(Number(e.target.value)); setScope({ mode: 'physical' }); }}>
          {evs.map((e) => <option key={e.evidence_id} value={e.evidence_id}>{e.label} — {e.image_path}{e.available ? '' : ' (not available)'}</option>)}
        </select>
      </div>
      {ev && !ev.available && <p className="rs-warn">The image file is not reachable at {ev.image_path}. Attach the evidence drive to search it.</p>}
      <div className="rs-lbl">Terms <span className="rs-faint">— each term is searched in every chosen encoding</span></div>
      <ul className="rs-terms">
        {terms.map((t, i) => (
          <TermRow key={i} t={t} canRemove={terms.length > 1} onChange={(n) => setTerms(terms.map((x, j) => (j === i ? n : x)))} onRemove={() => setTerms(terms.filter((_, j) => j !== i))} />
        ))}
      </ul>
      <Button size="sm" variant="ghost" leadingIcon={<Plus size={14} />} onClick={() => setTerms([...terms, newTerm()])}>Add term</Button>
      <div className="rs-row rs-encs" role="group" aria-label="Encodings">
        <span className="rs-lbl">Encodings</span>
        {ENCODINGS.map((e) => <Checkbox key={e} label={ENC_LABEL[e]} checked={encs.includes(e)} onChange={(on) => setEncs(on ? ENCODINGS.filter((x) => x === e || encs.includes(x)) : encs.filter((x) => x !== e))} />)}
        <span className="rs-faint">Hindi / Indic text: UTF-8 and UTF-16. Hex patterns ignore encodings.</span>
      </div>
      {ev && <ScopePicker ev={ev} scope={scope} setScope={setScope} />}
      <div className="rs-row">
        <Checkbox checked={fragments} onChange={setFragments} label="Also find terms split across fragments of a file (logical search at data-run junctions)" />
        <label className="rs-lbl" htmlFor="rs-max">Hit limit</label>
        <TextInput id="rs-max" className="rs-num" inputMode="numeric" value={maxHits} onChange={(e) => setMaxHits(e.target.value.replace(/\D/g, ''))} />
      </div>
      <div className="rs-row">
        {readOnly
          ? <Badge tone="info" variant="soft" icon={<Lock size={12} />}>Read-only case — a raw search writes its hit list into the case, so it can only be run in the original case</Badge>
          : <Button variant="primary" leadingIcon={<Play size={14} />} loading={start.isPending}
              disabled={!ev?.available || !valid.length || !encs.length || (scope.mode === 'areas' && !Object.values(scope.volumes || {}).some((a) => a.length) && !scope.outside)}
              onClick={() => start.mutate()} data-testid="rs-run">Search</Button>}
        <span className="rs-faint">Searches the bytes of the image, independent of the file index; evidence is opened read-only.</span>
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ preview pane
function HexView({ hexStr, start, hitStart, hitLen }: { hexStr: string; start: number; hitStart: number; hitLen: number }) {
  const bytes = useMemo(() => { const out: number[] = []; for (let i = 0; i < hexStr.length; i += 2) out.push(parseInt(hexStr.slice(i, i + 2), 16)); return out; }, [hexStr]);
  const rows: JSX.Element[] = [];
  const first = start - (start % 16);
  for (let r = first; r < start + bytes.length; r += 16) {
    const cells: JSX.Element[] = [];
    const chars: JSX.Element[] = [];
    for (let k = 0; k < 16; k++) {
      const abs = r + k;
      const i = abs - start;
      const inHit = i >= hitStart && i < hitStart + hitLen;
      const b = i >= 0 && i < bytes.length ? bytes[i] : null;
      cells.push(<span key={k} className={cx('rs-hx', inHit && 'is-hit')}>{b == null ? '  ' : b.toString(16).padStart(2, '0')}</span>);
      chars.push(<span key={k} className={cx('rs-ch', inHit && 'is-hit')}>{b == null ? ' ' : b >= 32 && b < 127 ? String.fromCharCode(b) : '·'}</span>);
    }
    rows.push(<div key={r} className="rs-hexrow"><span className="rs-off">{r.toString(16).toUpperCase().padStart(10, '0')}</span><span className="rs-hexcells">{cells}</span><span className="rs-chars">{chars}</span></div>);
  }
  return <div className="rs-hex ui-mono" data-testid="rs-hex">{rows}</div>;
}

function HitPane({ cid, hit, readOnly, onClose }: { cid: string; hit: RsHit; readOnly: boolean; onClose: () => void }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const ctx = useQuery({ queryKey: rsKey(cid, 'context', hit.id), queryFn: () => rsApi.context(cid, hit.id), retry: false });
  const bm = useMutation({
    mutationFn: () => rsApi.bookmark(cid, hit.id),
    onSuccess: (f) => { toast('success', 'Added to findings', f.title); qc.invalidateQueries({ queryKey: rsKey(cid) }); },
    onError: (e) => toast('error', 'Bookmark failed', errMsg(e)),
  });
  const carve = useMutation({
    mutationFn: () => rsApi.carve(cid, hit.id),
    onSuccess: (r) => toast('success', `Saved ${r.saved.length} file(s) under exports/`, r.covering.length
      ? `Carved object(s) covering the hit: ${r.covering.map((c) => `${c.type} at ${c.offset} (${fmtBytes(c.length)})`).join(', ')}`
      : `No carvable object covers the hit; the window ${r.window.start}–${r.window.end} was saved.`),
    onError: (e) => toast('error', 'Carve failed', errMsg(e)),
  });
  const kv: [string, React.ReactNode][] = [
    ['Term', <><b>{hit.term}</b> <span className="rs-faint">({hit.encoding})</span></>],
    ['Location', <><LocationBadge loc={hit.location} fragmented={!!hit.fragmented} /> {hit.label}</>],
    ['Owner', hit.owner_path ? <span className="ui-mono">{hit.owner_path}{hit.owner_stream ? `:${hit.owner_stream}` : ''}</span> : '—'],
    ['Offset in file', hit.logical_offset != null ? `${fmtNum(hit.logical_offset)} (${hex(hit.logical_offset)})` : '—'],
    ['Media offset', hit.media_offset != null ? `${fmtNum(hit.media_offset)} (${hex(hit.media_offset)}) · sector ${fmtNum(hit.sector)}` : '—'],
    ['Volume', hit.volume_id ? `${hit.volume_id}${hit.fs_type ? ` (${hit.fs_type})` : ''} · offset ${fmtNum(hit.volume_offset)} (${hex(hit.volume_offset)})` : '—'],
    ['Continues into', hit.spans || '—'],
    ['Context SHA-256', <span className="ui-mono rs-hash">{hit.context_sha256}</span>],
  ];
  return (
    <Card padding="md" className="rs-pane" data-testid="rs-pane">
      <div className="rs-pane__head">
        <b>Hit #{hit.id}</b>
        {ctx.data?.verified === true && <Badge size="sm" tone="success" variant="soft" icon={<ShieldCheck size={12} />} title="The ±256 bytes around the hit still have the SHA-256 recorded at search time">Context verified</Badge>}
        {ctx.data?.verified === false && <Badge size="sm" tone="alert" variant="soft" icon={<ShieldX size={12} />}>Context changed</Badge>}
        <IconButton size="sm" variant="ghost" label="Close preview" icon={<X size={14} />} onClick={onClose} className="rs-push" />
      </div>
      <dl className="rs-kv">{kv.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      <div className="rs-actions">
        <Button size="sm" variant="secondary" leadingIcon={<ExternalLink size={13} />} disabled={hit.owner_item_id == null}
          title={hit.owner_item_id == null ? 'No indexed item owns these bytes' : 'Open the owning item'}
          onClick={() => nav(analyseHref(cid, { filters: { ids: [hit.owner_item_id!] }, item: hit.owner_item_id! }))}>Open item</Button>
        <Button size="sm" variant="secondary" leadingIcon={<Bookmark size={13} />} disabled={readOnly || !!hit.finding_id} loading={bm.isPending} onClick={() => bm.mutate()}>
          {hit.finding_id ? `Finding #${hit.finding_id}` : 'Bookmark hit'}</Button>
        <Button size="sm" variant="secondary" leadingIcon={<Scissors size={13} />} disabled={readOnly} loading={carve.isPending} onClick={() => carve.mutate()}
          title="Look for a carvable file (JPEG, PDF, ZIP …) that covers the hit; save it and a 5 MiB window under exports/">Carve around hit</Button>
      </div>
      {ctx.isLoading && <Skeleton height={160} />}
      {ctx.error && <p className="rs-warn">Preview unavailable: {errMsg(ctx.error)}</p>}
      {ctx.data && <>
        <div className="rs-text" data-testid="rs-text">{ctx.data.text}</div>
        <HexView hexStr={ctx.data.hex} start={ctx.data.start} hitStart={ctx.data.hit_start} hitLen={ctx.data.hit_length} />
        {ctx.data.note && <p className="rs-faint">{ctx.data.note}</p>}
        <p className="rs-faint">Offsets in the hex view are {hit.source === 'media' ? 'media' : `volume ${hit.source}`} offsets. Read live from the image.</p>
      </>}
    </Card>
  );
}

// ------------------------------------------------------------------ results
function RunResults({ cid, run, readOnly }: { cid: string; run: RsRun; readOnly: boolean }) {
  const [loc, setLoc] = useState<string>('');
  const [term, setTerm] = useState<string>('');
  const [q, setQ] = useState('');
  const dq = useDebounced(q, 300);
  const [page, setPage] = useState(1);
  const [sel, setSel] = useState<RsHit | null>(null);
  useEffect(() => { setPage(1); setSel(null); }, [run.id, loc, term, dq]);
  const query = { location: loc || undefined, term_idx: term === '' ? undefined : term, q: dq || undefined, page, page_size: PAGE };
  const hits = useQuery({ queryKey: rsKey(cid, 'hits', run.id, query), queryFn: () => rsApi.hits(cid, run.id, query), enabled: run.status === 'done' });
  const terms = run.params.terms || [];
  const st = run.stats || {};
  const byLoc = run.by_location || {};
  const exp = (format: 'csv' | 'xlsx') => downloadHits(cid, run.id, format, query)
    .then((sha) => toast('success', `Exported ${format.toUpperCase()}`, sha ? `SHA-256 ${sha.slice(0, 16)}… (recorded in the audit log)` : undefined))
    .catch((e) => toast('error', 'Export failed', errMsg(e)));
  return (
    <div className="rs-results">
      <div className="rs-summary">
        <b>{fmtNum(run.hit_count)} hit(s)</b>
        {run.truncated ? <Badge size="sm" tone="warn" variant="soft">Truncated at the hit limit</Badge> : null}
        <span className="rs-faint">{fmtBytes(st.bytes)} searched{st.seconds != null ? ` in ${st.seconds} s` : ''}{st.mb_per_s ? ` · ${fmtNum(Math.round(st.mb_per_s))} MB/s` : ''}{st.fragment_hits ? ` · ${st.fragment_hits} across fragments` : ''} · {run.engine}</span>
        <span className="rs-push" />
        <Button size="sm" variant="ghost" leadingIcon={<FileText size={13} />} onClick={() => exp('csv')}>CSV</Button>
        <Button size="sm" variant="ghost" leadingIcon={<FileSpreadsheet size={13} />} onClick={() => exp('xlsx')}>Excel</Button>
      </div>
      {!!st.skipped?.length && <p className="rs-faint">Not searched: {st.skipped.map((s) => `“${terms[s.term_idx]?.term}” in ${ENC_LABEL[s.encoding as RsEncoding] || s.encoding} (${s.reason})`).join('; ')}</p>}
      {!!st.read_errors?.length && <p className="rs-warn">{st.read_errors.length} unreadable area(s) were skipped (see the Excel export source sheet / audit log).</p>}
      <div className="rs-filters" role="group" aria-label="Filter hits by location">
        <button type="button" className={cx('rs-chip', !loc && 'is-on')} onClick={() => setLoc('')}>All <span className="rs-faint">{fmtNum(run.hit_count)}</span></button>
        {(Object.keys(LOCATION_INFO) as RsLocation[]).filter((l) => byLoc[l]).map((l) => (
          <button type="button" key={l} className={cx('rs-chip', loc === l && 'is-on')} onClick={() => setLoc(loc === l ? '' : l)} title={LOCATION_INFO[l].hint} data-testid={`chip-${l}`}>
            {LOCATION_INFO[l].label} <span className="rs-faint">{fmtNum(byLoc[l])}</span>
          </button>
        ))}
        <PillSelect size="sm" label="Term" value={term} onChange={setTerm} options={[{ value: '', label: 'All terms' }, ...terms.map((t, i) => ({ value: String(i), label: t.term }))]} />
        <TextInput className="rs-q" placeholder="Filter owner / text…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Filter hits" />
      </div>
      <div className={cx('rs-split', sel && 'has-pane')}>
        <div className="rs-tablewrap">
          {hits.isLoading ? <Skeleton height={200} /> : (hits.data?.hits.length ?? 0) === 0 ? (
            <EmptyState size="sm" icon={<Binary size={20} />} title="No hits" description="Nothing matched in the searched area with these filters." />
          ) : (
            <table className="rs-table" data-testid="rs-hits">
              <thead><tr><th>#</th><th>Term</th><th>Enc.</th><th>Location</th><th>Owner / detail</th><th>Sector</th><th>Offset</th><th>Preview</th></tr></thead>
              <tbody>
                {hits.data!.hits.map((h) => (
                  <tr key={h.id} className={cx(sel?.id === h.id && 'is-sel')} onClick={() => setSel(h)} tabIndex={0} onKeyDown={(e) => { if (e.key === 'Enter') setSel(h); }} data-testid="rs-hit">
                    <td className="ui-tnum">{h.id}</td>
                    <td>{h.term}</td>
                    <td className="rs-faint">{h.encoding}</td>
                    <td><LocationBadge loc={h.location} fragmented={!!h.fragmented} /></td>
                    <td className="rs-owner" title={h.label || ''}>{h.owner_path ? <span className="ui-mono">{h.owner_path}{h.owner_stream ? `:${h.owner_stream}` : ''}</span> : <span className="rs-faint">{h.label}</span>}</td>
                    <td className="ui-tnum">{h.sector ?? '—'}</td>
                    <td className="ui-mono">{hex(h.media_offset ?? h.offset)}</td>
                    <td className="rs-prev"><span className="rs-faint">{h.preview_before.slice(-24)}</span><mark>{h.preview_hit}</mark><span className="rs-faint">{h.preview_after.slice(0, 24)}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {hits.data && hits.data.total > PAGE && <Pager page={page} pageSize={PAGE} total={hits.data.total} onPage={setPage} />}
        </div>
        {sel && <HitPane cid={cid} hit={sel} readOnly={readOnly} onClose={() => setSel(null)} />}
      </div>
    </div>
  );
}

function RunStatus({ cid, run, onDone }: { cid: string; run: RsRun; onDone: () => void }) {
  const job = useTrackJob(run.status === 'running' || run.status === 'queued' ? run.job_id : null);
  const j = job.data;
  useEffect(() => { if (j && !['running', 'queued'].includes(j.status)) onDone(); }, [j?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!(run.status === 'running' || run.status === 'queued')) return null;
  const pct = j && j.total ? Math.round((100 * j.done) / j.total) : null;
  return (
    <Card padding="md" className="rs-progress" data-testid="rs-progress">
      <b>Searching…</b> <span className="rs-faint">{j?.message || 'starting'}</span>
      <div className="rs-bar"><span style={{ width: `${pct ?? 5}%` }} /></div>
      <Button size="sm" variant="ghost" leadingIcon={<Square size={12} />} onClick={() => run.job_id && api.cancelJob(cid, run.job_id).then(onDone)}>Cancel</Button>
    </Card>
  );
}

// ------------------------------------------------------------------ page
export function RawSearchPage() {
  const cid = useCaseId();
  const qc = useQueryClient();
  const detail = useCaseDetail(cid);
  const readOnly = !!detail.data?.read_only;
  const src = useQuery({ queryKey: rsKey(cid, 'sources'), queryFn: () => rsApi.sources(cid), staleTime: 60_000 });
  const runs = useQuery({ queryKey: rsKey(cid, 'runs'), queryFn: () => rsApi.runs(cid),
    refetchInterval: (q) => ((q.state.data?.runs || []).some((r) => r.status === 'running' || r.status === 'queued') ? 2000 : false) });
  const [rid, setRid] = useState<number | null>(null);
  useEffect(() => { if (rid == null && runs.data?.runs.length) setRid(runs.data.runs[0].id); }, [runs.data, rid]);
  const run = useQuery({ queryKey: rsKey(cid, 'run', rid), queryFn: () => rsApi.run(cid, rid!), enabled: rid != null,
    refetchInterval: (q) => (q.state.data && ['running', 'queued'].includes(q.state.data.status) ? 1500 : false) });
  const del = useMutation({
    mutationFn: (id: number) => rsApi.remove(cid, id),
    onSuccess: () => { setRid(null); qc.invalidateQueries({ queryKey: rsKey(cid) }); },
    onError: (e) => toast('error', 'Delete failed', errMsg(e)),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: rsKey(cid) });
  const evs = src.data?.evidence || [];
  return (
    <Page>
      <PageHead title={<span className="rs-h"><Binary size={20} aria-hidden /> Raw search</span>}
        subtitle="Search the bytes of disk images — allocated files, deleted data, slack, unallocated space and partition gaps — independent of the index."
        badge={readOnly ? <Badge tone="info" variant="soft" icon={<Lock size={12} />}>Read-only</Badge> : undefined} />
      {src.isLoading ? <Skeleton height={240} /> : !evs.length ? (
        <EmptyState variant="card" icon={<Binary size={22} />} title="No disk images in this case" description="Raw search works on disk-image evidence (E01, dd/raw, VMDK, VHD/VHDX, QCOW2)." />
      ) : (
        <div className="rs-layout">
          <SearchForm cid={cid} evs={evs} readOnly={readOnly} onStarted={(id) => { setRid(id); refresh(); }} />
          <Card padding="md" className="rs-runs">
            <div className="rs-row">
              <span className="rs-lbl">Searches</span>
              <select className="rs-select" aria-label="Previous searches" value={rid ?? ''} onChange={(e) => setRid(Number(e.target.value))}>
                {(runs.data?.runs || []).map((r) => (
                  <option key={r.id} value={r.id}>#{r.id} · {r.params.terms.map((t) => t.term).join(', ').slice(0, 60)} · {r.status}{r.status === 'done' ? ` · ${r.hit_count} hits` : ''}</option>
                ))}
              </select>
              {run.data && !readOnly && !['running', 'queued'].includes(run.data.status) && (
                <IconButton size="sm" variant="ghost" label="Delete this search" icon={<Trash2 size={14} />} onClick={() => del.mutate(run.data!.id)} />
              )}
            </div>
            {run.data && <RunStatus cid={cid} run={run.data} onDone={refresh} />}
            {run.data && ['failed', 'cancelled'].includes(run.data.status) && <p className="rs-warn">Search {run.data.status}: {run.data.message}</p>}
            {run.data?.status === 'done' && <RunResults cid={cid} run={run.data} readOnly={readOnly} />}
            {!runs.data?.runs.length && <p className="rs-faint">No raw searches yet.</p>}
          </Card>
        </div>
      )}
    </Page>
  );
}
