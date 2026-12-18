# Artifact-level tags (tagging single messages, calls, locations, web visits)

Module: `analyser/features/artifact_tags.py`, schema `analyser/core/schema_artifact_tags.sql`,
UI `web/src/features/artifacttags/`, tests `tests/test_artifact_tags.py`.

## What it does
A chat database is one *item* holding thousands of message *artifacts*, so tagging the item is too coarse. The
examiner can now tag individual parsed records (rows of the `artifacts` table): a WhatsApp/SMS/Telegram message, a
call record, a GPS fix, a web visit. The tags are the case's ordinary tags (same `tags` table, names and colours);
the item-level tag counts (Analyse tag facet, Tags page, `GET /tags`) are unchanged and count items only.

* Chat view (Conversations): click selects a message, Shift+click a range, Ctrl/Cmd+click (or the check circle
  while a selection exists) adds/removes single messages. The selection bar has **Tag** and **Star** (key evidence);
  the context menu has *Tag message…* / *Tag N selected…* / *Tag all N search matches…*; key **T** opens the tag
  dialog. Tagged messages show coloured chips and a coloured left edge. A *Tagged messages* filter in the chat search
  row steps through tagged messages (prev/next), combined with the in-chat search.
* Conversation list: *Tagged messages* filter (any tag / one tag) and a tag count per conversation.
* Artifacts page: tag filter (`?tag=any|<id>`), chips per row, Ctrl/Shift+click multi-select with Tag/Star bar,
  *Tag all N* for the current type/search/filter, Tag button in the detail drawer.
* Analyse tag facet and the Tags page cards link to the tagged records ("N tagged records →").
* Reports: include option `tagged_messages` (true = all tags, list = those tags) adds the annex *Tagged messages
  and records*: per tag, chat messages as conversation excerpts (time in the report time zone, sender, text, note)
  and other records as a table with source item, virtual path and locator. Every source item is added to the
  report's file index (with SHA-256). Off by default.
* Excel: the conversations export has a *Tags* column per message; the artifacts export gets a last *Tags* column when the case has record tags (otherwise the sheet layout is unchanged) and
  accepts `params.tag`.

## Method
* `artifact_tags(artifact_id, tag_id, note, by_user, at)`; `tag_id` cascades when a tag is deleted.
* Tag/untag by explicit ids and/or a query (type, category, item_id, conversation key, date range, text in the
  search query language, locator prefix, existing tag). An empty query is refused. Matches are capped at 500,000.
* Every change is one batch in `artifact_tag_batches` with each changed row in `artifact_tag_batch_rows`, and one
  audit entry (`artifact_tag.add` / `.remove` / `.undo`) carrying tag, counts, the query used and the first 1000
  ids. Undo restores the exact previous rows (including rows removed by an exclusive group).
* Exclusive tag groups (bulk tagging, `tag_groups`): adding a tag removes the group's other tags from the same
  records, using the same rule as item tags (`bulk_tagging.exclusive_others`).
* Read-only (portable) cases: all mutations are POSTs and are refused by the default-deny guard
  (`analyser/edition.py`); nothing was added to `READ_ONLY_ALLOWED`. Reader edition: allowed when
  `READER_CAN_ANNOTATE` (as item tags), refused in strict mode.
* Re-processing: re-analysis keeps tagged artifacts (marked superseded, like bookmarked ones). If an artifact is
  deleted anyway (failed-ingest clean-up, image re-ingest), a trigger archives its tags with a snapshot of the
  record (item, type, locator, title, time) in `artifact_tags_removed`; the next ingest finalise writes an
  `artifact_tag.orphaned` audit entry. Tags are never re-attached automatically.
* Portable cases carry the artifact tags of the copied artifacts and their tag definitions.

## Limits
* Text queries inside a conversation use the chat search (message text, attachment names, `name:` = sender);
  outside a conversation they use the artifact full-text index (title + flattened record).
* The tag delete audit entry (`tag.delete`) reports the item count only; the cascade also removes record tags.
* The chat view loads messages in windows of 80 (infinite scroll); "Tag all search matches" uses a server query,
  so it covers the whole conversation, not only the loaded window.

## Needs real-data validation
* Performance of tag filters on cases with millions of artifacts (queries are driven by the tag table; the
  conversation list adds one grouped query over tagged messages only).
* Report size when thousands of messages are tagged (no cap in the annex).
