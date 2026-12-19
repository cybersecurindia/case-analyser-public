// Arcanix MIRA brand tile (twin of packaging/branding/tile-*.svg, tools/branding/make_branding.py): flat-top hexagon,
// accent outline, two-letter app code (PR = MIRA Process, EX = MIRA Examine) and an accent bar under the letters.
import { useId } from 'react';

export type BrandApp = 'process' | 'examine';
const APP: Record<BrandApp, { code: string; accent: string; name: string }> = {
  process: { code: 'PR', accent: '#2DD4BF', name: 'Arcanix MIRA Process' },
  examine: { code: 'EX', accent: '#F5B83D', name: 'Arcanix MIRA Examine' },
};
const OUTER = '60.5,27.0 61.6,29.5 61.9,32.0 61.6,34.5 60.5,37.0 50.6,54.2 48.9,56.4 47.0,57.9 44.6,58.8 41.9,59.2 22.1,59.2 19.4,58.8 17.0,57.9 15.1,56.4 13.4,54.2 3.5,37.0 2.4,34.5 2.1,32.0 2.4,29.5 3.5,27.0 13.4,9.8 15.1,7.6 17.0,6.1 19.4,5.2 22.1,4.8 41.9,4.8 44.6,5.2 47.0,6.1 48.9,7.6 50.6,9.8';
const INNER = '57.7,28.1 58.6,30.1 58.8,32.0 58.6,33.9 57.7,35.9 48.2,52.3 47.0,54.0 45.4,55.2 43.6,56.0 41.5,56.2 22.5,56.2 20.4,56.0 18.6,55.2 17.0,54.0 15.8,52.3 6.3,35.9 5.4,33.9 5.2,32.0 5.4,30.1 6.3,28.1 15.8,11.7 17.0,10.0 18.6,8.8 20.4,8.0 22.5,7.8 41.5,7.8 43.6,8.0 45.4,8.8 47.0,10.0 48.2,11.7';

/** The app tile; decorative unless `title` is given. */
export function BrandTile({ app, size = 32, title, className }: { app: BrandApp; size?: number; title?: string; className?: string }) {
  const a = APP[app];
  const gid = `mira-g${useId().replace(/[^a-zA-Z0-9]/g, '')}`;
  return (
    <svg className={className} width={size} height={size} viewBox="0 0 64 64" role={title ? 'img' : undefined} aria-hidden={title ? undefined : true} aria-label={title}>
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#2B2563" /><stop offset="1" stopColor="#0E0C1F" /></linearGradient>
      </defs>
      <polygon points={OUTER} fill={a.accent} />
      <polygon points={INNER} fill={`url(#${gid})`} />
      <text x="32" y="37.5" textAnchor="middle" fontFamily="var(--font-display, 'Manrope Variable'), 'Segoe UI', sans-serif" fontWeight={800} fontSize="21" letterSpacing="0.6" fill="#F4F5FA">{a.code}</text>
      <rect x="22.4" y="42.9" width="19.2" height="2.7" rx="1.35" fill={a.accent} />
    </svg>
  );
}

export const BRAND = { company: 'Arcanix', product: 'Arcanix MIRA', process: APP.process.name, examine: APP.examine.name };
