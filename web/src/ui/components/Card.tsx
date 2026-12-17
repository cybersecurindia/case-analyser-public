import { forwardRef, useId } from 'react';
import type { HTMLAttributes, ReactNode } from 'react';
import { cx } from '../lib/cx';
import './Card.css';

export type CardVariant = 'default' | 'dark' | 'floating' | 'nested' | 'raised' | 'note';

export interface CardProps extends Omit<HTMLAttributes<HTMLElement>, 'title'> {
  /** default = white card; dark = charcoal emphasis card; floating = big soft shadow; nested = grey card inside a
   *  card; raised = small white tile with a light shadow (ref2 meeting rows); note = warm yellow note (ref2). */
  variant?: CardVariant;
  /** Card heading (display font, 22px). */
  title?: ReactNode;
  /** Small muted line above the title (ref2 "Your meetings"). */
  eyebrow?: ReactNode;
  /** Muted line under the title. */
  subtitle?: ReactNode;
  /** Right side of the header: an IconButton (↗ ‹ › ⋯), a PillSelect, or a big number ("2/6", "34%"). */
  action?: ReactNode;
  /** Footer row, separated by a dashed rule. */
  footer?: ReactNode;
  /** Draw the dashed rule above the footer (default true). */
  footerDivider?: boolean;
  padding?: 'none' | 'sm' | 'md' | 'lg';
  /** Gap between direct children (px). */
  gap?: number;
  /** ref1: a lighter card peeking out behind the top edge. */
  stacked?: boolean;
  /** Hover lift for clickable cards. */
  interactive?: boolean;
  as?: 'section' | 'div' | 'article' | 'aside' | 'li';
  headingLevel?: 2 | 3 | 4;
  children?: ReactNode;
}

export const Card = forwardRef<HTMLElement, CardProps>(function Card(
  {
    variant = 'default',
    title,
    eyebrow,
    subtitle,
    action,
    footer,
    footerDivider = true,
    padding = 'md',
    gap,
    stacked,
    interactive,
    as = 'section',
    headingLevel = 2,
    className,
    style,
    children,
    ...rest
  },
  ref,
) {
  const titleId = useId();
  const Tag = as as 'section';
  const H = `h${headingLevel}` as 'h2';
  const hasHead = title != null || eyebrow != null || action != null || subtitle != null;
  return (
    <Tag
      ref={ref}
      className={cx(
        'ui-card',
        `ui-card--${variant}`,
        `ui-card--pad-${padding}`,
        variant === 'dark' && 'ui-surface-dark',
        stacked && 'ui-card--stacked',
        interactive && 'ui-card--interactive',
        className,
      )}
      aria-labelledby={title != null && as === 'section' && !rest['aria-label'] ? titleId : undefined}
      style={gap != null ? { ...style, ['--_gap' as string]: `${gap}px` } : style}
      {...rest}
    >
      {hasHead && (
        <header className="ui-card__head">
          <div className="ui-card__titles">
            {eyebrow != null && <div className="ui-card__eyebrow">{eyebrow}</div>}
            {title != null && (
              <H id={titleId} className="ui-card__title">
                {title}
              </H>
            )}
            {subtitle != null && <div className="ui-card__subtitle">{subtitle}</div>}
          </div>
          {action != null && <div className="ui-card__action">{action}</div>}
        </header>
      )}
      {children}
      {footer != null && (
        <footer className={cx('ui-card__footer', footerDivider && 'ui-card__footer--rule')}>{footer}</footer>
      )}
    </Tag>
  );
});
