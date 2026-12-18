// Optional entity-type labels from the PII feature (web/src/features/pii/labels.ts). The file is owned by another
// feature and may not exist: import.meta.glob resolves to an empty object at build time when it is absent.
const mods = import.meta.glob('../features/pii/labels.ts', { eager: true }) as Record<string, Record<string, unknown>>;

const isLabelMap = (v: unknown): v is Record<string, string | { label?: string; plural?: string }> =>
  !!v && typeof v === 'object' && !Array.isArray(v) && Object.values(v as object).length > 0
  && Object.values(v as object).every((x) => typeof x === 'string' || (!!x && typeof x === 'object' && ('label' in x || 'plural' in x)));

function collect(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const mod of Object.values(mods)) {
    // preferred export names first, then any other plain { type: label } map
    const names = ['ENTITY_LABELS', 'ENTITY_TYPE_LABELS', 'PII_LABELS', 'LABELS', 'labels', 'default'];
    const maps = [...names.map((n) => mod[n]), ...Object.entries(mod).filter(([n]) => !names.includes(n)).map(([, v]) => v)].filter(isLabelMap);
    for (const m of maps.reverse()) {
      for (const [k, v] of Object.entries(m)) {
        const label = typeof v === 'string' ? v : v.plural || v.label;
        if (label) out[k] = label;
      }
    }
  }
  return out;
}

/** Labels contributed by the PII feature ({} when it is not part of this build). */
export const PII_ENTITY_LABELS: Record<string, string> = collect();
export const hasPiiLabels = Object.keys(PII_ENTITY_LABELS).length > 0;
