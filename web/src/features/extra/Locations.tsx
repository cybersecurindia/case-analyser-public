// Route /cases/:caseId/locations — every GPS fix in the evidence, grouped by place and day (docs/FEATURES_B1.md §7).
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useInfiniteQuery } from '@tanstack/react-query';
import { Download, MapPin, MapPinned } from 'lucide-react';
import { Avatar, Badge, Button, Card, EmptyState, ListRow, PillSelect, PillTabs, RowList, Skeleton, SkeletonGroup, Tooltip } from '../../ui';
import { MapView } from '../map';
import { api } from '../../api/client';
import { qk, useCaseDetail, useCaseId } from '../../lib/hooks';
import { analyseHref } from '../../lib/searchState';
import { fmtNum } from '../../lib/format';
import { xapi, type LocationRow, type LocationsQuery } from './api';
import {
  CopyButton, ExternalLinkButton, PageHeader, dayKey, fmtDate, fmtDayLong, fmtTime, saveApiFile, stampedName, tzSuffix, useNotify, useTz,
} from './shared';

const PAGE = 500;
const SOURCE_LABEL: Record<string, string> = { exif: 'EXIF', video: 'Video', chat: 'Chat link', takeout: 'Takeout', mobile: 'Mobile app', other: 'Other' };
const KIND_LABEL: Record<string, string> = { visit: 'Visit', trip: 'Trip', point: 'Fix' };

/** Title of a row: the file for picture/video/chat fixes; what Google recorded for Takeout records. */
function rowTitle(r: LocationRow): string {
  if (r.source !== 'takeout') return r.item_name;
  if (!r.kind) return 'Photo position (Google Photos sidecar)';
  if (r.kind === 'visit') return `Visit: ${r.place_name || r.address || 'unnamed place'}${r.duration_min != null ? ` (${Math.round(r.duration_min)} min)` : ''}`;
  if (r.kind === 'trip') return `Trip${r.mode ? ` (${r.mode.replace(/_/g, ' ').toLowerCase()})` : ''}${r.distance_m != null ? ` ${(r.distance_m / 1000).toFixed(1)} km` : ''}${r.end_place ? ` → near ${r.end_place.name}` : ''}`;
  return `Location fix${r.mode ? ` · ${r.mode.replace(/_/g, ' ').toLowerCase()}` : ''}`;
}

export function placeText(r: Pick<LocationRow, 'place'>): string {
  if (!r.place) return 'No nearby place in the gazetteer';
  return `near ${r.place.name} (${r.place.distance_km.toFixed(1)} km)`;
}
export const coordText = (r: Pick<LocationRow, 'lat' | 'lon'>) => `${r.lat}, ${r.lon}`;

function Thumb({ cid, row }: { cid: string; row: LocationRow }) {
  const [failed, setFailed] = useState(false);
  if (failed || row.source === 'chat' || row.source === 'takeout') {
    return <span className="xa-thumb xa-thumb--icon" aria-hidden="true"><MapPin size={18} /></span>;
  }
  return <img className="xa-thumb" src={api.thumbUrl(cid, row.item_id)} alt="" loading="lazy" onError={() => setFailed(true)} />;
}

interface Group { key: string; place: string; region: string; day: string; ts: string | null; rows: LocationRow[] }

function group(rows: LocationRow[]): Group[] {
  const out: Group[] = [];
  const idx = new Map<string, Group>();
  for (const r of rows) {
    const place = r.place?.name ?? 'Unplaced';
    const k = `${place}|${dayKey(r.ts)}`;
    let g = idx.get(k);
    if (!g) {
      g = { key: k, place, region: r.place ? [r.place.admin, r.place.country].filter(Boolean).join(', ') : `${r.lat.toFixed(3)}, ${r.lon.toFixed(3)}`, day: fmtDayLong(r.ts), ts: r.ts, rows: [] };
      idx.set(k, g);
      out.push(g);
    }
    g.rows.push(r);
  }
  return out;
}

export function LocationsPage() {
  useTz();
  const cid = useCaseId();
  const nav = useNavigate();
  const notify = useNotify();
  const { data: cs } = useCaseDetail();
  const [custodian, setCustodian] = useState('');
  const [source, setSource] = useState('');
  const [evidence, setEvidence] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [dir, setDir] = useState<'asc' | 'desc'>('asc');
  const [view, setView] = useState<'list' | 'map'>(() => { try { return localStorage.getItem('ca.locations.view') === 'map' ? 'map' : 'list'; } catch { return 'list'; } });
  const pickView = (v: string) => { const nv = v === 'map' ? 'map' : 'list'; setView(nv); try { localStorage.setItem('ca.locations.view', nv); } catch { /* ignore */ } };
  const filters: LocationsQuery = { custodian: custodian || undefined, evidence_id: evidence ? Number(evidence) : undefined, source: source || undefined, date_from: from || undefined, date_to: to || undefined, dir };

  const q = useInfiniteQuery({
    queryKey: qk.sub(cid, 'x-locations', filters),
    queryFn: ({ pageParam, signal }) => xapi.locations(cid, { ...filters, page: pageParam, page_size: PAGE }, signal),
    initialPageParam: 1,
    getNextPageParam: (last, all) => (all.reduce((n, p) => n + p.items.length, 0) < last.total ? all.length + 1 : undefined),
  });
  const rows = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const total = q.data?.pages[0]?.total ?? 0;
  const sources = q.data?.pages[0]?.sources;
  const groups = useMemo(() => group(rows), [rows]);
  const places = useMemo(() => new Set(rows.map((r) => r.place?.name).filter(Boolean)).size, [rows]);

  const custodians = useMemo(() => {
    const s = new Set<string>();
    cs?.evidence.forEach((e) => { if (e.custodian) s.add(e.custodian); });
    rows.forEach((r) => { if (r.custodian) s.add(r.custodian); });
    return [...s].sort();
  }, [cs, rows]);
  const filtered = !!(custodian || evidence || source || from || to);

  const exportCsv = () =>
    saveApiFile(xapi.locationsCsvUrl(cid, filters), stampedName('locations', 'csv', cs?.name), 'CSV file (*.csv)', notify);

  const open = (r: LocationRow) => nav(analyseHref(cid, { item: r.item_id }));

  return (
    <div className="xa-page ui-scroll">
      <PageHeader
        title="Locations"
        subtitle={
          <>
            {fmtNum(total)} GPS {total === 1 ? 'fix' : 'fixes'} recorded in the evidence{places ? ` · ${places} nearby places` : ''}.
            Place names are <b>derived</b> — the nearest entry of the offline gazetteer, with its distance.
          </>
        }
        actions={<>
          <PillTabs aria-label="Locations view" size="sm" value={view} onChange={pickView} items={[{ id: 'list', label: 'List' }, { id: 'map', label: 'Map' }]} />
          <Button leadingIcon={<Download size={15} />} onClick={exportCsv} disabled={!total}>Export CSV</Button>
        </>}
      />

      <div className="xa-filterbar" role="group" aria-label="Location filters">
        <PillSelect
          label="Custodian"
          size="sm"
          value={custodian}
          onChange={setCustodian}
          options={[{ value: '', label: 'All custodians' }, ...custodians.map((c) => ({ value: c, label: c }))]}
        />
        {(cs?.evidence.length ?? 0) > 1 && (
          <PillSelect
            label="Evidence"
            size="sm"
            value={evidence}
            onChange={setEvidence}
            options={[{ value: '', label: 'All evidence' }, ...(cs?.evidence ?? []).map((e) => ({ value: String(e.id), label: e.label }))]}
          />
        )}
        <PillSelect
          label="Source"
          size="sm"
          value={source}
          onChange={setSource}
          options={[
            { value: '', label: 'All sources' },
            ...(['exif', 'video', 'chat', 'takeout', 'mobile', 'other'] as const).map((s) => ({ value: s, label: `${SOURCE_LABEL[s]}${sources ? ` · ${sources[s] ?? 0}` : ''}` })),
          ]}
        />
        <label className="xa-field xa-field--inline">
          <span className="ui-micro ui-muted">From</span>
          <input className="xa-input xa-input--sm" type="date" value={from} max={to || undefined} onChange={(e) => setFrom(e.target.value)} aria-label="From date" />
        </label>
        <label className="xa-field xa-field--inline">
          <span className="ui-micro ui-muted">To</span>
          <input className="xa-input xa-input--sm" type="date" value={to} min={from || undefined} onChange={(e) => setTo(e.target.value)} aria-label="To date" />
        </label>
        <PillSelect label="Order" size="sm" value={dir} onChange={(v) => setDir(v)} options={[{ value: 'asc', label: 'Oldest first' }, { value: 'desc', label: 'Newest first' }]} />
        {filtered && <Button variant="ghost" size="sm" onClick={() => { setCustodian(''); setEvidence(''); setSource(''); setFrom(''); setTo(''); }}>Clear filters</Button>}
        <span className="xa-filterbar__note ui-small ui-muted">Times in {tzSuffix()}</span>
      </div>

      {view === 'map' ? (
        <MapView caseId={cid} caseName={cs?.name} filters={filters} onOpenItem={(id) => nav(analyseHref(cid, { item: id }))} style={{ height: 'max(480px, calc(100vh - 250px))' }} />
      ) : q.isLoading ? (
        <Card><SkeletonGroup label="Loading locations">{Array.from({ length: 5 }, (_, i) => <div key={i} className="xa-skelrow"><Skeleton variant="rect" width={44} height={44} /><Skeleton lines={2} /></div>)}</SkeletonGroup></Card>
      ) : q.isError ? (
        <Card><EmptyState icon={<MapPinned size={22} />} title="Locations could not be loaded" description={(q.error as Error).message} actions={<Button size="sm" onClick={() => q.refetch()}>Retry</Button>} /></Card>
      ) : !rows.length ? (
        <Card>
          <EmptyState
            icon={<MapPinned size={22} />}
            title={filtered ? 'No locations match these filters' : 'No GPS locations in this case'}
            description={filtered ? 'Try another custodian or widen the date range.' : 'Locations come from EXIF/video GPS metadata, map links shared in chats and Google Takeout location history.'}
            actions={filtered ? <Button size="sm" onClick={() => { setCustodian(''); setEvidence(''); setSource(''); setFrom(''); setTo(''); }}>Clear filters</Button> : undefined}
          />
        </Card>
      ) : (
        <div className="xa-loc-groups">
          {groups.map((g) => (
            <Card key={g.key} padding="none" className="xa-loc-group" as="section" aria-label={`${g.place}, ${g.day}`}>
              <header className="xa-loc-group__head">
                <span className="xa-loc-group__pin" aria-hidden="true"><MapPin size={16} /></span>
                <div className="xa-loc-group__titles">
                  <h2 className="xa-loc-group__place">{g.place}</h2>
                  <div className="ui-small ui-muted">{g.region}</div>
                </div>
                <span className="xa-loc-group__day ui-tnum">{g.day}</span>
                <Badge tone="neutral" variant="soft" caps={false}>{g.rows.length} {g.rows.length === 1 ? 'fix' : 'fixes'}</Badge>
              </header>
              <RowList aria-label={`Locations near ${g.place} on ${g.day}`} className="xa-loc-rows">
                {g.rows.map((r) => (
                  <ListRow
                    key={r.artifact_id}
                    dense
                    leading={<Thumb cid={cid} row={r} />}
                    title={rowTitle(r)}
                    badge={<Badge tone={r.source === 'exif' ? 'info' : r.source === 'chat' ? 'lavender' : r.source === 'takeout' ? 'success' : 'neutral'} variant="soft" size="sm">{SOURCE_LABEL[r.source] ?? r.source}{r.source === 'takeout' && r.kind ? ` · ${KIND_LABEL[r.kind] ?? r.kind}` : ''}</Badge>}
                    adornment={r.is_duplicate ? <Badge tone="neutral" variant="outline" size="sm">Duplicate</Badge> : undefined}
                    metrics={[
                      <Tooltip key="t" content={fmtDate(r.ts)}><span tabIndex={-1}>{fmtTime(r.ts, true)}</span></Tooltip>,
                      r.custodian ? <span key="c" className="xa-inline"><Avatar name={r.custodian} size="xs" />{r.custodian}</span> : <span key="c" className="ui-muted">No custodian</span>,
                    ]}
                    secondary={
                      <span className="xa-loc-place">
                        <b>{placeText(r)}</b>
                        {r.place && <span className="ui-muted"> · {[r.place.admin, r.place.country].filter(Boolean).join(', ')}</span>}
                      </span>
                    }
                    tertiary={
                      <span className="xa-loc-coords" onClick={(e) => e.stopPropagation()}>
                        <span className="ui-mono">{coordText(r)}</span>
                        {r.alt != null && <span className="ui-mono ui-muted"> · alt {r.alt} m</span>}
                        <CopyButton value={coordText(r)} label="Copy coordinates" />
                        <ExternalLinkButton href={r.maps_url}>Open in maps</ExternalLinkButton>
                      </span>
                    }
                    status={r.source === 'takeout' ? r.item_name : (r.device || r.basis || undefined)}
                    onClick={() => open(r)}
                  />
                ))}
              </RowList>
            </Card>
          ))}
          {q.hasNextPage && (
            <div className="xa-center">
              <Button onClick={() => q.fetchNextPage()} loading={q.isFetchingNextPage}>Load more ({fmtNum(total - rows.length)} remaining)</Button>
            </div>
          )}
          <p className="xa-footnote">
            Coordinates are shown exactly as recorded (WGS 84 decimal degrees). Source <b>EXIF</b>/<b>Video</b>: GPS metadata of the item;
            <b> Chat link</b>: a map link shared in a chat message; <b>Takeout</b>: Google Location History / Timeline visits, trips (start point) and thinned raw fixes, and Photos sidecar positions. Nearest place: Natural Earth populated places (public domain), great-circle distance.
          </p>
        </div>
      )}
    </div>
  );
}
