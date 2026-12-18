// Processing options (Case Processor wizard): two-phase processing + GPU, and the time estimate on the review step.
import { useQuery } from '@tanstack/react-query';
import { Cpu, Gauge } from 'lucide-react';
import { Badge, Checkbox, Toggle } from '../../ui';
import { fmtRange, fmtSecs, speedApi, type Estimate } from './api';
import './speed.css';

export function SpeedOptions({ twoPhase, onTwoPhase }: { twoPhase: boolean; onTwoPhase: (v: boolean) => void }) {
  const acc = useQuery({ queryKey: ['speed', 'acceleration'], queryFn: speedApi.acceleration, retry: false, meta: { silent: true } });
  const a = acc.data;
  return (
    <div className="sp-opts">
      <div className="pp-checkopt">
        <Checkbox label="First results fast (two-phase processing)" checked={twoPhase} onChange={onTwoPhase} />
        <div className="pp-field__hint">Phase 1 indexes hashes, metadata, e-mail, chats, calls, contacts, app and browser artifacts so the case can be opened and reviewed early. OCR, the full text of very large documents, speech-to-text, translation and carving follow in phase 2 in the background (a banner shows it is not complete). The final case is the same as a single-pass run.</div>
      </div>
      <div className="sp-gpu">
        <span className="sp-gpu__row">
          <Cpu size={14} /> <b>GPU</b>{' '}
          {a ? (a.gpu_available
            ? <Badge tone="success" size="sm" variant="soft">{a.gpu || 'NVIDIA CUDA'}</Badge>
            : <Badge tone="neutral" size="sm" variant="soft">none detected — CPU</Badge>) : null}
        </span>
        {a && (
          <Toggle label="Use the GPU when available" checked={a.setting !== 'off'}
            onChange={(v) => { speedApi.setAcceleration(v ? 'auto' : 'off').then(() => acc.refetch()).catch(() => {}); }}
            description={`Speech-to-text and translation: ${a.speech_translation}; picture models: ${a.picture_models}. Never required; the device used is recorded in the processing log and with each result.`} />
        )}
      </div>
    </div>
  );
}

export function EstimateCard({ paths, options, nImages }: { paths: string[]; options: Record<string, unknown>; nImages: number }) {
  const key = JSON.stringify([paths, options]);
  const q = useQuery({
    queryKey: ['speed', 'estimate', key],
    queryFn: async () => Promise.all(paths.map((p) => speedApi.estimate(p, options))),
    enabled: paths.length > 0,
    retry: false,
    staleTime: 60_000,
    meta: { silent: true },
  });
  if (!paths.length && !nImages) return null;
  const list: Estimate[] = q.data || [];
  const sum = (k: 'total' | 'first_results') => list.reduce((acc, e) => ({ low: acc.low + e[k].low, likely: acc.likely + e[k].likely, high: acc.high + e[k].high }), { low: 0, likely: 0, high: 0 });
  const tot = sum('total');
  const first = sum('first_results');
  const calibrated = list.some((e) => e.calibrated);
  return (
    <div className="sp-est" aria-label="Processing time estimate">
      <Gauge size={16} />
      <div>
        {q.isLoading ? <span className="ui-muted">Estimating processing time…</span> : q.error ? <span className="ui-muted">No estimate available.</span> : (
          <>
            <b>Estimated processing time: {fmtRange(tot)}</b> <span className="ui-muted">(most likely {fmtSecs(tot.likely)})</span>
            {options.two_phase ? <> · first results in about {fmtRange(first)}</> : null}
            <div className="pp-field__hint">
              {calibrated ? 'Calibrated from earlier runs on this computer.' : 'Not yet calibrated on this computer — the range narrows after a few runs.'}
              {nImages ? ` Disk images are not included (their files are counted while processing; the log then shows an estimate).` : ''}
              {' '}An estimate, not a promise: scanned pages, archives and other programs change it.
            </div>
          </>
        )}
      </div>
    </div>
  );
}
