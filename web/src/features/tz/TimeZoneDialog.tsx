// Time zones dialog: case display zone + per-evidence time zone for device-local source times.
// Backend: analyser/features/timezones.py. Changing an evidence zone recomputes derived UTC times (audited).
import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Modal, toast } from '../../components/ui';
import { Badge, PillTabs } from '../../ui';
import { fmtDate, fmtNum, setCaseTz, setTzMode, tzModeLabel, useCaseTz, useTzMode, type TzMode } from '../../lib/format';
import { tzApi, type EvidenceTzRow, type TzSource, type TzSuggestion } from './api';
import './tz.css';

// ---- open/close store (the menu bar and the status bar both open the dialog) ----
let openFor: string | null = null;
const ls = new Set<() => void>();
export function openTimeZones(cid: string) { openFor = cid; ls.forEach((l) => l()); }
function closeTimeZones() { openFor = null; ls.forEach((l) => l()); }
const useOpenFor = () => useSyncExternalStore((cb) => { ls.add(cb); return () => { ls.delete(cb); }; }, () => openFor);

/** Loads the case display zone into lib/format (for the "Case time zone" display mode). */
export function useCaseTzSync(cid?: string) {
  const q = useQuery({ queryKey: ['case', cid, 'tz', 'display'], queryFn: () => tzApi.caseTz(cid!), enabled: !!cid, staleTime: 60_000, retry: false });
  useEffect(() => { setCaseTz(cid ? q.data?.tz_name : 'UTC'); }, [cid, q.data?.tz_name]);
}

/** Status-bar button: shows the timestamp display mode, opens the Time zones dialog; hosts the dialog. */
export function TzStatus({ cid }: { cid?: string }) {
  useCaseTzSync(cid);
  const mode = useTzMode();
  const zone = useCaseTz();
  const open = useOpenFor();
  return (
    <>
      <button className="sb-item sb-btn" onClick={() => cid && openTimeZones(cid)} disabled={!cid}
        title="Timestamp display and evidence time zones">{mode === 'case' ? zone : tzModeLabel(mode)}</button>
      {open && cid && open === cid && <TimeZoneDialog cid={cid} onClose={closeTimeZones} />}
    </>
  );
}

const SRC_LABEL: Record<TzSource, string> = { examiner: 'set by examiner', registry: 'Windows registry', detected: 'detected' };

export function TimeZoneDialog({ cid, onClose }: { cid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const mode = useTzMode();
  const caseTz = useCaseTz();
  const zones = useQuery({ queryKey: ['tz', 'zones'], queryFn: tzApi.zones, staleTime: Infinity });
  const list = useQuery({ queryKey: ['case', cid, 'tz', 'evidence'], queryFn: () => tzApi.list(cid) });
  const [disp, setDisp] = useState(caseTz);
  useEffect(() => setDisp(caseTz), [caseTz]);
  const zoneOk = (z: string) => !!z && (z === 'UTC' || /^UTC[+-]\d{2}:\d{2}$/.test(z) || !!zones.data?.zones.includes(z) || !!zones.data?.windows[z]);

  const saveDisplay = async () => {
    try {
      const r = await tzApi.setCaseTz(cid, disp);
      setCaseTz(r.tz_name);
      await qc.invalidateQueries({ queryKey: ['case', cid, 'tz', 'display'] });
      toast('success', 'Case time zone saved', `${r.tz_name} — used for display (when selected) and as the report default.`);
    } catch (e) { toast('error', 'Could not save the case time zone', (e as Error).message); }
  };

  return (
    <Modal title="Time zones" onClose={onClose} width={720} footer={<button className="btn primary" onClick={onClose}>Close</button>}>
      <datalist id="tz-zone-list">{(zones.data?.zones ?? []).map((z) => <option key={z} value={z} />)}
        {Object.keys(zones.data?.windows ?? {}).map((w) => <option key={w} value={w} />)}</datalist>
      <div className="tz-dlg">
        <section className="tz-dlg__ev" aria-label="Display">
          <div className="tz-dlg__head"><b>Display</b><span className="ax-muted ui-small">Every time is shown with its zone. Stored times are always UTC.</span></div>
          <PillTabs aria-label="Timestamp display" size="sm" value={mode} onChange={(v) => setTzMode(v as TzMode)}
            items={[{ id: 'utc', label: 'UTC' }, { id: 'local', label: 'This computer' }, { id: 'case', label: 'Case time zone' }]} />
          <div className="tz-dlg__row">
            <label className="field">Case time zone (display and report default)
              <input className="input mono" list="tz-zone-list" value={disp} onChange={(e) => setDisp(e.target.value)} aria-label="Case time zone" placeholder="e.g. Asia/Kolkata" />
            </label>
            <button className="btn" disabled={!zoneOk(disp) || disp === caseTz} onClick={saveDisplay}>Save</button>
          </div>
          <p className="tz-note">Changing the display zone changes no data. Example now: {fmtDate(new Date().toISOString())}</p>
        </section>
        <section aria-label="Evidence time zones">
          <div className="tz-dlg__head" style={{ marginBottom: 8 }}><b>Evidence time zones</b>
            <span className="ax-muted ui-small">For sources that record device-local time without a zone (chat exports, EXIF without offset).</span></div>
          <div className="tz-list">
            {list.isLoading && <div className="ax-muted">Loading…</div>}
            {list.error && <div className="ax-muted">{(list.error as Error).message}</div>}
            {list.data?.evidence.map((ev) => <EvidenceRow key={ev.evidence_id} cid={cid} ev={ev} zoneOk={zoneOk} />)}
            {list.data && !list.data.evidence.length && <div className="ax-muted">No evidence in this case.</div>}
          </div>
          {zones.data && <p className="tz-note" style={{ marginTop: 8 }}>Zone database: {zones.data.database.source}{zones.data.database.version ? ` ${zones.data.database.version}` : ''}. Windows zone names are mapped with {zones.data.windows_mapping}.</p>}
        </section>
      </div>
    </Modal>
  );
}

function EvidenceRow({ cid, ev, zoneOk }: { cid: string; ev: EvidenceTzRow; zoneOk: (z: string) => boolean }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [zone, setZone] = useState(ev.setting?.tz_name ?? '');
  const [busy, setBusy] = useState(false);
  const det = useQuery({ queryKey: ['case', cid, 'tz', 'evidence', ev.evidence_id], queryFn: () => tzApi.evidence(cid, ev.evidence_id), enabled: open });
  const local = useMemo(() => {
    const a = ev.counts.artifacts, i = ev.counts.items;
    return { unknown: (a.local_unknown ?? 0) + (i.local_unknown ?? 0), assumed: (a.local_assumed ?? 0) + (i.local_assumed ?? 0), detected: (a.local_detected ?? 0) + (i.local_detected ?? 0) };
  }, [ev.counts]);

  const apply = async (tz: string | null, source: TzSource = 'examiner', s?: TzSuggestion) => {
    const what = tz ? `Convert ${fmtNum(ev.counts.adjustable)} local-time record(s) in “${ev.label}” to UTC using ${tz}?` : `Clear the time zone of “${ev.label}”? Its local times will again be shown as “local, zone unknown”.`;
    if (!window.confirm(`${what}\n\nOnly the derived UTC times change; values as recorded are kept. The change is audited.`)) return;
    setBusy(true);
    try {
      const r = await tzApi.setEvidence(cid, ev.evidence_id, tz, source, s ? { reason: s.reason, ...(s.detail ?? {}) } : undefined);
      await qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'case' && q.queryKey[1] === cid });
      const res = r.result;
      toast('success', tz ? `Time zone ${tz} applied` : 'Time zone cleared',
        res ? `${fmtNum(res.artifacts_changed)} record(s) and ${fmtNum(res.items_changed)} item(s) recomputed${res.dst_notes ? `, ${res.dst_notes} with a daylight-saving note` : ''}.` : undefined);
    } catch (e) { toast('error', 'Could not apply the time zone', (e as Error).message); }
    finally { setBusy(false); }
  };

  return (
    <div className="tz-dlg__ev" data-evidence={ev.evidence_id}>
      <div className="tz-dlg__head">
        <b>#{ev.evidence_id} {ev.label}</b>
        {ev.setting ? <Badge tone="info" variant="soft" size="sm" caps={false}>{ev.setting.tz_name} · {SRC_LABEL[ev.setting.source]}</Badge>
          : <Badge tone="neutral" variant="soft" size="sm" caps={false}>no time zone set</Badge>}
        <span style={{ flex: 1 }} />
        <button className="btn sm" onClick={() => setOpen(!open)} aria-expanded={open}>{open ? 'Hide' : 'Set time zone…'}</button>
      </div>
      <div className="tz-dlg__counts">
        {local.unknown > 0 && <Badge tone="warn" variant="soft" size="sm" caps={false}>{fmtNum(local.unknown)} local, zone unknown</Badge>}
        {local.assumed > 0 && <Badge tone="neutral" variant="soft" size="sm" caps={false}>{fmtNum(local.assumed)} converted (assumed zone)</Badge>}
        {local.detected > 0 && <Badge tone="neutral" variant="soft" size="sm" caps={false}>{fmtNum(local.detected)} converted (detected zone)</Badge>}
        {!local.unknown && !local.assumed && !local.detected && <span className="ax-muted ui-small">No device-local times in this evidence.</span>}
      </div>
      {open && (
        <>
          {det.data?.suggestions.map((s, i) => (
            <div key={i} className="tz-sugg">
              <div className="tz-sugg__body">
                <span><b className="mono">{s.tz_name}</b> <Badge tone={s.confidence === 'high' ? 'success' : 'neutral'} variant="soft" size="sm" caps={false}>{s.confidence} · {SRC_LABEL[s.source]}</Badge></span>
                <span className="ax-muted ui-small">{s.reason}</span>
              </div>
              <button className="btn sm" disabled={busy || ev.setting?.tz_name === s.tz_name} onClick={() => apply(s.tz_name, s.source, s)}>Use</button>
            </div>
          ))}
          {det.data && !det.data.suggestions.length && <p className="tz-note">No zone found in this evidence (Windows registry, phone settings or EXIF offsets).</p>}
          <div className="tz-dlg__row">
            <label className="field">Time zone (IANA name, Windows name or offset such as +05:30)
              <input className="input mono" list="tz-zone-list" value={zone} onChange={(e) => setZone(e.target.value)} aria-label={`Time zone for evidence ${ev.evidence_id}`} placeholder="e.g. Asia/Kolkata" />
            </label>
            <span style={{ display: 'inline-flex', gap: 6 }}>
              <button className="btn primary" disabled={busy || !zoneOk(zone.trim())} onClick={() => apply(zone.trim())}>Apply</button>
              {ev.setting && <button className="btn" disabled={busy} onClick={() => apply(null)}>Clear</button>}
            </span>
          </div>
          {ev.setting && <p className="tz-note">Set {fmtDate(new Date(ev.setting.set_at * 1000).toISOString())}{ev.setting.set_by ? ` by ${ev.setting.set_by}` : ''}. {det.data?.last_job?.message ?? ''}</p>}
        </>
      )}
    </div>
  );
}
