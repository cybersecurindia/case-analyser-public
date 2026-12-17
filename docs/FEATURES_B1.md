# Feature bundle 1 — contract

Tables: `analyser/core/schema.sql` (v2 section). Existing cases are upgraded on open (`ensure_schema`).
All endpoints under `/api/cases/{c}`; JSON; ISO-8601 UTC timestamps; actor = header `X-Examiner`.
Every write is audited (`case.audit` / `state.audit`) with a precise action name (listed per endpoint).
**Forensic rules for all features:** never modify item/artifact data; derived values are labelled as derived;
everything an examiner sees must trace back to `item_id` (+ `vpath`, `sha256`) and, where relevant, an offset/locator.

## 1. Findings (bookmarks) — centrepiece

### Folders
`GET /findings/folders` → `{id, parent_id, name, description, position, count}[]` (tree order) ·
`POST /findings/folders {name, parent_id?, description?}` (audit `finding.folder.create`) ·
`PUT /findings/folders/{id} {name?, description?, parent_id?, position?}` · `DELETE /findings/folders/{id}`
(findings inside move to "Unfiled", i.e. folder_id NULL).

### Findings
`POST /findings` body:
```ts
{ title?: string, comment?: string, significance?: 'key'|'supporting'|'review', folder_id?: number|null,
  target: { kind: 'item', item_id }
        | { kind: 'artifact', artifact_id }
        | { kind: 'entity', entity_id }
        | { kind: 'excerpt', item_id, excerpt: Excerpt } }
Excerpt = { type: 'text', start: number, end: number }                 // UTF-16 offsets into the item's indexed text (GET /items/{id}/text)
        | { type: 'chat', artifact_ids: number[] }                     // contiguous chat messages
        | { type: 'hex', offset: number, length: number }              // byte range of the native (≤ 1 MiB)
```
Server: validates; default title (item name / artifact title / entity value / first 80 chars of excerpt);
stores `excerpt` (+ resolved `text` for text/chat, `sha256` of the excerpt's exact UTF-8 text or bytes) and a
**provenance snapshot**: `{item_id, vpath, name, size, md5, sha1, sha256, mime, category, evidence: {id,label,
source_root, manifest_sha256}, custodian, times: {mtime, ctime, atime, doc_time, sent_at?}, locator?, artifact?:
{type, locator, ts}, excerpt_sha256?, captured_at, tool_version}`; then computes **auto links** (§2) and returns
`Finding`. Audit `finding.create` with ids + excerpt hash.
```ts
Finding = { id, folder_id, position, title, comment, significance, target_kind, item_id, artifact_id, entity_id,
  excerpt: object|null, provenance: object, created_at, created_by, updated_at, updated_by,
  item?: ItemSummary, artifact?: Artifact, entity?: Entity,  // resolved target
  links: FindingLink[] }
FindingLink = { id, kind, item_id, artifact_id, entity_id, label, source: 'auto'|'examiner', included: boolean,
  item?: ItemSummary, artifact?: Artifact, entity?: Entity }
```
`GET /findings?folder_id=&significance=&q=` → `{total, items: Finding[] (links omitted → link_count)}` ·
`GET /findings/{id}` → `Finding` with links · `PUT /findings/{id} {title?, comment?, significance?, folder_id?,
position?}` (audit `finding.update`, before/after diff) · `DELETE /findings/{id}` (audit `finding.delete`) ·
`POST /findings/reorder {folder_id, ids: number[]}` · `POST /findings/{id}/links {item_id?|artifact_id?|entity_id?,
kind?: 'related', label?}` · `PUT /findings/{id}/links/{lid} {included}` · `DELETE /findings/{id}/links/{lid}` ·
`POST /findings/{id}/refresh-links` (recompute auto links, keep examiner links) ·
`GET /items/{id}/findings` → findings that target or link this item (for a "bookmarked" badge in lists).

## 2. Linked data & connections
Auto links for a finding (each capped, labelled):
* **family** — parent email/archive chain (ancestors) and attachments/siblings of the same family.
* **thread** — other emails in the same `emails.thread_id` (max 100).
* **conversation** — for chat artifacts: the 10 messages before/after in the same chat (artifact ids).
* **participant** — sender/recipients (entities of type email/phone/person; resolved through `analyser/api/identity.py`).
* **identifier** — entities found in the target (IBAN, card, crypto, phone, email, url, ip), each label like
  `"IBAN DE28 9998 … — also in 42 items (3 custodians)"`.
* **connected** — items sharing ≥1 strong identifier (iban, card, btc, eth, phone, email) with the target, ranked by
  number of shared identifiers then date (max 50).
* **duplicate** / **near_duplicate** — same sha256 / same near_dup_group.

`GET /connections?item_id=|entity_id=|identity=&depth=1|2&limit=150` →
`{nodes: {id: string, kind: 'item'|'entity'|'person', ref_id: number|string, label, category?, type?, count?}[],
  edges: {source, target, kind: 'contains'|'attachment'|'mentions'|'sent'|'received'|'same_hash'|'thread'|'near_dup', weight}[],
  truncated: boolean}` — nodes ids `item:12`, `entity:5`, `person:<canonical key>`.

## 3. Hash sets
Library (shared by all cases): `<data_dir>/hashsets.db` (data_dir from `analyser.runtime` if present, else
`%LOCALAPPDATA%\CaseAnalyser` / `~/.local/share/CaseAnalyser`; env `ANALYSER_DATA_DIR` overrides — tests use it).
Tables there: `sets(uid TEXT PK, name, category, description, source_file, source_sha256, imported_at, entry_count)`,
`entries(set_uid, md5, sha1, sha256, label)` with indexes on each hash.
Import formats (auto-detected): plain list (one MD5/SHA-1/SHA-256 per line, `#` comments), CSV with a hash column
header (md5/sha1/sha256, optional name/label/category), NSRL RDSv3 SQLite (`FILE` table) and legacy `NSRLFile.txt`,
Project VIC **VICS JSON** and **CAID** (OData `value[].Media[]` with `MD5`, `SHA1`, `Category`). Stream large files.
* `GET /api/hashsets` → sets · `POST /api/hashsets/import {path, name, category: 'known_bad'|'known_good'|'alert'|'custom', description?}` → `{job_id}` (background; progress) · `DELETE /api/hashsets/{uid}`.
* `POST /cases/{c}/hashsets/match {set_uids?: string[]}` → `{job_id}`; writes `hash_hits` (replaces hits for those sets); audit `hashset.match`.
* `GET /cases/{c}/hashsets/hits?category=&set_uid=&page=` → `{total, sets: {set_uid, set_name, category, items}[], items: ItemSummary&{hash_hits}[]}`.
* Search integration: filters `hash_category: string[]`, `hide_known_good: boolean`; query shortcut `hash:known_bad`;
  facet `hash_category`; `ItemSummary.hash_hits?: {set_name, category}[]`; overview insight
  ("⚠ 3 items match known-bad set 'Project VIC 2026-11'") with action filter.
* Ingest finalise: after keyword lists, automatically match all library sets whose category is known_bad/alert/known_good.

## 4. Automation (runs after ingest finalise and on demand)
`condition`: `{type: 'search', request: SearchRequest}` | `{type: 'hash', category}` | `{type: 'keyword_list', list_id}` |
`{type: 'entity_type', entity_type}`.
`action`: `{type: 'tag', tag_id}` | `{type: 'finding_folder', folder_name, significance?}` (create one finding per
matched item, max 500, skip items already bookmarked in that folder) | `{type: 'alert', level, message}` (shows as an insight).
`GET/POST /automation/rules`, `PUT/DELETE /automation/rules/{id}`, `POST /automation/run {rule_ids?}` → `{job_id}`,
`GET /automation/runs?limit=`. Ingest finalise runs enabled rules after hash matching (trigger `after_ingest`).
Default rules seeded into new cases (disabled except the first): "Known-bad hash hits → finding folder 'Known-bad hash
matches' (key)", "Card numbers → tag 'Financial'", "Crypto wallets → tag 'Crypto'".

## 5. Chat conversations & email threads
* `GET /conversations?q=&custodian=&page=` → `{total, items: {key, chat, source_item_id, source_name, platform,
  participants: string[], message_count, first_ts, last_ts}[]}` (from `chat.message` artifacts grouped by
  source item + chat name; key = `"<item_id>:<chat>"` url-encoded).
* `GET /conversations/{key}/messages?around=<artifact_id>&before=&after=&q=&page=` → `{total, owner?: string,
  items: {artifact_id, ts, sender, text, direction: 'in'|'out'|'system', attachments?: string[], hit?: boolean,
  locator}[]}` (direction 'out' when sender resolves to the custodian/device owner).
* `GET /threads/{thread_id}` → `{thread_id, subject, participants, items: {item_id, sent_at, from, to, cc,
  subject, snippet, attachment_count, is_inclusive, in_reply_to_item?: number, depth}[]}` ordered by time, with a
  reply tree (`depth`); `is_inclusive` = no later message in the thread replies to it (leaf of the reply tree).
* `GET /items/{id}/thread` → same for the item's thread (404 if none).

## 6. Search term report (STR)
`POST /reports/search-terms {list_id?: number, terms?: string[], scope?: SearchRequest}` → per term:
`{term, items, hits, unique_items (hit by no other term in the set), items_with_family (hit items + their family
members), by_custodian: {name, items}[], by_category: {category, items}[]}` + totals (`items_any`, `with_family`).
`GET /reports/search-terms.csv?...` and `.html` (printable, includes case header, tool version, generated time, query text).

## 7. Locations
`GET /locations?custodian=&date_from=&date_to=&page=` → `{total, items: {artifact_id, item_id, item_name, ts, lat, lon,
alt?, source: 'exif'|'video'|'chat'|'other', custodian, place: {name, admin?, country, distance_km} | null,
maps_url}[]}`. Nearest place from a bundled offline gazetteer `analyser/data/places.csv` (Natural Earth populated
places, public domain; include attribution file) — simple grid index, computed lazily and cached per artifact.
Also `GET /locations.csv`.

## 8. Report builder (findings → court report)
`POST /reports {title, folders?: number[] (default all, in order), include: {cover: true, toc: true, case_summary:
true, evidence: true, methodology: true, findings: true, linked_data: true, excerpts: true, thumbnails: true,
search_terms?: list_id|null, hash_hits: true, audit_summary: true, notes?: string}, formats: ('html'|'pdf'|'docx')[],
examiner?: string}` → `{job_id}`; result `{report_id, files: {format, file, sha256, bytes}[]}` written to
`<case>/exports/report-<id>-<slug>.<ext>`; `GET /reports` list; `GET /reports/{id}/files/{format}` download.
Content (same in all formats): cover (case name, number, agency, examiner, date, tool + version), table of contents,
case summary (counts), evidence sources (label, custodian, source path, item count, manifest SHA-256), methodology
(tool version, processing options per evidence, OCR engine, hash algorithms, time-zone statement), findings by folder
(title, significance, examiner comment, **provenance table** (vpath, size, MD5, SHA-1, SHA-256, timestamps with
zone, evidence, custodian), excerpt text / chat excerpt / thumbnail, linked data table (included links only)),
appendices (search term report, hash-set hits, audit summary), and a final page listing every file with its SHA-256.
Libraries: HTML self-contained (inline CSS, images as data URIs); DOCX via python-docx (MIT); PDF via **reportlab**
(BSD — add to requirements.txt). Deterministic output ordering. Audit `report.create` with file hashes.
