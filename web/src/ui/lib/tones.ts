/** Shared colour vocabulary. Every value maps to a token family in tokens.css. */
export type Tone = 'lime' | 'lavender' | 'orange' | 'red' | 'cyan' | 'dark' | 'neutral';

/** Status vocabulary used by Badge / ListRow / Toast. */
export type StatusTone = 'success' | 'warn' | 'alert' | 'neutral' | 'info' | 'lavender' | 'dark';

/** CSS colour (fill) for a tone, always a token reference. */
export function toneFill(tone: Tone): string {
  switch (tone) {
    case 'lime': return 'var(--lime)';
    case 'lavender': return 'var(--lavender)';
    case 'orange': return 'var(--orange)';
    case 'red': return 'var(--red)';
    case 'cyan': return 'var(--cyan)';
    case 'dark': return 'var(--contrast)';
    default: return 'var(--ink-3)';
  }
}

/** Stroke colour for chart lines (stronger variants where the fill would be too pale on white). */
export function toneStroke(tone: Tone): string {
  switch (tone) {
    case 'lavender': return 'var(--lavender-strong)';
    case 'dark': return 'var(--ink)';
    case 'neutral': return 'var(--ink-3)';
    default: return toneFill(tone);
  }
}
