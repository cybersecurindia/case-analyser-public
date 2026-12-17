import type { ReactNode } from 'react';
import { AlertCircle, Check } from 'lucide-react';
import { cx } from '../lib/cx';
import type { Tone } from '../lib/tones';
import { toneFill } from '../lib/tones';
import { Checkbox } from './Checkbox';
import './TaskTree.css';

export type TaskStatus = 'done' | 'active' | 'pending' | 'error';

export interface TaskNode {
  id: string;
  title: ReactNode;
  /** Right-aligned duration ("2h 15m"). */
  duration?: ReactNode;
  /** Checkbox mode: checked state. */
  done?: boolean;
  /** Status mode: phase state. */
  status?: TaskStatus;
  /** Muted text under the title. */
  meta?: ReactNode;
}

export interface TaskGroup {
  id: string;
  title: ReactNode;
  /** Square icon tile before the title (ref2 orange document). */
  icon?: ReactNode;
  iconTone?: Tone;
  /** 0..1 — inline progress bar. */
  progress?: number;
  duration?: ReactNode;
  children: TaskNode[];
}

export interface TaskTreeProps {
  groups: TaskGroup[];
  /** checkbox = ref2 tasks (square checkboxes); status = processing phases (✓, spinner, pending, error). */
  mode?: 'checkbox' | 'status';
  onToggle?: (groupId: string, taskId: string, done: boolean) => void;
  className?: string;
}

function StatusMark({ status }: { status: TaskStatus }) {
  if (status === 'done') return <span className="ui-tasktree__status is-done"><Check size={12} strokeWidth={3.2} /></span>;
  if (status === 'error') return <span className="ui-tasktree__status is-error"><AlertCircle size={20} strokeWidth={2} /></span>;
  if (status === 'active') return <span className="ui-tasktree__status is-active" />;
  return <span className="ui-tasktree__status is-pending" />;
}

const STATUS_TEXT: Record<TaskStatus, string> = { done: 'done', active: 'in progress', pending: 'pending', error: 'failed' };

/** ref2 task tree: parent row with icon + progress + total, children joined by connector lines with durations. */
export function TaskTree({ groups, mode = 'checkbox', onToggle, className }: TaskTreeProps) {
  return (
    <div className={cx('ui-tasktree', className)}>
      {groups.map((g) => (
        <div key={g.id} className="ui-tasktree__group" role="group" aria-label={typeof g.title === 'string' ? g.title : undefined}>
          <div className="ui-tasktree__parent">
            <span className="ui-tasktree__tile" style={{ background: toneFill(g.iconTone ?? 'orange') }} aria-hidden="true">
              {g.icon}
            </span>
            <span className="ui-tasktree__ptitle">{g.title}</span>
            {g.progress != null && (
              <span className="ui-tasktree__bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(g.progress * 100)} aria-label="Progress">
                <span style={{ width: `${Math.round(Math.min(1, Math.max(0, g.progress)) * 100)}%` }} />
              </span>
            )}
            {g.duration != null && <span className="ui-tasktree__pdur ui-tnum">{g.duration}</span>}
          </div>
          <ul className="ui-tasktree__children">
            {g.children.map((t) => (
              <li key={t.id} className={cx('ui-tasktree__child', t.status && `is-${t.status}`)}>
                {mode === 'checkbox' ? (
                  <Checkbox
                    checked={!!t.done}
                    onChange={(v) => onToggle?.(g.id, t.id, v)}
                    disabled={!onToggle}
                    label={<span className="ui-tasktree__ctitle">{t.title}</span>}
                    className="ui-tasktree__check"
                  />
                ) : (
                  <span className="ui-tasktree__statusrow">
                    <StatusMark status={t.status ?? 'pending'} />
                    <span className="ui-tasktree__ctext">
                      <span className="ui-tasktree__ctitle">{t.title}</span>
                      {t.meta != null && <span className="ui-tasktree__meta">{t.meta}</span>}
                    </span>
                    <span className="ui-sr-only">({STATUS_TEXT[t.status ?? 'pending']})</span>
                  </span>
                )}
                {t.duration != null && <span className="ui-tasktree__dur ui-tnum">{t.duration}</span>}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}
