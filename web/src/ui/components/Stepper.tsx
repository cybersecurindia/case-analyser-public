import type { ReactNode } from 'react';
import { Check } from 'lucide-react';
import { cx } from '../lib/cx';
import './Stepper.css';

export interface StepperStep {
  id: string;
  label: ReactNode;
  /** Small text under the label in the current step. */
  hint?: ReactNode;
}

export interface StepperProps {
  steps: StepperStep[];
  /** Index of the current step. Steps before it are done. */
  current: number;
  /** Allow jumping back to completed steps. */
  onStepClick?: (index: number) => void;
  'aria-label'?: string;
  className?: string;
}

/** Wizard progress as pill steps: done = lime check, current = charcoal pill, upcoming = outline. */
export function Stepper({ steps, current, onStepClick, className, ...aria }: StepperProps) {
  return (
    <ol className={cx('ui-stepper', className)} aria-label={aria['aria-label'] ?? 'Progress'}>
      {steps.map((s, i) => {
        const state = i < current ? 'done' : i === current ? 'current' : 'upcoming';
        const inner = (
          <>
            <span className="ui-stepper__mark" aria-hidden="true">
              {state === 'done' ? <Check size={14} strokeWidth={3} /> : i + 1}
            </span>
            <span className="ui-stepper__text">
              <span className="ui-stepper__label">{s.label}</span>
              {state === 'current' && s.hint != null && <span className="ui-stepper__hint">{s.hint}</span>}
            </span>
            <span className="ui-sr-only">{state === 'done' ? ' (completed)' : state === 'upcoming' ? ' (not started)' : ''}</span>
          </>
        );
        return (
          <li key={s.id} className={cx('ui-stepper__step', `is-${state}`)} aria-current={state === 'current' ? 'step' : undefined}>
            {i > 0 && <span className="ui-stepper__link" aria-hidden="true" />}
            {onStepClick && state === 'done' ? (
              <button type="button" className="ui-stepper__pill" onClick={() => onStepClick(i)}>
                {inner}
              </button>
            ) : (
              <span className="ui-stepper__pill">{inner}</span>
            )}
          </li>
        );
      })}
    </ol>
  );
}
