/** Deterministic soft colour slot (1..8) and initials for a person/entity name. */
export function avatarSlot(seed: string): number {
  let h = 2166136261;
  for (let i = 0; i < seed.length; i++) {
    h ^= seed.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (Math.abs(h) % 8) + 1;
}

export function initials(name: string): string {
  const clean = name.replace(/[<>()[\]{}"'@]/g, ' ').trim();
  if (!clean) return '?';
  // e-mail addresses → local part
  const base = clean.includes('@') ? clean.split('@')[0] : clean;
  const words = base.split(/[\s._-]+/).filter(Boolean);
  if (words.length === 0) return '?';
  if (words.length === 1) return Array.from(words[0]).slice(0, 2).join('').toUpperCase();
  const first = Array.from(words[0])[0] ?? '';
  const last = Array.from(words[words.length - 1])[0] ?? '';
  return (first + last).toUpperCase();
}
