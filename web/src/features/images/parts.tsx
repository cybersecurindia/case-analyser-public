// Small shared pieces for the disk-image UI (styled by images.css so they work in Processor and Examiner).
import type { ReactNode } from 'react';
import { CircleSlash, LoaderCircle, ShieldAlert, ShieldCheck, ShieldQuestion, TriangleAlert } from 'lucide-react';
import { Badge, cx } from '../../ui';
import type { VerifyStatus } from './api';
import './images.css';

export function Kv({ rows, className }: { rows: [ReactNode, ReactNode][]; className?: string }) {
  return (
    <dl className={cx('img-kv', className)}>
      {rows.map(([k, v], i) => <div key={i} className="img-kv__row"><dt>{k}</dt><dd>{v}</dd></div>)}
    </dl>
  );
}

export function ImgNote({ tone = 'warn', icon, children }: { tone?: 'warn' | 'alert' | 'info' | 'ok'; icon?: ReactNode; children: ReactNode }) {
  return <div className={`img-note img-note--${tone}`} role={tone === 'alert' ? 'alert' : undefined}>{icon}<span>{children}</span></div>;
}

/** Hash list: label + monospace value (omits empty rows). */
export function HashRows({ rows, compare }: { rows: [string, string | null | undefined][]; compare?: Record<string, string | null | undefined> }) {
  const shown = rows.filter(([, v]) => !!v);
  if (!shown.length) return <span className="ui-small ui-muted">—</span>;
  return (
    <dl className="img-hashes">
      {shown.map(([k, v]) => {
        const other = compare?.[k];
        const state = other == null ? null : other.toLowerCase() === String(v).toLowerCase() ? 'eq' : 'ne';
        return (
          <div key={k} className={cx('img-hashes__row', state === 'ne' && 'is-ne')}>
            <dt>{k}</dt><dd className="ui-mono">{v}</dd>
            {state && <span className={cx('img-hashes__st', state === 'ne' && 'is-ne')}>{state === 'eq' ? 'match' : 'DIFFERS'}</span>}
          </div>
        );
      })}
    </dl>
  );
}

export const VERIFY_LABEL: Record<VerifyStatus, string> = {
  not_run: 'Not run', running: 'Running', match: 'Match', mismatch: 'MISMATCH', no_stored_hash: 'No stored hash', error: 'Error',
};

export function VerifyBadge({ status, progress, size = 'sm' }: { status: VerifyStatus | null | undefined; progress?: number | null; size?: 'sm' | 'md' }) {
  const s: VerifyStatus = status || 'not_run';
  const pct = progress != null ? ` ${Math.round(progress <= 1 ? progress * 100 : progress)}%` : '';
  switch (s) {
    case 'match': return <Badge tone="success" size={size} icon={<ShieldCheck size={11} />} title="Re-computed hash matches the acquisition hash">Verified · match</Badge>;
    case 'mismatch': return <Badge tone="alert" size={size} variant="solid" icon={<ShieldAlert size={11} />} title="Re-computed hash differs from the acquisition hash">Hash MISMATCH</Badge>;
    case 'running': return <Badge tone="info" size={size} variant="soft" icon={<LoaderCircle size={11} className="img-spin" />}>Verifying{pct}</Badge>;
    case 'no_stored_hash': return <Badge tone="neutral" size={size} variant="outline" icon={<ShieldQuestion size={11} />} title="The image format records no acquisition hash to compare with">No stored hash</Badge>;
    case 'error': return <Badge tone="warn" size={size} icon={<TriangleAlert size={11} />}>Verify error</Badge>;
    default: return <Badge tone="neutral" size={size} variant="soft" icon={<CircleSlash size={11} />} title="Not re-verified by this tool">Verify: not run</Badge>;
  }
}
