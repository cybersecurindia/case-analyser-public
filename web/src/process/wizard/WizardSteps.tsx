// Pill stepper (same look as ui/Stepper) where every reachable step is clickable, not only completed ones.
import type { ReactNode } from 'react';
import { Check } from 'lucide-react';

export interface WizStep { id: string; label: ReactNode; hint?: ReactNode }

export default function WizardSteps({ steps, current, reachable, onPick }: {
  steps: WizStep[]; current: number; reachable: (i: number) => boolean; onPick: (i: number) => void;
}) {
  return (
    <ol className="ui-stepper pp-steps" aria-label="Wizard steps">
      {steps.map((s, i) => {
        const state = i < current ? 'done' : i === current ? 'current' : 'upcoming';
        const inner = (
          <>
            <span className="ui-stepper__mark" aria-hidden="true">{state === 'done' ? <Check size={14} strokeWidth={3} /> : i + 1}</span>
            <span className="ui-stepper__text">
              <span className="ui-stepper__label">{s.label}</span>
              {s.hint != null && <span className="ui-stepper__hint pp-steps__hint">{s.hint}</span>}
            </span>
            <span className="ui-sr-only">{state === 'done' ? ' (completed)' : state === 'upcoming' ? ' (not started)' : ''}</span>
          </>
        );
        const can = i !== current && reachable(i);
        return (
          <li key={s.id} className={`ui-stepper__step is-${state}`} aria-current={state === 'current' ? 'step' : undefined}>
            {i > 0 && <span className="ui-stepper__link" aria-hidden="true" />}
            {can
              ? <button type="button" className="ui-stepper__pill" onClick={() => onPick(i)}>{inner}</button>
              : <span className="ui-stepper__pill">{inner}</span>}
          </li>
        );
      })}
    </ol>
  );
}
