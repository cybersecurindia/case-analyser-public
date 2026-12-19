import { Fragment, useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, HardDrive, History, Plus, RotateCw, ScrollText, TriangleAlert } from 'lucide-react';
import { fmtBytes, fmtDate, fmtNum } from '../../lib/format';
import { Button, Card, Chip, EmptyState, ListRow, TaskTree } from '../../ui';
import { isActive, type ProcEvidence, type ProcStatus } from '../api';
import { ReprocessDialog } from './Reprocess';
import { ImageEvidenceBadge, ImageEvidenceInfo, looksLikeImage } from '../../features/images';
import { MobileEvidenceInfo } from '../wizard/MobileSource';
import { ExhibitDisclosure } from '../../features/exhibit';
import { ProcessFullyButton, TargetedChip, targetedLabel } from '../../features/targeted';
import { KV, RunBadge, STATUS_LABEL, fmtRate, fmtSecs, jobState, phaseNodes, problemCount, type RunState } from '../bits';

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
  mode: (v) => (v === 'new_only' ? 'new items only' : null),
  use_external_tools: (v) => (v === false ? 'no external tools' : null),
  targeted_modules: (v) => (Array.isArray(v) ? targetedLabel(v as string[]) : null),
};

const evState = (status: string, js: RunState | null): RunState => js ?? (status === 'done' ? 'done' : status === 'failed' ? 'failed' : status === 'running' ? 'running' : status === 'queued' ? 'waiting' : 'unknown');

export default function EvidenceTab({ status, onIssues, onLog, onAdd, focus }: {
  status: ProcStatus; onIssues: (f: { evidence_id?: number; status?: string }) => void; onLog: (id: number | null) => void; onAdd: () => void;
  focus?: number | null;
}) {
  const [open, setOpen] = useState<Record<number, boolean>>(() => (focus != null ? { [focus]: true } : {}));
  const [reproc, setReproc] = useState<ProcEvidence | null>(null);
  const refs = useRef<Record<number, HTMLDivElement | null>>({});
  const jobs = new Map(status.jobs.map((j) => [j.id, j]));

  useEffect(() => {
    if (focus == null) return;
    setOpen((o) => ({ ...o, [focus]: true }));
    requestAnimationFrame(() => refs.current[focus]?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }));
  }, [focus]);

  return (
    <div className="pp-stack">
      <Card padding="md" title="Evidence" subtitle={`${status.evidence.length} evidence source${status.evidence.length === 1 ? '' : 's'} in this case — click a row for hashes, options and phases`}
        action={<Button variant="secondary" size="sm" leadingIcon={<Plus size={14} />} onClick={onAdd}>Add evidence</Button>}>
        {status.evidence.length === 0 ? (
          <EmptyState icon={<HardDrive size={22} />} title="No evidence yet" actions={<Button variant="primary" leadingIcon={<Plus size={15} />} onClick={onAdd}>Add evidence</Button>} />
        ) : (
          <div className="pp-rows">
            {status.evidence.map((e) => {
              const j = e.job_id != null ? jobs.get(e.job_id) : undefined;
              const st = e.stats || {};
              const problems = problemCount(st.by_status);
              const isOpen = !!open[e.id];
              const state = evState(e.status, j ? jobState(j, status.jobs) : null);
              const opts = Object.entries(e.options || {}).map(([k, v]) => OPT_LABEL[k]?.(v)).filter(Boolean) as string[];
              const reasons = st.by_status ? Object.entries(st.by_status).filter(([k, v]) => k !== 'ok' && v) : [];
              const img = looksLikeImage(e);
              return (
                <Fragment key={e.id}>
                  <ListRow ref={(el) => { refs.current[e.id] = el; }} selected={isOpen} onClick={() => setOpen((o) => ({ ...o, [e.id]: !o[e.id] }))}
                    aria-expanded={isOpen}
                    leading={<span className="pp-chev" aria-hidden="true">{isOpen ? <ChevronDown size={16} /> : <ChevronRight size={16} />}</span>}
                    title={<>#{e.id} {e.label}</>}
                    badge={img === false ? <span className="pp-chips"><RunBadge state={state} /><TargetedChip options={e.options} /></span> : <span className="pp-chips"><RunBadge state={state} /><TargetedChip options={e.options} /><ImageEvidenceBadge cid={status.case.id} evidenceId={e.id} hint={img} /></span>}
                    metrics={[`${fmtNum(e.item_count || st.items)} items`, fmtBytes(e.total_bytes || st.source_bytes), fmtSecs(j?.elapsed)]}
                    secondary={<span className="ui-mono pp-path" title={e.source_root}>{e.source_root}</span>}
                    tertiary={e.custodian || <span className="ui-muted">No custodian</span>}
                    status={`Added ${fmtDate(e.added_at, { seconds: false })}`}
                    warning={problems ? {
                      text: reasons.map(([k, v]) => `${STATUS_LABEL[k] || k} ${fmtNum(v)}`).join(' · '),
                      trailing: `${fmtNum(problems)} problem item${problems === 1 ? '' : 's'}`,
                      tone: (st.by_status?.corrupt || st.by_status?.error) ? 'alert' : 'warn',
                    } : undefined}
                  />
                  {isOpen && img !== false && (
                    <div className="img-evimage"><ImageEvidenceInfo cid={status.case.id} evidenceId={e.id} hint={img} /></div>
                  )}
                  {isOpen && (e.kind === 'file' || !!(e.options as { mobile_source?: unknown } | undefined)?.mobile_source) && (
                    <div className="img-evimage"><MobileEvidenceInfo cid={status.case.id} evidenceId={e.id} /></div>
                  )}
                  {isOpen && (
                    <div className="pp-evdetail">
                      <KV rows={[
                        ['Added by', e.added_by || '—'],
                        ['Manifest SHA-256', <span key="m" className="ui-mono pp-break">{e.manifest_sha256 || '—'}</span>],
                        ['Nested items', fmtNum(st.nested)],
                        ['Containers', fmtNum(st.containers)],
                        ['Duplicates', fmtNum(st.duplicates)],
                        ...(e.already_present?.count ? [['Already in case', <span key="ap" title="Processed as “new items only”: files whose SHA-256 was already in the case were recorded, not added again. Found = added + already present.">
                          {fmtNum(e.already_present.count)} file{e.already_present.count === 1 ? '' : 's'} not added ({fmtBytes(e.already_present.bytes)}) · found = {fmtNum((st.files || 0) + e.already_present.count)}</span>] as [string, JSX.Element]] : []),
                        ['Throughput', j?.items_per_sec != null ? `${fmtRate(j.items_per_sec)} items/s` : '—'],
                        ['Options', opts.length ? <span key="o" className="pp-chips">{opts.map((x) => <Chip key={x} tone="neutral" size="sm">{x}</Chip>)}</span> : 'defaults'],
                        ...(e.notes ? [['Notes', <span key="n" className="pp-pre">{e.notes}</span>] as [string, JSX.Element]] : []),
                      ]} />
                      <div className="pp-evdetail__side">
                        {j && (
                          <TaskTree mode="status" groups={[{
                            id: `j${j.id}`, title: `Job #${j.id}`, icon: <History />, iconTone: 'lavender', duration: fmtSecs(j.elapsed),
                            children: phaseNodes(j, { queuedText: 'Waiting — will start automatically' }),
                          }]} />
                        )}
                        {j && <div className="ui-small ui-muted">{j.status}{j.message ? ` · ${j.message}` : ''}</div>}
                        <div className="pp-inline">
                          {j && <Button size="sm" variant="secondary" leadingIcon={<ScrollText size={14} />} onClick={() => onLog(j.id)}>View log</Button>}
                          {problems > 0 && <Button size="sm" variant="secondary" leadingIcon={<TriangleAlert size={14} />} onClick={() => onIssues({ evidence_id: e.id })}>Problem items</Button>}
                          <Button size="sm" variant="secondary" leadingIcon={<RotateCw size={14} />} disabled={e.status === 'running' || e.status === 'queued'}
                            onClick={() => setReproc(e)}>Re-process…</Button>
                          <ProcessFullyButton cid={status.case.id} evidenceId={e.id} options={e.options as Record<string, unknown> | undefined}
                            disabled={e.status === 'running' || e.status === 'queued'} />
                        </div>
                      </div>
                    </div>
                  )}
                  {isOpen && <div className="img-evimage"><ExhibitDisclosure cid={status.case.id} evidenceId={e.id} /></div>}
                </Fragment>
              );
            })}
          </div>
        )}
      </Card>

      {reproc && <ReprocessDialog cid={status.case.id} ev={reproc} busy={status.jobs.some(isActive)} onClose={() => setReproc(null)} />}

      <Card padding="md" title="Processing jobs" subtitle="Newest first — click a job to open its log">
        {status.jobs.length === 0 ? <div className="ui-small ui-muted">No processing jobs yet.</div> : (
          <div className="pp-rows">
            {status.jobs.map((j) => {
              const ev = status.evidence.find((e) => e.id === j.evidence_id);
              const p = (j.params || {}) as { reparse?: unknown; reprocess?: unknown; retry?: unknown };
              const what = p.reparse ? 'Re-run parsers' : p.reprocess ? 'Re-process' : p.retry ? 'Retry' : null;
              return (
                <ListRow key={j.id} dense onClick={() => onLog(j.id)}
                  title={<>Job #{j.id} · {what ? `${what}${ev ? ` · ${ev.label}` : ' · whole case'}` : ev?.label || '—'}</>}
                  badge={<RunBadge state={jobState(j, status.jobs)} />}
                  metrics={[j.phase || '—', fmtSecs(j.elapsed), `${fmtRate(j.items_per_sec)} items/s`]}
                  secondary={<span className="ui-tnum">{fmtDate(j.started_at)} → {j.finished_at ? fmtDate(j.finished_at) : 'running'}</span>}
                  tertiary={j.message ? <span className="ui-muted" title={j.message}>{j.message}</span> : undefined}
                />
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
