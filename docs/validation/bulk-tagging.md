# Bulk tagging — validation notes

Code: `analyser/features/bulk_tagging.py`, `analyser/core/schema_bulk_tagging.sql`, tag routes in
`analyser/api/routes/review.py`; UI `web/src/features/bulktag/` (Analyse header "Tag all ▾", Tags page).
Tests: `tests/test_bulk_tagging.py`, `tests/ui/bulk_tagging.spec.js`.

## What it does

1. **Tag / Untag all N results** (Analyse results header → *Tag all ▾*). The current query + filters
   (including fuzzy settings) are sent as a search request; the server selects every matching item, not only the
   rows loaded on screen. Optional *include family* adds every item sharing a `family_id` with a matched item.
2. **Preview (dry run)** — `POST /tag-bulk/preview` returns: matched, family added, targeted, already tagged,
   would change, notes that would be replaced, and for exclusive groups which other tags would be removed from how
   many items. Nothing is written. The dialog shows these numbers before the *Tag N items* button is enabled.
3. **Typed confirmation** — above 10,000 targeted items the examiner must type the targeted count. The server
   enforces this too (`confirm_count` must equal the targeted count at apply time, else 409 with a fresh preview),
   so a result set that changed between preview and apply is not applied silently.
4. **Cap** — one change may touch at most 1,000,000 items (`BULK_MAX`). Above the cap the request is **refused**
   (400), never truncated. (The old `/tag-items` search path silently stopped at 500,000; it now uses the same
   set-based code and the same refusal.) All work is set-based SQL over a temporary table — no per-item Python
   lists — so memory does not grow with the result count.
5. **Batches and exact undo** — every change made through `/tag-items`, `/untag-items` or `/tag-bulk/apply` is a
   batch (`tag_batches`). `tag_batch_rows` records each `item_tags` row the batch inserted (`+`), deleted (`-`,
   with its original note / examiner / time) or whose note it replaced (`~`, old + new note). *Undo* deletes the
   inserted rows, re-inserts the deleted rows with their original values, and puts old notes back — so the prior
   state is restored exactly, including tags removed by an exclusive group. Undo is itself a batch (`op = undo`)
   and is audited (`tag.undo`, with the item ids). Undo is **refused** (409, nothing changed) when any recorded
   row no longer has the state the batch left it in (removed / re-added / note changed / item deleted by
   reprocessing / tag deleted); the message reports how many. An undo cannot be undone (tag again instead), and a
   batch can be undone once. A request that changes nothing creates no batch (`batch_id: null`).
6. **History panel** — *Recent tag changes / Undo…* (Analyse menu and Tags page) lists who / when / tag / counts /
   source and offers Undo after a check of the batch (`GET /tag-batches/{id}` includes the conflict check).
7. **Tag from a list** — paste or import a text/CSV file. Per line (auto mode): 32/40/64 hex → MD5 / SHA-1 /
   SHA-256 (the first value of the line, so `md5sum` output and CSV rows work), digits → item id, anything else →
   file path. The kind can be forced; lines that are not of that kind are reported as unmatched with a reason.
   Paths: case-insensitive (ASCII), `\` = `/`, with or without the evidence prefix (`ev1:` or the evidence label,
   e.g. `Seized_USB_Drive:/DCIM/x.jpg`); a drive letter (`C:/Users/x`) is matched against the path after the
   prefix. The matched / unmatched lists are shown before anything is applied; unmatched entries download as CSV
   (values beginning with `= + - @` are prefixed with `'` against spreadsheet formula injection) or copy to the
   clipboard. Applying re-resolves the list on the server (the source records the list counts).
8. **Exclusive tag groups** — `tag_groups` (name, exclusive) and `tag_group_members` (a tag is in at most one
   group). Applying a tag of an exclusive group removes the item's other tags of that group, in the same
   transaction, recorded for undo and listed in the audit detail (`exclusive_removed`). Managed on the Tags page
   (create, rename via API, toggle exclusive, add/remove member tags, delete group — tags and tagged items stay).
   Existing tags have no group and behave exactly as before. Making an existing group exclusive does **not**
   change existing data; items that already carry two tags of the group are counted and shown (`conflicts`).

## Audit

`tag.add` / `tag.remove` (detail: tag_id, count, first 1,000 changed item ids, batch_id, matched, targeted, source
kind, exclusive_removed, notes_replaced), `tag.undo`, `tag.group.create|update|delete|member`. The complete
per-item record is `tag_batch_rows` (never deleted). Audit rows are hash-chained as for every other change.

## Read-only cases and editions

All new writes are POST/PUT/DELETE under `/api/cases/{id}/` and are therefore refused for read-only (portable)
cases by the default-deny guard (`analyser/edition.py`); no entry was added to `READ_ONLY_ALLOWED`. The free
reader edition may tag cases that are not read-only (`READER_CAN_ANNOTATE`), same as plain tagging. GETs
(history, groups) work everywhere. Tested in `test_read_only_and_reader_rules`.

## Limits / not done

* Automation rules (`analyser/features/automation.py`) still insert tags directly: they are audited but are not
  batches (no undo) and do not apply exclusive-group removal.
* Deleting a tag deletes its rows without a batch; batches that touched a deleted tag can no longer be undone.
* Hash matching expects hashes stored as hex (as written by ingest); SHA-256 uses the index, MD5 / SHA-1 are one
  scan over `items`. Path matching scans `items` once per form (full vpath / vpath after the prefix).
* `lower()` is ASCII-only in SQLite: non-ASCII letters in paths match only with the same case.
* The cap (1,000,000) and the confirmation threshold (10,000) are constants in the module.

## Needs validation on real data

* Timing of preview / apply / undo at 0.5–1 M items on a real case (set-based SQL, expected seconds; measured only
  on the synthetic demo case).
* Hash lists exported from other tools (e.g. lists with headers, `hash *path` binary-mode md5sum lines, UTF-16
  files — the UI reads files as UTF-8 text).
* Path lists from other tools that use different evidence naming than this case's labels.
