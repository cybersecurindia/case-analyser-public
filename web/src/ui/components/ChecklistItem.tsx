import type { ReactNode } from 'react';
import { Check } from 'lucide-react';
import { cx } from '../lib/cx';
import { Avatar } from './Avatar';
import './ChecklistItem.css';

export interface ChecklistItemProps {
  title: ReactNode;
  /** Muted line under the title (time, source). */
  meta?: ReactNode;
  done?: boolean;
  onToggle?: (done: boolean) => void;
  /** Leading avatar (initials + soft colour) … */
  person?: { name: string; src?: string };
  /** … or any leading visual (icon tile). */
  leading?: ReactNode;
  /** Accessible name for the check button (defaults to "Mark <title> as done"). */
  toggleLabel?: string;
  disabled?: boolean;
  /** Clicking the text (not the check). */
  onOpen?: () => void;
  className?: string;
}

/** ref1 follow-up: avatar, title + time, round check at the right. Done = strikethrough + lime check. */
export function ChecklistItem({ title, meta, done = false, onToggle, person, leading, toggleLabel, disabled, onOpen, className }: ChecklistItemProps) {
  const name = toggleLabel ?? `Mark “${typeof title === 'string' ? title : 'item'}” as ${done ? 'not done' : 'done'}`;
  return (
    <div className={cx('ui-checkitem', done && 'is-done', className)}>
      {person ? <Avatar name={person.name} src={person.src} size={38} /> : leading}
      {onOpen ? (
        <button type="button" className="ui-checkitem__text ui-checkitem__text--btn" onClick={onOpen}>
          <span className="ui-checkitem__title">{title}</span>
          {meta != null && <span className="ui-checkitem__meta">{meta}</span>}
        </button>
      ) : (
        <div className="ui-checkitem__text">
          <span className="ui-checkitem__title">{title}</span>
          {meta != null && <span className="ui-checkitem__meta">{meta}</span>}
        </div>
      )}
      <button
        type="button"
        role="checkbox"
        aria-checked={done}
        aria-label={name}
        disabled={disabled || !onToggle}
        className="ui-checkitem__check"
        onClick={() => onToggle?.(!done)}
      >
        {done && <Check size={14} strokeWidth={3} aria-hidden="true" />}
      </button>
    </div>
  );
}
