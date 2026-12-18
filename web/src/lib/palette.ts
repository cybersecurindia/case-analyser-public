import { GROUP_SERIES } from '../components/charts';
// Categorical palette (8 slots, fixed order). The colours themselves are the design-system tokens
// (--series-1…8 in web/src/ui/tokens.css, aliased as --s1…--s8 in styles.css), so both themes stay in step.
// Colour follows the entity: each category gets a fixed slot via its group.
// The hex arrays below are kept for code that needs literal colours (canvas drawing, exports).
export const SERIES_LIGHT = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'];
export const SERIES_DARK = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'];

// Group -> slot (stable). Six groups + "Other" fold.
export const GROUP_SLOT: Record<string, number> = {
  Communication: 0, Documents: 1, Media: 2, 'Web & Data': 3, Containers: 4, Other: 7,
};
export const GROUPS: [string, string[]][] = [
  ['Communication', ['Email', 'Chat', 'Contacts', 'Calendar']],
  ['Documents', ['Word Processing', 'Spreadsheet', 'Presentation', 'PDF', 'Text', 'Web Page']],
  ['Media', ['Picture', 'Video', 'Audio']],
  ['Web & Data', ['Web History', 'Database', 'Data File', 'Log', 'Financial']],
  ['Containers', ['Archive', 'Mail Store', 'Folder']],
  ['Other', ['Executable', 'Encrypted', 'Unknown']],
];
export const GROUP_OF: Record<string, string> = Object.fromEntries(GROUPS.flatMap(([g, cs]) => cs.map((c) => [c, g])));

/** CSS var reference for a series slot (theme-aware). */
export const seriesVar = (slot: number) => `var(--s${(slot % 8) + 1})`;
// Same mapping as the charts (components/charts.tsx GROUP_SERIES) so colours match across screens.
export const groupColor = (group: string) => GROUP_SERIES[group] ?? seriesVar(GROUP_SLOT[group] ?? 7);
export const categoryColor = (cat: string) => groupColor(GROUP_OF[cat] ?? 'Other');

export const TAG_COLORS = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'];
