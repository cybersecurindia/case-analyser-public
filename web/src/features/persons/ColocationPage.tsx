// Route /cases/:caseId/colocation — when were two persons / devices within D metres within T minutes (GPS, same
// Wi-Fi access point, same cell), and who was near a place at a time (analyser/features/colocation.py). The offline
// Locations map is shown for the selected meeting's time window.
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { FileDown, FileSpreadsheet, FileText, MapPin, Play, Users } from 'lucide-react';
import { Badge, Button, Card, Checkbox, EmptyState, Menu, PillSelect, PillTabs, Skeleton, SkeletonGroup } from '../../ui';
import { useCaseDetail, useCaseId } from '../../lib/hooks';
import { fmtDate, fmtNum } from '../../lib/format';
import { toast } from '../../components/ui';
import { analyseHref } from '../../lib/searchState';
import { Page, PageHead, Field, TextInput } from '../../pages/screenKit';
import { saveCaseExport } from '../exports/save';
import { MapView } from '../map';
import { colocApi, type ColocParams, type Meeting } from './api';
import './persons.css';

function ExportButton({ cid, body }: { cid: string; body: Record<string, unknown> | null }) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const cs = useCaseDetail(cid).data;
  const run = async (format: string) => {
    try {
      const r = await colocApi.export(cid, { ...body, format });
      toast('info', 'Exported', `${r.file} · parameters and SHA-256 ${r.sha256.slice(0, 16)}… recorded in the audit log`);
      await saveCaseExport(cid, cs?.path, r.file, r.sha256, r.bytes);
    } catch (e) { toast('error', 'Export failed', (e as Error).message); }
  };
  return (
    <>
      <Button ref={setAnchor} variant="secondary" leadingIcon={<FileDown size={15} />} disabled={!body} onClick={() => setOpen((o) => !o)}>Export</Button>
      <Menu open={open} onClose={() => setOpen(false)} anchor={anchor} placement="bottom-end" aria-label="Export" items={[
        { id: 'docx', label: 'Word', icon: <FileText size={14} />, onSelect: () => run('docx') },
        { id: 'pdf', label: 'PDF', icon: <FileText size={14} />, onSelect: () => run('pdf') },
        { id: 'xlsx', label: 'Excel', icon: <FileSpreadsheet size={14} />, onSelect: () => run('xlsx') },
      ]} />
    </>
  );
}

const shift = (iso: string, s: number) => new Date(new Date(iso).getTime() + s * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');

function MeetingCard({ cid, m, selected, onSelect }: { cid: string; m: Meeting; selected: boolean; onSelect: () => void }) {
  const nav = useNavigate();
  return (
    <Card padding="md" className={`pp-meet${selected ? ' is-selected' : ''}`}>
      <div className="pp-sug__head">
        <b>Meeting {m.n}</b>
        <span className="ui-tnum">{fmtDate(m.start)}{m.end !== m.start ? ` – ${fmtDate(m.end)}` : ''}</span>
        {m.kinds.map((k) => <Badge key={k} size="sm" tone={k === 'gps' ? 'info' : 'neutral'} variant="soft">{k}</Badge>)}
        {m.time_uncertain && <Badge size="sm" tone="warn" variant="soft">time uncertain</Badge>}
        <span className="pp-grow" />
        {m.lat != null && <Button size="sm" variant={selected ? 'primary' : 'ghost'} leadingIcon={<MapPin size={13} />} onClick={onSelect}>Map</Button>}
      </div>
      <p className="pp-small">
        {m.lat != null ? <>Closest {fmtNum(m.min_distance_m)} m, {fmtNum(m.min_dt_s)} s apart · {m.lat.toFixed(5)}, {m.lon!.toFixed(5)}{m.place ? ` (near ${m.place.name}, ${m.place.distance_km} km)` : ''}
          {' '}· <a href={m.maps_url!} target="_blank" rel="noreferrer">OpenStreetMap</a></> : <>Same {m.kinds.join('/')} {m.network} · {fmtNum(m.min_dt_s)} s apart</>}
        {' '}· {m.pairs} record pair(s)
      </p>
      <table className="pp-table">
        <thead><tr><th>Kind</th><th>Distance</th><th>Δt</th><th>A (record · time · basis)</th><th>B (record · time · basis)</th></tr></thead>
        <tbody>{m.evidence.map((e, i) => (
          <tr key={i}><td>{e.kind}</td><td className="ui-tnum pp-nowrap">{e.distance_m == null ? "—" : `${e.distance_m} m`}</td><td className="ui-tnum pp-nowrap">{e.dt_s} s</td>
            {[e.a, e.b].map((s, j) => <td key={j} className="pp-small"><button type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: s.item_id }))}>artifact {s.artifact_id}</button> · {fmtDate(s.ts)} · {s.attribution_label}{s.time_uncertain ? ' · clock uncertain' : ''}</td>)}
          </tr>
        ))}</tbody>
      </table>
    </Card>
  );
}

function PairTab({ cid }: { cid: string }) {
  const [sp] = useSearchParams();
  const subj = useQuery({ queryKey: ['case', cid, 'colocation', 'subjects'], queryFn: () => colocApi.subjects(cid) });
  const [a, setA] = useState(sp.get('a') || '');
  const [b, setB] = useState(sp.get('b') || '');
  const [dist, setDist] = useState('100');
  const [win, setWin] = useState('30');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [kinds, setKinds] = useState<string[]>(['gps', 'wifi', 'cell']);
  const [acc, setAcc] = useState(false);
  const [params, setParams] = useState<ColocParams | null>(null);
  const [sel, setSel] = useState<Meeting | null>(null);
  const res = useQuery({ queryKey: ['case', cid, 'colocation', 'run', params], queryFn: () => colocApi.run(cid, params!), enabled: !!params });
  const opts = [{ value: '', label: 'Choose…' },
    ...(subj.data?.persons ?? []).map((x) => ({ value: x.spec, label: `Person: ${x.label}` })),
    ...(subj.data?.devices ?? []).map((x) => ({ value: x.spec, label: `Device: ${x.label}` })),
    ...(subj.data?.custodians ?? []).map((x) => ({ value: x.spec, label: `Custodian: ${x.label}` }))];
  const run = () => { setSel(null); setParams({ a, b, distance_m: Number(dist) || 100, window_min: Number(win) || 0, date_from: from || undefined, date_to: to || undefined, kinds: kinds.join(','), use_accuracy: acc }); };
  const d = res.data;
  const winS = (params?.window_min ?? 30) * 60;
  return (
    <div className="pp-col">
      <Card padding="md" className="pp-form">
        <div className="pp-form__row">
          <Field label="Subject A"><PillSelect label="Subject A" size="sm" value={a} onChange={setA} options={opts} /></Field>
          <Field label="Subject B"><PillSelect label="Subject B" size="sm" value={b} onChange={setB} options={opts} /></Field>
          <Field label="Within (metres)"><TextInput value={dist} onChange={(e) => setDist(e.target.value.replace(/[^\d.]/g, ''))} inputMode="numeric" /></Field>
          <Field label="Within (minutes)"><TextInput value={win} onChange={(e) => setWin(e.target.value.replace(/[^\d.]/g, ''))} inputMode="numeric" /></Field>
          <Field label="From"><TextInput type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></Field>
          <Field label="To"><TextInput type="date" value={to} onChange={(e) => setTo(e.target.value)} /></Field>
        </div>
        <div className="pp-row">
          {['gps', 'wifi', 'cell'].map((k) => <Checkbox key={k} checked={kinds.includes(k)} onChange={() => setKinds((s) => (s.includes(k) ? s.filter((x) => x !== k) : [...s, k]))} label={k === 'gps' ? 'GPS positions' : k === 'wifi' ? 'Same Wi-Fi access point' : 'Same cell'} />)}
          <Checkbox checked={acc} onChange={() => setAcc((v) => !v)} label="Add the recorded accuracy radii to the distance" />
          <span className="pp-grow" />
          <Button variant="primary" leadingIcon={<Play size={14} />} disabled={!a || !b} onClick={run}>Find co-locations</Button>
        </div>
      </Card>
      {res.isFetching ? <SkeletonGroup>{[1, 2].map((i) => <Skeleton key={i} variant="rect" height={100} />)}</SkeletonGroup> : res.error ? (
        <EmptyState title="Could not run the analysis" description={(res.error as Error).message} />
      ) : d && (
        <>
          <div className="pp-row">
            <b>{d.a.label}</b> × <b>{d.b.label}</b>
            <span className="pp-faint pp-small">records: A {Object.entries(d.fixes.a).map(([k, n]) => `${k} ${n}`).join(', ')} · B {Object.entries(d.fixes.b).map(([k, n]) => `${k} ${n}`).join(', ')}
              {d.excluded.same_file ? ` · ${d.excluded.same_file} pair(s) excluded: same file on both (forwarded)` : ''}{d.truncated ? ' · truncated' : ''}</span>
            <span className="pp-grow" />
            <ExportButton cid={cid} body={params ? { ...params } : null} />
          </div>
          {d.notes.map((n, i) => <p key={i} className="pp-note">{n}</p>)}
          {!d.meetings.length ? <Card padding="lg"><EmptyState icon={<Users />} title="No co-locations with these parameters" /></Card> : (
            <div className="pp-coloc">
              <div className="pp-col">{d.meetings.map((m) => <MeetingCard key={m.n} cid={cid} m={m} selected={sel?.n === m.n} onSelect={() => setSel(m)} />)}</div>
              {sel && sel.lat != null && (
                <Card padding="sm" className="pp-mapcard">
                  <p className="pp-small pp-faint">All positions in the case between {fmtDate(shift(sel.start, -winS))} and {fmtDate(shift(sel.end, winS))}.</p>
                  <MapView caseId={cid} filters={{ date_from: shift(sel.start, -winS), date_to: shift(sel.end, winS) }} style={{ height: 460 }} />
                </Card>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

function NearTab({ cid }: { cid: string }) {
  const nav = useNavigate();
  const [lat, setLat] = useState('');
  const [lon, setLon] = useState('');
  const [r, setR] = useState('200');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [p, setP] = useState<{ lat: number; lon: number; radius_m: number; date_from?: string; date_to?: string } | null>(null);
  const res = useQuery({ queryKey: ['case', cid, 'colocation', 'near', p], queryFn: () => colocApi.near(cid, p!), enabled: !!p });
  const paste = (v: string) => { const m = v.match(/(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)/); if (m) { setLat(m[1]); setLon(m[2]); } else setLat(v); };
  return (
    <div className="pp-col">
      <Card padding="md" className="pp-form">
        <div className="pp-form__row">
          <Field label="Latitude" hint="Or paste “lat, lon”"><TextInput value={lat} onChange={(e) => paste(e.target.value)} className="ui-mono" /></Field>
          <Field label="Longitude"><TextInput value={lon} onChange={(e) => setLon(e.target.value)} className="ui-mono" /></Field>
          <Field label="Radius (metres)"><TextInput value={r} onChange={(e) => setR(e.target.value.replace(/[^\d.]/g, ''))} /></Field>
          <Field label="From"><TextInput type="datetime-local" value={from} onChange={(e) => setFrom(e.target.value)} /></Field>
          <Field label="To"><TextInput type="datetime-local" value={to} onChange={(e) => setTo(e.target.value)} /></Field>
        </div>
        <div className="pp-row"><span className="pp-faint pp-small">Times are UTC.</span><span className="pp-grow" />
          <Button variant="primary" leadingIcon={<Play size={14} />} disabled={!lat || !lon} onClick={() => setP({ lat: Number(lat), lon: Number(lon), radius_m: Number(r) || 200, date_from: from || undefined, date_to: to || undefined })}>Who was near?</Button></div>
      </Card>
      {res.isFetching ? <Skeleton variant="rect" height={100} /> : res.error ? <EmptyState title="Could not run the query" description={(res.error as Error).message} /> : res.data && (
        <>
          <div className="pp-row"><span>{fmtNum(res.data.fixes)} position(s) within {p?.radius_m} m{res.data.place ? ` · near ${res.data.place.name}` : ''}</span><span className="pp-grow" />
            <ExportButton cid={cid} body={p ? { mode: 'near', ...p } : null} /></div>
          {res.data.notes.map((n, i) => <p key={i} className="pp-note">{n}</p>)}
          <table className="pp-table">
            <thead><tr><th>Subject</th><th>Positions</th><th>Closest</th><th>First</th><th>Last</th><th>Basis</th><th>Records</th></tr></thead>
            <tbody>{res.data.subjects.map((s) => (
              <tr key={s.subject}>
                <td>{s.subject.startsWith('person:') ? <button type="button" className="pp-link" onClick={() => nav(`/cases/${encodeURIComponent(cid)}/persons/${s.subject.slice(7)}`)}>{s.label}</button> : s.label}</td>
                <td className="ui-tnum">{s.fixes}</td><td className="ui-tnum">{s.closest_m} m</td><td className="ui-tnum">{fmtDate(s.first)}</td><td className="ui-tnum">{fmtDate(s.last)}</td>
                <td className="pp-small">{s.attributions.join(', ')}{s.time_uncertain ? ' · clock uncertain' : ''}</td>
                <td className="pp-small">{s.evidence.slice(0, 4).map((e) => <button key={e.artifact_id} type="button" className="pp-link" onClick={() => nav(analyseHref(cid, { item: e.item_id }))}>art. {e.artifact_id} </button>)}</td>
              </tr>
            ))}</tbody>
          </table>
        </>
      )}
    </div>
  );
}

export function ColocationPage() {
  const cid = useCaseId();
  const [tab, setTab] = useState('pair');
  return (
    <Page className="pp-page">
      <PageHead title="Co-location" subtitle="When were two persons or devices close in place and time, and who was near a place at a time. Investigative aid: a co-location shows that two location records were close — check whose position each record is." />
      <PillTabs aria-label="Co-location view" size="sm" value={tab} onChange={setTab} items={[{ id: 'pair', label: 'Two subjects' }, { id: 'near', label: 'Who was near a place' }]} />
      <div className="pp-body">{tab === 'pair' ? <PairTab cid={cid} /> : <NearTab cid={cid} />}</div>
    </Page>
  );
}
