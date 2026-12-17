/** Allow only <mark>…</mark> through; neutralise any other markup. Safe for both pre-escaped and raw snippets. */
export function markOnly(s: string | null | undefined): { __html: string } {
  if (!s) return { __html: '' };
  return { __html: s.replace(/<(?!\/?mark>)/gi, '&lt;') };
}
export function escapeHtml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
