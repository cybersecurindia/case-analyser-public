# Keyboard review shortcuts, tag statistics and review progress — validation notes

Module: `analyser/features/tag_stats.py` (+ `analyser/core/schema_tag_stats.sql`), UI `web/src/features/tagkeys/`.
Tests: `tests/test_tag_shortcuts_stats.py`, `tests/ui/review_shortcuts.spec.js`.

## What it does

1. **Review keys (favourite tags).** Each examiner chooses up to 9 favourite tags per case ("Review keys" in the
   detail pane). They are stored in the case database (`tag_shortcuts`, keyed by the examiner name sent as
   `X-Examiner`) and every change is audited as `tag.shortcuts` (before/after slot → tag name).
   In Analyse (list and thumbnail grid):

   | Key | Action |
   |---|---|
   | `1`–`9` | toggle favourite tag n on the current item |
   | `Shift`+`1`–`9` | apply favourite tag n (kept if already present) and move to the next result |
   | `S` | mark / unmark the current item as key evidence (star; key_evidence API) |
   | `J` / `↓`, `K` / `↑` | next / previous result (existing Analyse behaviour) |
   | `Space` | check / uncheck the current item (existing) |
   | `?` | cheat-sheet overlay |

   Keys are ignored while typing (input, textarea, select, contenteditable — including the search box), with
   Ctrl/Alt/Meta held, and while a menu, dialog or popover is open. Digits are read by physical key
   (`KeyboardEvent.code`), so Shift+1 works on every keyboard layout. Existing accelerators are all Ctrl/Alt/F-key
   combinations (Ctrl+1…9 for views, Ctrl+T tag dialog, Ctrl+S save…), so there is no conflict; the Review screen
   has its own 1–9 coding keys but is a different route.
   Tagging uses the existing audited `/tag-items` and `/untag-items` routes, so every change is a `tag.add` /
   `tag.remove` audit entry and any rule of those routes (e.g. exclusive tag groups) applies. The detail pane
   updates optimistically and is rolled back (with an error toast) if the server refuses — e.g. a read-only case.
   Accessibility: strip buttons have `aria-pressed` and `aria-keyshortcuts`, visible focus rings, the cheat sheet
   is a modal dialog (focus trap, Escape).

2. **Tag statistics.** `GET /tag-stats`: per tag the items tagged, the family-inclusive count (tagged items plus
   every other member of their families — e-mail + attachments, document + embedded files), the latest change and
   who made it (latest `tag.*` audit entry carrying the tag id, else the latest `item_tags` row).
   `GET /tag-stats/breakdown?tag_ids=` per custodian and per evidence source.
   UI: Overview card "Tags" (click a row → Analyse filtered by the tag; also shows the key-evidence count when that
   module is present) and the page *More views → Tag statistics*.
   Report: include option `tags` (`true` = all tags, list of ids = those tags) adds the annex "Tag summary"
   (counts, per custodian, per evidence, items per tag with virtual path, SHA-256 and document time; first 5,000
   rows, the Excel export is complete). Excel: kind `tags` (sheets Tag summary, By custodian, By evidence, Tagged
   items with hashes, dates, who tagged and when).

3. **Review progress.** `GET /tag-stats/progress?tag_ids=…[&saved_search_id=…|&search=<SearchRequest JSON>]`.
   Population = the saved search / search results, or every document (no folders, archives, mail stores — same rule
   as the review workflow). An item counts as **reviewed when it carries any tag of the chosen set**. Totals and per
   custodian, shown as progress bars on the Tag statistics page.

## Read-only / editions
All statistics are GET and work on read-only portable cases. `PUT /tag-shortcuts` is a case write and is refused on
read-only cases by the default-deny guard (as is tagging itself). The reader edition may set shortcuts when
`READER_CAN_ANNOTATE` is on (same rule as tagging).

## Determinism
Statistics are pure functions of the case database; ordering is fixed (tag name case-insensitive, then id; item id).
The report annex for the same case state and generation time renders byte-identically (tested).

## Limits / needs real-data validation
- "Last change" relies on audit entries carrying `detail.tag_id` (true for tag.add / tag.remove); a deleted tag's
  history is not shown (its statistics row disappears with it).
- Progress over a saved search re-runs the search now; results can differ from when the search was saved if the
  case changed (more evidence, deep processing).
- Performance with very large tag sets (hundreds of thousands of tagged items) is untested on real cases; the family
  count runs one query per tag.
- Keyboard handling verified in Chromium (Playwright); not yet checked in the desktop shell's WebView2 with
  non-US keyboard layouts or IME input.
- Tags are examiner annotations, not evidence; the report annex says so.
