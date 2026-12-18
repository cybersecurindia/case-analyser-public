// Case-template picker for Case Processor's new-case wizard (web/src/process/wizard/CaseStep.tsx).
// Choosing a template merges its processing preset into the wizard's options (the examiner reviews them in the next
// step); the template itself is applied right after the case is created (Wizard.tsx -> tplApi.apply).
import { useQuery } from '@tanstack/react-query';
import { ShieldAlert } from 'lucide-react';
import { Badge, Card } from '../../ui';
import { procText, tplApi, type TemplateSummary } from './api';
import './templates.css';

export function TemplatePicker({ value, onChange }: { value: string; onChange: (id: string, t: TemplateSummary | null) => void }) {
  const lib = useQuery({ queryKey: ['templates', 'library'], queryFn: tplApi.library, staleTime: 60_000, retry: false, meta: { silent: true } });
  const items = (lib.data?.items || []).filter((t) => !t.error);
  const cur = items.find((t) => t.id === value) || null;
  if (lib.isError) return null;          // template feature not available on this service: the wizard works as before
  return (
    <Card title="Case template" subtitle="Optional: a ready-made set-up for the crime type. Starter lists — review them locally." padding="lg">
      <div className="tp-pick" role="radiogroup" aria-label="Case template">
        <button type="button" role="radio" aria-checked={!value} className={`tp-pick__opt${!value ? ' is-on' : ''}`} onClick={() => onChange('', null)}>
          <b>No template</b><span className="tp-faint tp-small">Set up keyword lists and rules yourself.</span>
        </button>
        {items.map((t) => (
          <button key={t.id} type="button" role="radio" aria-checked={value === t.id} className={`tp-pick__opt${value === t.id ? ' is-on' : ''}`}
            onClick={() => onChange(t.id, t)} title={t.summary}>
            <b>{t.name}{t.sensitive && <ShieldAlert size={13} aria-label="sensitive" className="tp-pick__warn" />}</b>
            <span className="tp-faint tp-small">{t.counts.packs} keyword packs · {t.counts.rules} rules · {t.counts.checklist} questions</span>
          </button>
        ))}
      </div>
      {cur && (
        <div className="tp-note" aria-live="polite">
          <b>{cur.name} v{cur.version}</b> <Badge tone="warn" variant="soft" size="sm">{cur.status}</Badge>{' '}
          {cur.source === 'user' && <Badge tone="info" variant="soft" size="sm">your library</Badge>}
          <div>{cur.summary}</div>
          <div className="tp-small">After the case is created: {cur.counts.packs + cur.counts.patterns} keyword lists, {cur.counts.rules} priority-review
            rules, {cur.counts.report_sections} report folders and a {cur.counts.checklist}-question checklist are added (audited; removable in Case Examiner › Templates).</div>
          {Object.keys(cur.processing).length > 0 && <div className="tp-small">Processing preset merged into the next step: {Object.entries(cur.processing).map(([k, v]) => procText(k, v)).join('; ')}.</div>}
        </div>
      )}
    </Card>
  );
}
