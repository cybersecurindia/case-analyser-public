// "Run" = the sources queued/started from this processor (persisted queue) plus any ingest job that is
// active in the case. Overall progress and ETA are computed over the run.
import { isActive, type LiveJob, type ProcEvidence, type ProcStatus } from '../api';
import type { QueueItem, QueueState } from '../queue';

export interface RunRow {
  key: string;
  kind: 'job' | 'pending';
  label: string;
  path: string;
  custodian?: string | null;
  job?: LiveJob;
  evidence?: ProcEvidence;
  pending?: QueueItem;
  scanBytes?: number | null;
  scanFiles?: number | null;
}

export function buildRun(status: ProcStatus, q: QueueState | null): RunRow[] {
  const jobs = new Map(status.jobs.map((j) => [j.id, j]));
  const evs = new Map(status.evidence.map((e) => [e.id, e]));
  const rows: RunRow[] = [];
  const seen = new Set<number>();
  for (const s of q?.started || []) {
    const job = jobs.get(s.job_id);
    const ev = evs.get(s.evidence_id);
    seen.add(s.job_id);
    rows.push({ key: s.key, kind: 'job', label: ev?.label || s.label, path: ev?.source_root || s.path, custodian: ev?.custodian, job, evidence: ev, scanBytes: s.scan_bytes, scanFiles: s.scan_files });
  }
  for (const j of [...status.jobs].reverse()) {
    if (seen.has(j.id) || !isActive(j)) continue;
    const ev = j.evidence_id != null ? evs.get(j.evidence_id) : undefined;
    rows.push({ key: `job-${j.id}`, kind: 'job', label: ev?.label || `Job #${j.id}`, path: ev?.source_root || '', custodian: ev?.custodian, job: j, evidence: ev });
  }
  for (const p of q?.pending || []) {
    rows.push({ key: p.key, kind: 'pending', label: p.label || p.path, path: p.path, custodian: p.custodian, pending: p, scanBytes: p.scan?.bytes, scanFiles: p.scan?.files });
  }
  return rows;
}

/** Rows for a case opened without a run: every evidence with its latest ingest job. */
export function caseRows(status: ProcStatus): RunRow[] {
  const jobs = new Map(status.jobs.map((j) => [j.id, j]));
  return status.evidence.map((e) => ({
    key: `ev-${e.id}`, kind: 'job' as const, label: e.label, path: e.source_root, custodian: e.custodian, evidence: e,
    job: e.job_id != null ? jobs.get(e.job_id) : undefined, scanBytes: e.total_bytes,
  }));
}

/** 0..1 progress of one ingest job: scan ≈ 3 %, process 5–90 %, finalise 90–100 %. */
export function jobFraction(j: LiveJob | undefined): number {
  if (!j) return 0;
  if (!isActive(j)) return 1;
  if (j.status === 'queued') return 0;
  const items = j.total > 0 ? Math.min(1, j.done / j.total) : 0;
  if (j.phase === 'scan') return 0.03;
  if (j.phase === 'process') {
    const bytes = j.bytes_total && j.bytes_total > 0 ? Math.min(1, (j.bytes_done || 0) / j.bytes_total) : null;
    const f = bytes === null ? items : (items + bytes) / 2;
    return 0.05 + 0.85 * f;
  }
  if (j.phase === 'finalise') return 0.9 + 0.1 * items;
  return 0.02;
}

export interface RunSummary {
  total: number; finished: number; failed: number; activeRow: RunRow | null; pending: number;
  fraction: number; etaSeconds: number | null; elapsedSeconds: number | null; bytesDone: number; bytesTotal: number;
  complete: boolean;
}

export function summarise(rows: RunRow[], now: number): RunSummary {
  const weight = (r: RunRow) => Math.max(r.scanBytes || r.job?.bytes_total || r.evidence?.total_bytes || 0, 1 << 20);
  let wsum = 0; let fsum = 0; let finished = 0; let failed = 0; let activeRow: RunRow | null = null;
  let bytesDone = 0; let bytesTotal = 0; let doneBytes = 0; let doneSecs = 0; let firstStart: number | null = null; let lastEnd: number | null = null;
  for (const r of rows) {
    const w = weight(r);
    wsum += w;
    const j = r.job;
    if (r.kind === 'pending' || !j) { bytesTotal += r.scanBytes || 0; continue; }
    const f = jobFraction(j);
    fsum += w * f;
    const bt = j.bytes_total ?? r.scanBytes ?? 0;
    bytesTotal += bt;
    bytesDone += isActive(j) ? (j.bytes_done || 0) : bt;
    if (j.started_at) { const t = Date.parse(j.started_at); firstStart = firstStart === null ? t : Math.min(firstStart, t); }
    if (!isActive(j)) {
      finished++;
      if (j.status === 'failed' || j.status === 'cancelled') failed++;
      if (j.status === 'done' && j.elapsed) { doneBytes += bt; doneSecs += j.elapsed; }
      if (j.finished_at) { const t = Date.parse(j.finished_at); lastEnd = lastEnd === null ? t : Math.max(lastEnd, t); }
    } else if (!activeRow || j.status === 'running') activeRow = r;
  }
  const pending = rows.filter((r) => r.kind === 'pending').length;
  const complete = rows.length > 0 && finished === rows.length;
  // ETA: current job's own estimate + queued bytes at the throughput observed so far
  let eta: number | null = null;
  if (!complete) {
    const aj = activeRow?.job;
    let bps = doneSecs > 0 ? doneBytes / doneSecs : null;
    if (!bps && aj && aj.elapsed && (aj.bytes_done || 0) > 0) bps = (aj.bytes_done || 0) / aj.elapsed;
    const pendingBytes = rows.filter((r) => r.kind === 'pending').reduce((a, r) => a + (r.scanBytes || 0), 0);
    let cur: number | null = aj ? aj.eta_seconds : null;
    if (aj && cur === null && bps && aj.bytes_total) cur = Math.max(0, (aj.bytes_total - (aj.bytes_done || 0)) / bps);
    if (aj && aj.phase === 'finalise') cur = cur ?? 5;
    if (cur !== null || (pendingBytes && bps)) eta = (cur || 0) + (pendingBytes && bps ? pendingBytes / bps : 0);
    if (pendingBytes && !bps) eta = null;
  }
  const end = complete && lastEnd ? lastEnd : now;
  return {
    total: rows.length, finished, failed, activeRow, pending, fraction: wsum ? fsum / wsum : 0, etaSeconds: eta,
    elapsedSeconds: firstStart !== null ? Math.max(0, (end - firstStart) / 1000) : null, bytesDone, bytesTotal, complete,
  };
}
