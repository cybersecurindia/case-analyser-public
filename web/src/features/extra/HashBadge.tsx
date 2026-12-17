// Badge for hash-set hits (docs/FEATURES_B1.md §3): known-bad/alert = alert style, known-good = muted.
import { Fingerprint } from 'lucide-react';
import { Badge, Tooltip } from '../../ui';
import { HASH_CATEGORY_LABEL } from './api';

const ORDER: Record<string, number> = { known_bad: 0, alert: 1, custom: 2, known_good: 3 };

export function hashTone(category: string) {
  if (category === 'known_bad') return { tone: 'alert' as const, variant: 'solid' as const, label: 'Known bad' };
  if (category === 'alert') return { tone: 'alert' as const, variant: 'soft' as const, label: 'Hash alert' };
  if (category === 'known_good') return { tone: 'neutral' as const, variant: 'soft' as const, label: 'Known good' };
  return { tone: 'lavender' as const, variant: 'soft' as const, label: 'Hash set' };
}

export function HashBadge({ hits }: { hits: { set_name: string; category: string }[] }) {
  if (!hits || !hits.length) return null;
  const sorted = [...hits].sort((a, b) => (ORDER[a.category] ?? 9) - (ORDER[b.category] ?? 9) || a.set_name.localeCompare(b.set_name));
  const top = hashTone(sorted[0].category);
  const sets = [...new Map(sorted.map((h) => [`${h.category}|${h.set_name}`, h])).values()];
  const label = `${top.label}: matches ${sets.map((h) => h.set_name).join(', ')}`;
  return (
    <Tooltip
      content={
        <div className="xa-hashtip">
          <div className="xa-hashtip__title">Hash-set {sets.length === 1 ? 'match' : 'matches'}</div>
          {sets.map((h) => {
            const lbl = (h as { label?: string | null }).label;
            return (
              <div key={`${h.category}|${h.set_name}`} className="xa-hashtip__row">
                <span className="xa-hashtip__cat">{HASH_CATEGORY_LABEL[h.category] ?? h.category}</span>
                <span>{h.set_name}{lbl ? ` — ${lbl}` : ''}</span>
              </div>
            );
          })}
        </div>
      }
    >
      <span tabIndex={0} className="xa-hashbadge" aria-label={label} role="img">
        <Badge tone={top.tone} variant={top.variant} size="sm" icon={<Fingerprint size={11} aria-hidden="true" />}>
          {top.label}{sets.length > 1 ? ` +${sets.length - 1}` : ''}
        </Badge>
      </span>
    </Tooltip>
  );
}
