// Re-process one evidence source (scope dialog) and the "New parsers available" banner (analyser/ingest/reprocess.py).
import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { RotateCw, Sparkles, TriangleAlert } from 'lucide-react';
import { fmtNum } from '../../lib/format';
import { Button, Checkbox, Dialog, PillTabs, Toggle } from '../../ui';
import { papi, type ParsersState, type ProcEvidence } from '../api';
import { useNotify } from '../notify';
import { Note, problemCount } from '../bits';

export function ReprocessDialog({ cid, ev, busy, onClose }: { cid: string; ev: ProcEvidence; busy: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useNotify();
  const problems = problemCount(ev.stats?.by_status);
  const [scope, setScope] = useState<'all' | 'problems'>(problems > 0 ? 'problems' : 'all');
  const [ocr, setOcr] = useState(ev.options?.ocr !== false);
  const [ocrImages, setOcrImages] = useState(!!ev.options?.ocr_images);
  const [entities, setEntities] = useState(ev.options?.extract_entities !== false);
  const run = useMutation({
    mutationFn: () => papi.reprocess(cid, ev.id, scope, scope === 'all' ? { ocr, ocr_images: ocrImages, extract_entities: entities } : {}),
    onSuccess: (r) => {
      toast('info', `Re-process started — ${fmtNum(r.items)} item${r.items === 1 ? '' : 's'}`,
        r.queued ? 'It starts when the running job of this case finishes.' : 'Progress is shown on this dashboard; every change is recorded in the audit log and on the items.');
      qc.invalidateQueries({ queryKey: ['pstatus', cid] });
      onClose();
    },
    onError: (e) => toast('error', 'Re-process could not start', (e as Error).message),
  });
  return (
    <Dialog open onClose={onClose} size="md" title={`Re-process #${ev.id} ${ev.label}`}
      description="Runs the analysis again on the material already in the case — the source is not scanned again. Item ids, findings, tags and review coding are kept."
      footer={<>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" leadingIcon={<RotateCw size={15} />} loading={run.isPending}
          disabled={(scope === 'problems' && problems === 0)} onClick={() => run.mutate()}>
          {scope === 'problems' ? `Retry ${fmtNum(problems)} problem item${problems === 1 ? '' : 's'}` : `Re-process ${fmtNum(ev.item_count)} items`}
        </Button>
      </>}>
      <div className="pp-rd">
        <PillTabs aria-label="What to re-process" size="sm" value={scope} onChange={(v) => setScope(v as 'all' | 'problems')}
          items={[
            { id: 'problems', label: 'Problem items only', count: fmtNum(problems) },
            { id: 'all', label: 'Every item' },
          ]} />
        {scope === 'problems' ? (
          <div className="ui-small ui-muted">
            Encrypted, damaged, failed and limit-stopped items are opened again with the current software; for new passwords or higher
            limits use “Retry with new settings” on the Problem items tab.
          </div>
        ) : (
          <>
            <div className="ui-small ui-muted">
              Text, metadata, artifacts, identifiers, communications and keyword hits of every item are replaced by a fresh analysis
              from the case store (or the original file / disk image when the native was not stored). Artifacts a finding refers to
              are never deleted. Containers are not expanded again.
            </div>
            <div className="pp-rd__limits">
              <Toggle size="sm" checked={ocr} onChange={setOcr} label="OCR scanned documents" />
              <Toggle size="sm" checked={ocrImages} onChange={setOcrImages} label="OCR pictures that contain text" />
              <Checkbox checked={entities} onChange={setEntities} label="Extract identifiers (e-mail, phone, IDs …)" />
            </div>
          </>
        )}
        {busy && <Note tone="info" icon={<TriangleAlert size={15} />}>Another job of this case is running — this one waits and starts automatically.</Note>}
      </div>
    </Dialog>
  );
}

export function ParsersBanner({ cid, parsers, active }: { cid: string; parsers: ParsersState; active: boolean }) {
  const qc = useQueryClient();
  const toast = useNotify();
  const run = useMutation({
    mutationFn: () => papi.reparse(cid, {}),
    onSuccess: (r) => {
      toast('info', 'Running the new parsers', `${r.parsers.length} parser${r.parsers.length === 1 ? '' : 's'} on the material already in the case${r.queued ? ' — starts when the running job finishes' : ''}.`);
      qc.invalidateQueries({ queryKey: ['pstatus', cid] });
    },
    onError: (e) => toast('error', 'Could not start', (e as Error).message),
  });
  if (parsers.up_to_date || !parsers.pending.length) return null;
  return (
    <div className="pp-parsers" role="status">
      <Sparkles size={18} aria-hidden="true" className="pp-parsers__icon" />
      <div className="pp-parsers__text">
        <b>New parsers available</b>
        <span className="ui-small ui-muted">
          This case was processed before {parsers.pending.map((p) => p.title).join(', ')} {parsers.pending.length === 1 ? 'was' : 'were'} added.
          Run {parsers.pending.length === 1 ? 'it' : 'them'} on the stored material — nothing is ingested again.
        </span>
      </div>
      <Button variant="primary" size="sm" leadingIcon={<Sparkles size={14} />} loading={run.isPending} disabled={active}
        title={active ? 'Available when processing has finished' : undefined} onClick={() => run.mutate()}>Run now</Button>
    </div>
  );
}
