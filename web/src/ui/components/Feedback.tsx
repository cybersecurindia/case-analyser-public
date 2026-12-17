import type { CSSProperties, ReactNode } from 'react';
import { cx } from '../lib/cx';
import './Feedback.css';

/* ------------------------------------------------------------------ EmptyState */
export interface EmptyStateProps {
  icon?: ReactNode;
  title: ReactNode;
  description?: ReactNode;
  /** Buttons. */
  actions?: ReactNode;
  /** card = dashed rounded frame; plain = no frame. */
  variant?: 'plain' | 'card';
  size?: 'sm' | 'md';
  className?: string;
}

export function EmptyState({ icon, title, description, actions, variant = 'plain', size = 'md', className }: EmptyStateProps) {
  return (
    <div className={cx('ui-empty', `ui-empty--${variant}`, `ui-empty--${size}`, className)} role="status">
      {icon != null && (
        <span className="ui-empty__icon" aria-hidden="true">
          {icon}
        </span>
      )}
      <div className="ui-empty__title">{title}</div>
      {description != null && <div className="ui-empty__desc">{description}</div>}
      {actions != null && <div className="ui-empty__actions">{actions}</div>}
    </div>
  );
}

/* ------------------------------------------------------------------ Skeleton */
export interface SkeletonProps {
  variant?: 'text' | 'rect' | 'circle' | 'pill' | 'card';
  width?: number | string;
  height?: number | string;
  /** For text: number of lines (last one shorter). */
  lines?: number;
  className?: string;
  style?: CSSProperties;
}

export function Skeleton({ variant = 'text', width, height, lines = 1, className, style }: SkeletonProps) {
  if (variant === 'text' && lines > 1) {
    return (
      <span className={cx('ui-skel-lines', className)} aria-hidden="true" style={style}>
        {Array.from({ length: lines }, (_, i) => (
          <span key={i} className="ui-skel ui-skel--text" style={{ width: i === lines - 1 ? '62%' : width ?? '100%' }} />
        ))}
      </span>
    );
  }
  return <span className={cx('ui-skel', `ui-skel--${variant}`, className)} aria-hidden="true" style={{ width, height, ...style }} />;
}

/** Wrap skeletons so assistive tech hears one "Loading…" instead of nothing. */
export function SkeletonGroup({ label = 'Loading…', children, className }: { label?: string; children: ReactNode; className?: string }) {
  return (
    <div className={className} role="status" aria-live="polite" aria-busy="true">
      <span className="ui-sr-only">{label}</span>
      {children}
    </div>
  );
}
