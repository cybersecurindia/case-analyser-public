import { Fragment, useState } from 'react';
import { ChevronDown, ChevronRight, HardDrive, History, Plus, ScrollText, TriangleAlert } from 'lucide-react';
import { StatusBadge } from '../../components/ui';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import type { ProcStatus } from '../api';
import { PhaseTrack, SectionCard, fmtRate, fmtSecs } from '../bits';

const OPT_LABEL: Record<string, (v: unknown) => string | null> = {
  store_natives: (v) => (v === false ? 'index only' : 'natives copied'),
  expand_archives: (v) => (v === false ? 'containers not expanded' : 'containers expanded'),
  max_depth: (v) => (v != null ? `depth ${v}` : null),
  passwords: (v) => (typeof v === 'number' && v > 0 ? `${v} password${v > 1 ? 's' : ''}` : null),
  ocr: (v) => (v === false ? 'no OCR of scans' : 'OCR scans'),
  ocr_images: (v) => (v ? 'OCR pictures' : null),
  ocr_langs: (v) => (v ? `langs ${v}` : null),
  extract_entities: (v) => (v === false ? 'no entities' : null),
  thumbnails: (v) => (v === false ? 'no thumbnails' : null),
  workers: (v) => (v ? `${v} workers` : null),
  use_external_tools: (v) => (v === false ? 'no external tools' : null),
};

export default function EvidenceTab({ status, onIssues, onLog, onAdd }: {
  status: ProcStatus; onIssues: (f: { evidence_id?: number; status?: string }) => void; onLog: (id: number | null) => void; onAdd: () => void;
}) {
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const jobs = new Map(status.jobs.map((j) => [j.id, j]));
  return (
    <div className="pp-page">
      <div className="pp-page-h">
        <h1>Evidence & activity</h1><span className="faint">{status.evidence.length} evidence source{status.evidence.length === 1 ? '' : 's'} in this case</span>
        <div className="grow" /><button className="btn" onClick={onAdd}><Plus size={14} /> Add evidence</button>
      </div>
      <SectionCard title="Evidence" icon={<HardDrive size={15} />} bodyClass="flush">
        <table className="tbl">
          <thead><tr>
            <th style={{ width: 28 }} /><th>#</th><th>Evidence / source folder</th><th>Custodian</th><th>Status</th>
            <th className="num">Items</th><th className="num">Nested</th><th className="num">Size</th><th className="num">Problems</th><th>Duration</th><th className="num">Items/s</th><th>Added</th>
          </tr></thead>
          <tbody>
            {status.evidence.length === 0 && <tr><td colSpan={12} className="faint" style={{ padding: 20, textAlign: 'center' }}>No evidence yet.</td></tr>}
            {status.evidence.map((e) => {
              const j = e.job_id != null ? jobs.get(e.job_id) : undefined;
              const st = e.stats || {};
              const problems = st.by_status ? Object.entries(st.by_status).reduce((a, [k, v]) => a + (k === 'ok' ? 0 : v), 0) : 0;
              const isOpen = !!open[e.id];
              const opts = Object.entries(e.options || {}).map(([k, v]) => OPT_LABEL[k]?.(v)).filter(Boolean) as string[];
              return (
                <Fragment key={e.id}>
                  <tr className="click" onClick={() => setOpen((o) => ({ ...o, [e.id]: !o[e.id] }))}>
                    <td className="faint">{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</td>
                    <td className="faint">{e.id}</td>
                    <td style={{ maxWidth: 360 }}><b>{e.label}</b><div className="mono faint tiny ellipsis" title={e.source_root}>{e.source_root}</div></td>
                    <td>{e.custodian || <span className="faint">—</span>}</td>
                    <td><StatusBadge status={e.status} /></td>
                    <td className="num">{fmtNum(e.item_count || st.items)}</td>
                    <td className="num">{fmtNum(st.nested)}</td>
                    <td className="num" style={{ whiteSpace: 'nowrap' }}>{fmtBytes(e.total_bytes || st.source_bytes)}</td>
                    <td className="num">{problems ? <button className="pp-linkbtn warn" onClick={(ev) => { ev.stopPropagation(); onIssues({ evidence_id: e.id }); }}><TriangleAlert size={12} /> {fmtNum(problems)}</button> : <span className="faint">0</span>}</td>
                    <td style={{ whiteSpace: 'nowrap' }}>{fmtSecs(j?.elapsed)}</td>
                    <td className="num">{fmtRate(j?.items_per_sec)}</td>
                    <td className="small" style={{ whiteSpace: 'nowrap' }}>{fmtDate(e.added_at, { seconds: false })}</td>
                  </tr>
                  {isOpen && (
                    <tr><td /><td colSpan={11}>
                      <div className="pp-evgrid">
                        <div className="pp-kv">
                          <div>Added by</div><div>{e.added_by || '—'}</div>
                          <div>Manifest SHA-256</div><div className="mono small" style={{ wordBreak: 'break-all' }}>{e.manifest_sha256 || '—'}</div>
                          <div>Options</div><div>{opts.length ? opts.join(' · ') : 'defaults'}</div>
                          {e.notes && <><div>Notes</div><div className="pre">{e.notes}</div></>}
                        </div>
                        <div className="col" style={{ gap: 8 }}>
                          {j && <PhaseTrack phase={j.phase} status={j.status} compact />}
                          {j && <div className="small faint">Job #{j.id} · {j.status} · {j.message || ''}</div>}
                          {j && Object.keys(j.phases || {}).length > 0 && (
                            <div className="small">{Object.entries(j.phases).map(([k, v]) => `${k} ${fmtSecs(v)}`).join(' · ')}</div>
                          )}
                          <div className="row" style={{ gap: 6 }}>
                            {j && <button className="btn sm" onClick={() => onLog(j.id)}><ScrollText size={13} /> View log</button>}
                            {problems > 0 && <button className="btn sm" onClick={() => onIssues({ evidence_id: e.id })}><TriangleAlert size={13} /> Problem items</button>}
                          </div>
                        </div>
                      </div>
                    </td></tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </SectionCard>
      <SectionCard title="Processing jobs" icon={<History size={15} />} sub="newest first" className="mt" bodyClass="flush">
        <table className="tbl">
          <thead><tr><th>Job</th><th>Evidence</th><th>Status</th><th>Phase</th><th>Started</th><th>Finished</th><th>Duration</th><th className="num">Items/s</th><th>Message</th><th /></tr></thead>
          <tbody>
            {status.jobs.length === 0 && <tr><td colSpan={10} className="faint" style={{ padding: 20, textAlign: 'center' }}>No processing jobs yet.</td></tr>}
            {status.jobs.map((j) => {
              const ev = status.evidence.find((e) => e.id === j.evidence_id);
              return (
                <tr key={j.id}>
                  <td className="faint">#{j.id}</td>
                  <td>{ev?.label || '—'}</td>
                  <td><StatusBadge status={j.status} /></td>
                  <td>{j.phase || '—'}</td>
                  <td className="small" style={{ whiteSpace: 'nowrap' }}>{fmtDate(j.started_at)}</td>
                  <td className="small" style={{ whiteSpace: 'nowrap' }}>{fmtDate(j.finished_at)}</td>
                  <td>{fmtSecs(j.elapsed)}</td>
                  <td className="num">{fmtRate(j.items_per_sec)}</td>
                  <td className="small ellipsis" style={{ maxWidth: 300 }} title={j.message || ''}>{j.message || ''}</td>
                  <td><button className="btn ghost sm" onClick={() => onLog(j.id)}><ScrollText size={13} /> Log</button></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </SectionCard>
    </div>
  );
}
