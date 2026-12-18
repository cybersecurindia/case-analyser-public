// Route /cases/:caseId/faces — OPTIONAL face clustering ("show all photos of this person", analyser/features/faces.py).
// Investigative aid, NOT identification: the caveat is always visible, every score carries a band, and naming a
// cluster / confirming / rejecting faces is the examiner's (audited) decision. ?cluster=<id> | ?similar=<face id>.
import { useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Check, FileSearch, FileSpreadsheet, RefreshCw, ScanFace, Search, UserRound, X } from 'lucide-react';
import { Badge, Button, Card, EmptyState, IconButton, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { qk, useCaseDetail, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { toast } from '../../components/ui';
import { Page, PageHead, Field, TextInput } from '../../pages/screenKit';
import { saveCaseExport } from '../exports/save';
import { facesApi, type Band, type Cluster, type FaceCapabilities, type FaceStatus, type Member } from './api';
import './faces.css';

const BAND_TONE: Record<Band, 'success' | 'warn' | 'neutral'> = { strong: 'success', possible: 'warn', weak: 'neutral' };
const BAND_LABEL: Record<Band, string> = { strong: 'Strong', possible: 'Possible', weak: 'Weak' };

function Caveat({ text }: { text?: string }) {
  return (
    <div className="fc-caveat" role="note">
      <AlertTriangle size={16} aria-hidden="true" />
      <div><strong>Investigative aid — not identification.</strong> {text ?? 'Every match must be verified by a person comparing the original pictures.'}</div>
    </div>
  );
}

function FaceImg({ cid, faceId, size = 112, alt }: { cid: string; faceId: number; size?: number; alt: string }) {
  return <img className="fc-face" src={facesApi.cropUrl(cid, faceId, size * 2)} width={size} height={size} alt={alt} loading="lazy" />;
}

function Setup({ cap }: { cap: FaceCapabilities }) {
  const qc = useQueryClient();
  const inst = useMutation({
    mutationFn: () => facesApi.install(),
    onSuccess: () => { toast('info', 'Face models downloading', 'Each file is checked against its pinned SHA-256.'); qc.invalidateQueries({ queryKey: ['faces-cap'] }); },
    onError: (e) => toast('error', 'Install failed', (e as Error).message),
  });
  const running = cap.install?.status === 'running';
  return (
    <Card className="fc-setup">
      <h2 className="ui-title"><ScanFace size={18} aria-hidden="true" /> Face clustering is not set up</h2>
      <p className="ui-small ui-muted">{cap.hint}</p>
      <ul className="fc-models">
        {cap.models.map((m) => (
          <li key={m.kind}><strong>{m.name}</strong> · {m.licence} · {Math.round(m.size / 1e6) || '<1'} MB {m.installed ? <Badge tone="success" variant="soft" size="sm">Installed</Badge> : null}
            <div className="ui-small ui-muted">{m.attribution}</div></li>
        ))}
      </ul>
      {running && <p className="ui-small">Downloading… {cap.install?.total ? Math.round(((cap.install.done ?? 0) / cap.install.total) * 100) : 0}%</p>}
      {cap.install?.status === 'failed' && <p className="ui-small fc-bad">{cap.install.error}</p>}
      <Button variant="primary" disabled={!cap.engine || running} loading={inst.isPending} onClick={() => inst.mutate()}>Install face models</Button>
      <p className="ui-small ui-muted">Only permissively licensed models are used (YuNet: MIT, SFace: Apache-2.0). InsightFace / ArcFace weights are not allowed (non-commercial licence).</p>
    </Card>
  );
}

function StatusBar({ cid, st }: { cid: string; st: FaceStatus }) {
  const qc = useQueryClient();
  const [thr, setThr] = useState(String(st.clustering?.threshold ?? st.default_threshold));
  const running = st.job && ['queued', 'running'].includes(st.job.status);
  const t = Number(thr);
  const valid = Number.isFinite(t) && t >= st.threshold_range[0] && t <= st.threshold_range[1];
  const after = () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'faces') });
  const index = useMutation({ mutationFn: () => facesApi.index(cid, { threshold: t }), onSuccess: after, onError: (e) => toast('error', 'Could not start', (e as Error).message) });
  const recl = useMutation({ mutationFn: () => facesApi.cluster(cid, t), onSuccess: after, onError: (e) => toast('error', 'Could not start', (e as Error).message) });
  const cs = useCaseDetail(cid).data;
  const exp = useMutation({
    mutationFn: () => facesApi.export(cid),
    onSuccess: async (r) => { toast('info', `Exported ${r.clusters} clusters`, `${r.file} · SHA-256 ${r.sha256.slice(0, 16)}… in the audit log`); await saveCaseExport(cid, cs?.path, r.file, r.sha256, r.bytes); },
    onError: (e) => toast('error', 'Export failed', (e as Error).message),
  });
  const todo = st.pictures - st.scanned;
  return (
    <Card className="fc-status">
      <div className="fc-stats">
        <div><span className="ui-micro ui-muted">Pictures</span><strong>{fmtNum(st.pictures)}</strong></div>
        <div><span className="ui-micro ui-muted">Scanned</span><strong>{fmtNum(st.scanned)}</strong></div>
        <div><span className="ui-micro ui-muted">Faces</span><strong>{fmtNum(st.faces)}</strong></div>
        <div><span className="ui-micro ui-muted">Clusters</span><strong>{fmtNum(st.clustering?.clusters ?? 0)}</strong></div>
        <div><span className="ui-micro ui-muted">Too small to compare</span><strong>{fmtNum(st.too_small)}</strong></div>
      </div>
      <div className="fc-controls">
        <label className="fc-thr">
          <span className="ui-small">Similarity threshold</span>
          <input type="number" step="0.01" min={st.threshold_range[0]} max={st.threshold_range[1]} value={thr} onChange={(e) => setThr(e.target.value)} aria-label="Clustering threshold (cosine)" />
        </label>
        <Button variant="primary" leadingIcon={<ScanFace size={15} />} disabled={!!running || !valid || !st.available} loading={index.isPending} onClick={() => index.mutate()}>
          {todo > 0 ? `Find faces (${fmtNum(todo)} new)` : 'Find faces'}
        </Button>
        <Button variant="secondary" leadingIcon={<RefreshCw size={15} />} disabled={!!running || !valid || !st.faces} loading={recl.isPending} onClick={() => recl.mutate()}>Re-cluster</Button>
        <Button variant="ghost" leadingIcon={<FileSpreadsheet size={15} />} disabled={!st.clustering} loading={exp.isPending} onClick={() => exp.mutate()}>Excel</Button>
      </div>
      {running && <div className="ui-small fc-job">{st.job?.message} {st.job?.total ? `· ${fmtNum(st.job.done)} / ${fmtNum(st.job.total)}` : ''}</div>}
      {st.clustering && (
        <div className="ui-small ui-muted">
          Clustering #{st.clustering.id}: cosine ≥ {st.clustering.threshold}, {st.clustering.method}; {st.clustering.models.embedder?.name} (SHA-256 {st.clustering.models.embedder?.sha256.slice(0, 12)}…), {st.clustering.models.detector?.name}.
          Higher threshold = fewer, purer clusters; lower = more merged (more wrong matches). Re-clustering keeps your names where most of a named cluster's faces stay together.
        </div>
      )}
    </Card>
  );
}

function ClusterCard({ cid, c, active, onOpen }: { cid: string; c: Cluster; active: boolean; onOpen: () => void }) {
  return (
    <button type="button" className={`fc-card${active ? ' fc-card--active' : ''}`} onClick={onOpen} aria-pressed={active}>
      {c.rep_face_id ? <FaceImg cid={cid} faceId={c.rep_face_id} size={96} alt={`Representative face of cluster ${c.ordinal}`} /> : <div className="fc-face fc-face--none" />}
      <div className="fc-card__label">{c.person?.name ?? c.label ?? `Unnamed #${c.ordinal}`}</div>
      <div className="ui-micro ui-muted">{c.size} faces · {c.pictures} pictures{c.confirmed ? ` · ${c.confirmed} ✓` : ''}{c.rejected ? ` · ${c.rejected} ✗` : ''}</div>
    </button>
  );
}

function PersonPicker({ cid, onPick }: { cid: string; onPick: (id: number) => void }) {
  const [q, setQ] = useState('');
  const res = useQuery({ queryKey: qk.sub(cid, 'persons-pick', q), queryFn: () => facesApi.persons(cid, q), enabled: q.length >= 1, retry: false });
  return (
    <div className="fc-pick">
      <TextInput value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search person profiles…" aria-label="Search person profiles" />
      {res.data && (
        <ul className="fc-pick__list">
          {res.data.items.slice(0, 8).map((p) => <li key={p.id}><button type="button" onClick={() => onPick(p.id)}><UserRound size={13} /> {p.name}</button></li>)}
          {!res.data.items.length && <li className="ui-small ui-muted">No match</li>}
        </ul>
      )}
    </div>
  );
}

function ClusterPanel({ cid, id, persons, onSimilar }: { cid: string; id: number; persons: boolean; onSimilar: (faceId: number) => void }) {
  const qc = useQueryClient();
  const nav = useNavigate();
  const q = useQuery({ queryKey: qk.sub(cid, 'faces', 'cluster', id), queryFn: () => facesApi.cluster1(cid, id) });
  const [label, setLabel] = useState<string | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: qk.sub(cid, 'faces') });
  const upd = useMutation({
    mutationFn: (b: { label?: string | null; person_id?: number | null }) => facesApi.update(cid, id, b),
    onSuccess: () => { setLabel(null); refresh(); toast('success', 'Cluster updated', 'Your label is examiner work product (audited).'); },
    onError: (e) => toast('error', 'Could not save', (e as Error).message),
  });
  const rev = useMutation({ mutationFn: ({ f, s }: { f: number; s: Member['status'] }) => facesApi.review(cid, id, f, s), onSuccess: refresh });
  const d = q.data;
  if (!d) return <Card><SkeletonGroup label="Loading cluster"><Skeleton lines={4} /></SkeletonGroup></Card>;
  const value = label ?? d.label ?? '';
  return (
    <Card className="fc-panel">
      <div className="fc-panel__head">
        <div>
          <div className="ui-micro ui-muted">Cluster #{d.ordinal} · {d.size} faces in {d.pictures} pictures · cohesion {d.cohesion}</div>
          <h2 className="ui-title">{d.person?.name ?? d.label ?? `Unnamed #${d.ordinal}`}</h2>
        </div>
      </div>
      <div className="fc-name">
        <Field label="Examiner label">
          <TextInput value={value} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. Unknown male A" />
        </Field>
        <Button size="sm" variant="secondary" disabled={label === null} loading={upd.isPending} onClick={() => upd.mutate({ label: value.trim() || null })}>Save label</Button>
        {persons ? (
          d.person ? <Button size="sm" variant="ghost" onClick={() => upd.mutate({ person_id: null })}>Unlink {d.person.name}</Button>
            : <PersonPicker cid={cid} onPick={(pid) => upd.mutate({ person_id: pid })} />
        ) : <span className="ui-small ui-muted">Person profiles are not available; use a label.</span>}
      </div>
      <ul className="fc-members">
        {d.members.map((m) => (
          <li key={m.face_id} className={`fc-member fc-member--${m.status}`}>
            <FaceImg cid={cid} faceId={m.face_id} alt={`Face ${m.face_id} in ${m.name}`} />
            <div className="fc-member__meta">
              <Badge tone={BAND_TONE[m.band]} variant="soft" size="sm">{BAND_LABEL[m.band]} {m.sim.toFixed(2)}</Badge>
              <div className="ui-small fc-ellipsis" title={m.vpath}>{m.name}</div>
              {m.size_px < 64 && <div className="ui-small fc-warn">small face ({m.size_px}px)</div>}
            </div>
            <div className="fc-member__actions">
              <IconButton size="sm" variant={m.status === 'confirmed' ? 'solid' : 'ghost'} label="Confirm: same person (examiner)" icon={<Check size={14} />} pressed={m.status === 'confirmed'} onClick={() => rev.mutate({ f: m.face_id, s: m.status === 'confirmed' ? 'auto' : 'confirmed' })} />
              <IconButton size="sm" variant={m.status === 'rejected' ? 'solid' : 'ghost'} label="Reject: not this person" icon={<X size={14} />} pressed={m.status === 'rejected'} onClick={() => rev.mutate({ f: m.face_id, s: m.status === 'rejected' ? 'auto' : 'rejected' })} />
              <IconButton size="sm" variant="ghost" label="Find similar faces" icon={<Search size={14} />} onClick={() => onSimilar(m.face_id)} />
              <IconButton size="sm" variant="ghost" label="Open picture" icon={<FileSearch size={14} />} onClick={() => nav(analyseHref(cid, { item: m.item_id }))} />
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function SimilarPanel({ cid, faceId, onOpenCluster }: { cid: string; faceId: number; onOpenCluster: (id: number) => void }) {
  const nav = useNavigate();
  const [min, setMin] = useState(0.3);
  const q = useQuery({ queryKey: qk.sub(cid, 'faces', 'similar', faceId, min), queryFn: () => facesApi.similar(cid, faceId, min) });
  const d = q.data;
  return (
    <Card className="fc-panel">
      <div className="fc-panel__head">
        <div className="fc-query">
          <FaceImg cid={cid} faceId={faceId} size={72} alt="Query face" />
          <div>
            <div className="ui-micro ui-muted">Faces most similar to this face</div>
            <h2 className="ui-title">{d?.query?.name ?? `Face ${faceId}`}</h2>
            <div className="ui-small ui-muted">Ranked by cosine similarity. Strong ≥ 0.50, possible ≥ {d?.reference_same_person ?? 0.363} (reference from public adult photos, not calibrated for this case). A score is not an identification.</div>
          </div>
        </div>
        <PillTabs aria-label="Minimum similarity" size="sm" value={String(min)} onChange={(v) => setMin(Number(v))}
          items={[{ id: '0.3', label: '≥ 0.30' }, { id: '0.363', label: '≥ 0.36' }, { id: '0.5', label: '≥ 0.50' }]} />
      </div>
      {!d ? <Skeleton lines={3} /> : !d.items.length ? <EmptyState title="No similar faces above this score" /> : (
        <ul className="fc-members">
          {d.items.map((h) => (
            <li key={h.face_id} className="fc-member">
              <FaceImg cid={cid} faceId={h.face_id} alt={`Face ${h.face_id} in ${h.name}`} />
              <div className="fc-member__meta">
                <Badge tone={BAND_TONE[h.band]} variant="soft" size="sm">{BAND_LABEL[h.band]} {h.sim.toFixed(2)}</Badge>
                <div className="ui-small fc-ellipsis" title={h.vpath}>{h.name}</div>
                {h.cluster && <button type="button" className="fc-link ui-small" onClick={() => onOpenCluster(h.cluster!.id)}>{h.cluster.label ?? `cluster`}</button>}
              </div>
              <div className="fc-member__actions">
                <IconButton size="sm" variant="ghost" label="Open picture" icon={<FileSearch size={14} />} onClick={() => nav(analyseHref(cid, { item: h.item_id }))} />
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export function FacesPage() {
  const cid = useCaseId();
  const [sp, setSp] = useSearchParams();
  const cap = useQuery({ queryKey: ['faces-cap'], queryFn: facesApi.capabilities, refetchInterval: (q) => (q.state.data?.install?.status === 'running' ? 1500 : false) });
  const st = useQuery({
    queryKey: qk.sub(cid, 'faces', 'status'), queryFn: () => facesApi.status(cid),
    refetchInterval: (q) => (q.state.data?.job && ['queued', 'running'].includes(q.state.data.job.status) ? 1500 : false),
  });
  const [filter, setFilter] = useState('all');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const list = useQuery({
    queryKey: qk.sub(cid, 'faces', 'clusters', filter, search, page, st.data?.clustering?.id),
    queryFn: () => facesApi.clusters(cid, { page, page_size: 60, labelled: filter === 'all' ? undefined : filter === 'named' ? '1' : '0', q: search || undefined }),
    enabled: !!st.data,
  });
  const active = Number(sp.get('cluster') || 0) || null;
  const similar = Number(sp.get('similar') || 0) || null;
  const go = (k: 'cluster' | 'similar', v: number) => { const n = new URLSearchParams(); n.set(k, String(v)); setSp(n); };
  const c = cap.data;
  return (
    <Page className="fc-page">
      <PageHead title="Faces" badge={<Badge tone="warn" variant="soft" size="sm">Investigative aid · not identification</Badge>}
        subtitle="Groups of similar faces across the case's pictures — “show all photos of this person”. Verify every match on the original pictures." />
      <Caveat text={c?.disclaimer_long} />
      {!c || !st.data ? <Card><Skeleton lines={3} /></Card> : !c.available && !st.data.faces ? <Setup cap={c} /> : (
        <>
          <StatusBar cid={cid} st={st.data} />
          {!st.data.clustering ? (
            <Card><EmptyState title="No faces yet" description="Use “Find faces” to detect faces in the case's pictures and group similar ones." /></Card>
          ) : (
            <div className="fc-layout">
              <div className="fc-grid-wrap">
                <div className="fc-filter">
                  <PillTabs aria-label="Clusters" size="sm" value={filter} onChange={(v) => { setFilter(v); setPage(1); }}
                    items={[{ id: 'all', label: 'All' }, { id: 'named', label: 'Named' }, { id: 'unnamed', label: 'Unnamed' }]} />
                  <TextInput value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} placeholder="Find label…" aria-label="Find cluster label" />
                </div>
                {!list.data ? <Skeleton lines={4} /> : !list.data.items.length ? <EmptyState title="No clusters" description="No group of two or more similar faces at this threshold." /> : (
                  <div className="fc-grid">
                    {list.data.items.map((k) => <ClusterCard key={k.id} cid={cid} c={k} active={k.id === active} onOpen={() => go('cluster', k.id)} />)}
                  </div>
                )}
                {list.data && list.data.total > 60 && (
                  <div className="fc-pager">
                    <Button size="sm" variant="ghost" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
                    <span className="ui-small">Page {page} of {Math.ceil(list.data.total / 60)}</span>
                    <Button size="sm" variant="ghost" disabled={page * 60 >= list.data.total} onClick={() => setPage(page + 1)}>Next</Button>
                  </div>
                )}
                <div className="ui-small ui-muted">{fmtNum(st.data.clustering.singletons)} face(s) matched no other face at this threshold; use “Find similar” from any face.</div>
              </div>
              <div className="fc-side">
                {similar ? <SimilarPanel cid={cid} faceId={similar} onOpenCluster={(id) => go('cluster', id)} />
                  : active ? <ClusterPanel key={active} cid={cid} id={active} persons={st.data.persons_feature} onSimilar={(f) => go('similar', f)} />
                    : <Card><EmptyState title="Select a cluster" description="Open a cluster to name it, confirm or reject faces, or search for similar faces." /></Card>}
              </div>
            </div>
          )}
        </>
      )}
    </Page>
  );
}
