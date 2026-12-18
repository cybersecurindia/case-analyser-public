// Subtle marker beside a time whose source recorded device-local time (analyser/core/timezones.py).
import { Clock } from 'lucide-react';
import { timeBasisLabel, timeBasisTitle, type TimeBasisInfo } from '../../lib/format';
import './tz.css';

/** Renders nothing for UTC sources. `info` = artifact data or item meta (time_basis, time_zone, ts_raw...). */
export function TimeBasisMark({ info, compact = false }: { info?: TimeBasisInfo | Record<string, unknown> | null; compact?: boolean }) {
  const b = info as TimeBasisInfo | null | undefined;
  const label = timeBasisLabel(b);
  if (!label) return null;
  const unknown = b?.time_basis === 'local_unknown';
  return (
    <span className={`tz-mark${unknown ? ' tz-mark--unknown' : ''}`} title={timeBasisTitle(b)} aria-label={`Time basis: ${label}`} data-basis={b?.time_basis ?? undefined}>
      <Clock size={10} aria-hidden />{compact ? (unknown ? 'local?' : 'local') : label}
    </span>
  );
}
