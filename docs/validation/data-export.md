# Data export

Engine (planner, writer, manifest, API) and UI: sections added by their owners.

## Renderers (app data, recovered database records, summary PDF)

Code: `analyser/features/data_export/renderers/` (`app_data.py`, `deleted_db.py`, `summary_pdf.py`, `htmlpages.py`,
`common.py`). Tests: `tests/test_data_export_renderers.py`. The renderers only read the case database; they write
under the folder / file path the engine gives them (outside the case).

### What they do

`app_data(case, query, out_dir, formats, tz, copy_native=, generated_at=, actor=, sections=, page_size=, progress=, cancel=)`
renders parsed records (artifacts) as CSV + XLSX + self-contained offline HTML:

| Folder under `out_dir` | Records |
|---|---|
| `Chats/<App>/<Conversation>/messages.csv / .xlsx / .html` (+ `messages_page0002.html` ...) | `chat.message`, grouped exactly as the Conversations view (source item + chat) |
| `Chats/<App>/_conversations.csv / .xlsx`, `Chats/index.html` | one row per conversation (participants, owner and the rule that proved it, source path + SHA-256) |
| `Calls/`, `Contacts/`, `Locations/` (+ `Locations.kml`), `Web history/`, `Financial transactions/`, `Accounts and devices/` | `phone.call`/`call.*`; `contact*`; `location.*`/`media.gps`; `web.*`; `finance.*`/`payment.*`; `account.*`/`phone.account`/`phone.device`/`device.*` |
| `Other artifacts/<type>/<type>.*` | every other record type, one folder per type |
| `App data.html` | index of every HTML page |

Recovered database records are not app data (see below).

`query` keys (combined with AND): `all`, `artifact_ids`, `item_ids` (source items), `evidence_ids`, `types` /
`exclude_types` (`web.*` = prefix), `categories`, `date_from` / `date_to`, `tag_ids` (artifact tags or `"any"`),
`key_evidence` (starred records), `deleted_only` (records marked deleted / recovered). An unknown key is an error.
A record-level query (ids, dates, tags, stars, deleted) exports only the matching messages of a conversation.

Every row has the record ID, source item ID, virtual path, source SHA-256, evidence and locator, so it can be traced
back to the source. Times are shown in the zone you choose, with the UTC offset (`2024-03-01 13:30:00 UTC+05:30
(Asia/Kolkata)`), and again in UTC. XLSX date cells use the chosen zone, and the zone appears in the header.
Records marked deleted by the parser or the extraction tool (`deleted`, `deleted_state` Deleted/Trash, `recovered_by`)
carry a "Deleted / recovered" marker, shown in HTML as a dashed red bubble or a highlighted row. Artifact tags and
key-evidence stars (rank) are shown when those features hold data.

Chat HTML: message bubbles (outgoing on the right, system messages centred). Each bubble shows the sender, the recipients
when the source records them, the text (`dir="auto"`, so Hindi, Urdu and other scripts display correctly), attachments,
the time (hover for UTC), sequence number and record ID. The page has no scripts and loads no remote resources. It is
split into pages of 5,000 messages with First / Previous / Next / Last links and "page n of N".

Attachments (contract with the engine): for each attachment the renderer chooses
`<conversation folder>/attachments/<item id>_<safe name>` and calls `copy_native(item_id, dest_abs_path)`. The
engine writes the native with its normal read, hash and timestamp code and returns a dict
`{"status": "exported"|"manifest_only"|"skipped"|"failed", "reason"?}` or None. The renderer treats the attachment as
exported only if the file exists afterwards. If `copy_native` raises, the failure is recorded on the message and the
export continues. The HTML links attachments by relative, percent-encoded path, so the export folder can be moved.
Without `copy_native`, attachments are listed by name only. An attachment is resolved to a case item in this order:
1. `phone_links` (UFDR jump targets / extracted paths / names, features/phone.py);
2. an exact virtual path: the attachment path, then its shorter tails, under the source database's folder and each
   parent folder. The longest tail wins, then the nearest folder. A bare file name is matched only next to the source
   file.

There is no fuzzy name matching across the evidence. A name that does not resolve is shown as "file not found in the
case".

`deleted_db_records(case, query, out_dir, formats, tz)` writes `db.recovered_record` (WAL / rollback journal / free
pages / free space, sqlite_sidecars.py) and `sqlite.recovered_record` (free space of SQLite files on disk images)
records. There is one table per source database and table: `<db name> (item <id>)/<table>.csv|.xlsx[|.html]`, plus
`_index.csv|.xlsx`. The columns are:
- record ID;
- recovered from (`wal` / `journal` / `freelist` / `freespace`);
- method / detail (WAL frame state or carving source);
- sidecar file, WAL frame, journal record, page, byte offset and what the offset is relative to;
- complete (Yes/No) and row ID;
- one column per recovered value, named after the table's columns (schema order when the table is known, `colN`
  otherwise);
- tags, star, note and locator.

The engine passes `<dest>/Deleted/Database records` in the deleted mode.

`summary_pdf(plan, results, out_path, case=, generated_at=, actor=, title=, tz=, sign=)` builds the PDF with the court
report renderer (report_render, same fonts and styles, Devanagari shaping). It contains:
- a cover page;
- export summary: case, examiner, generation time in UTC and in the zone, tool version, destination, job, start and
  finish times, manifest SHA-256, headline counts;
- scope, filters, options and output. Values under the keys `password`, `pin`, `secret` and `key` are printed as
  "(set - not shown)";
- planned and written counts per category and status, plus rows per app-data and recovered-record table and
  attachment counts;
- skipped entries with reasons, warnings and errors;
- integrity: manifest SHA-256, hash verification, a parameters digest, and a signature block placeholder.

Accepted shapes for `counts`: `{cat: n}`, `{cat: {status: n}}`, or `[{category, status, files|count}]`. For
`skipped`: `[{reason, count?}]` or `{reason: n}`. The file is byte-identical for the same inputs and generation time.
Optional DSC signing: `sign={signer: {kind: pkcs11|pfx, ...}, pin, reason?, location?, timestamp?}` creates a PAdES
signature through features/signing.py in a new `<name>.signed.pdf` (an incremental update; the unsigned PDF is kept).
When `case` is given, the signature is recorded in `sign_records` and audited (`signing.sign`). If signing is not
available or fails, the result contains `sign_skipped` with the reason and no exception is raised.

### Method and safeguards

- CSV: UTF-8 with a BOM, so Excel shows Hindi and other Indic text correctly, and CRLF line endings. A value that
  starts with `= + - @`, TAB or CR (or their full-width forms) gets a leading `'` so it cannot run as a formula.
  Plain numbers such as `-5` or `+91` are left alone.
- XLSX: write-only openpyxl through `features/xlsx_export.Book`, so cells are typed and text is never treated as a
  formula. Each workbook starts with a "Source & integrity" sheet.
- Large chats are streamed in batches of 500. A 20,000-message chat takes about 1 s for all three formats in the test.
  Above 200,000 rows a workbook is saved streamed, so its zip timestamps are not normalised. Above Excel's row limit
  the XLSX is truncated (recorded in the sheet and in `warnings`); the CSV and HTML remain complete.
- File and folder names are made Windows-safe: illegal characters, reserved device names and trailing dots or spaces
  are replaced, and segments are limited to 80 characters (Indic letters are kept). Duplicate names become `x (2)`.
  The engine's writer still applies the full long-path rules.
- Determinism: inputs are sorted, and a fixed `generated_at` gives identical CSV, HTML and XLSX (tested). The result
  lists every file with its relative path, size, SHA-256, row count and section, ready for the manifest.

### Limits and what needs real-data validation

- Direction and owner rules are those of the Conversations view. Recipients appear only when the parser recorded
  them (`recipients` / `recipient` / `to`).
- Attachment resolution was tested only on synthetic layouts. It still needs checking against real WhatsApp (Android
  `Media/...` paths are relative to `/sdcard/WhatsApp`, not to the database folder, so they resolve only through
  phone_links or when the media folder sits under an ancestor of the database), Telegram, iOS and UFDR extractions.
  Measure the share of attachments marked "file not found".
- Column choice for record tables is generic: preferred keys first, then the keys of the first 2,000 records, at most
  40 columns, with the rest in "Other fields (JSON)". Check that real call, contact, finance and location parsers
  produce readable tables.
- The KML contains only records with valid non-zero coordinates (`lat`/`latitude`, `lon`/`lng`/`longitude`).
- Performance at 1 M messages is extrapolated (about 3-4 minutes), not measured.
- Recovered values that were bytes are shown as the text stored in the case database.

## Engine (planner, writer, ZIP, manifest, jobs)

Code: `analyser/features/data_export/` - `__init__.py` (routes), `request.py` (validation / defaults), `plan.py`
(planner), `names.py` (safe names, collisions), `writer.py` (job, copy, verify, resume, history, audit), `zipw.py`
(ZIP64 / AES-256 writer and reader), `manifest.py`. History table: `analyser/core/schema_data_export.sql`.
Tests: `tests/test_data_export.py`.

### What it does

| Route | |
|---|---|
| `POST /api/cases/{c}/data-export/plan` | counts per category / status / item class / deleted status, bytes, files, app-data jobs, skipped with reasons, free space, warnings, 20 sample paths. Writes nothing |
| `POST /api/cases/{c}/data-export/start` | `{job_id, history_id}`; progress via `GET .../data-export/jobs/{id}` (job + `result.bytes_done/bytes_total/current/export_root`, `resumable`) |
| `POST .../data-export/jobs/{id}/cancel`, `.../resume {password?}` | cancel; resume an interrupted / cancelled / failed export (new job, same history row) |
| `GET .../data-export/history`, `GET .../data-export/defaults?mode=` | past exports; default options for the dialog |

The export is written to `<dest>/<title>` (`<title> (2)` if that folder exists and is not empty). Layouts:

* **tree**: `<Evidence label>/<Partition>/<original path>`. Deleted file-system entries go under
  `<Partition>/[Deleted]/<original path>`; `[Recovered by metadata carving]`, `[Recovered APFS objects]`,
  `[Carved files]`, `[File slack]`, `[Orphaned files]` keep their virtual folders. Container members (with
  `expand_containers`, or when selected explicitly) go under `<container name> [expanded]/<member path>`; the
  container file itself is always exported as one file. Folders keep their times; empty folders are created only
  for an unfiltered whole-evidence export.
* **category**: `<Group>/<Category>/<name>` (`category_layout: keep_path` -> `<Group>/<Category>/<Evidence>/<path>`);
  non-live files go in a marker sub-folder (`[Deleted]`, `[Recovered by metadata carving]`, `[Carved files]`,
  `[File slack]`). `category_by: signature` uses the content type (sig_analysis true category, else items.category);
  `extension` uses the name's extension. App data (DX-2 renderers) at the root: `Chats/`, `Calls/`, ...
* **deleted**: `Deleted/<Group>/<Category>/...` - fs-deleted, metadata-carved and recovered objects (carved / slack
  only with `include_carved` / `include_slack`); `Deleted/Database records/` (recovered SQLite records);
  deleted-flagged app records with `app_data` (`deleted_only` query).
* **carved**: `Carved/<Group>/<Category>/<TYPE>/Carved_<sector>[_<byte>].<ext>`; `Carved/[File slack]/...`
  (`include_slack`, default on); `Carved/[Partial]/...` with `carved_split_partial`. Carved duplicates (carving marked
  them "duplicate of" a file-system file) are skipped by default (`carved_duplicates: mark` exports and marks them).

Scopes: all, evidence ids, item ids, search request, item tags, key evidence, virtual-path prefixes (a selected folder
brings its sub-tree; a selected container brings its members with `expand_containers`). Filters: categories, date
(document date, else modified), size, extensions, custodians, exclude known files (hash sets `known_good`), dedupe by
SHA-256 (first in item-id order wins; later copies are `skip` rows naming the exported path).

### Method and safeguards

* **Content**: case store first, else the original evidence file, else the disk image through the item's locator
  (listed-only system files, carved / metadata-carved files) - the same `analyser/api/content.locate` used by the
  viewer and `/export`. If none is reachable the entry is a manifest-only row "not available: source image not
  reachable (<path>)" - reconnect the image and resume / re-run.
* **Overwritten deleted files are never exported** (`recovery_status = overwritten`, metadata-carved listed-only
  entries whose clusters are reused, `no_content`): manifest-only rows with the reason. Partially overwritten files
  are exported; their overwritten byte ranges are in the manifest (`overwritten_ranges`). The same rule applies to
  chat attachments written through the renderers' `copy_native` callback.
* **Hashes**: every file is SHA-256 / MD5 hashed while written; folder output re-reads the written file, ZIP output
  reads every member back (decrypting AES) after each volume is closed; both are compared with the read hash and
  with the SHA-256 recorded in the case (`hash_check`: verified / verified (no case hash) / MISMATCH ...).
* **Names**: Windows-illegal characters -> `_`, trailing dots / spaces removed, reserved device names prefixed with
  `_`, segments > 255 UTF-16 units or UTF-8 bytes shortened with `~<sha1 8>`; case-insensitive collisions get
  `name (2).ext` in item-id order (deterministic); a folder named like a file is suffixed too. Long paths use the
  `\\?\` prefix on Windows; `options.max_path` (>= 60) optionally caps the relative path (folder part replaced by
  `~<hash>`).
* **Timestamps**: modified / accessed restored on files and folders (`os.utime`); creation time on Windows via
  `SetFileTime` (best effort, noted in the manifest on failure). ZIP: DOS time in the export time zone + UTC
  extended timestamp (0x5455) + NTFS times (0x000A).
* **ZIP**: own streaming writer (ZIP64, Deflate, Store for already-compressed types, UTF-8 names). `split_gb` writes
  independent, self-contained volumes `<title>.partNNN.zip` (each opens on its own; a file is never split; a single
  file larger than the split size gets its own oversized volume, logged). `password` -> WinZip AES-256 (AE-2: PBKDF2-
  HMAC-SHA1 1000 iterations, AES-CTR, HMAC-SHA1 auth code) built on `cryptography` (no new dependency); verified
  with 7-Zip in the tests. The password is never stored (job, history, state file, manifest, audit) - resume asks
  for it again.
* **Resume**: the plan and every result are kept in `<export root>/.dx_state.sqlite` (removed on success). Folder
  output resumes per file (`.dxpart` temp files are rewritten); ZIP output keeps closed volumes and rewrites the
  open one. Resume is refused if the stored request does not match.
* **Free space**: checked against the bytes still to write (+64 MiB) before writing; planned in the plan response.
* **Destination**: absolute path, never inside the case folder or inside a folder evidence source.
* **Manifest**: `manifest.csv` (UTF-8 BOM, formula-safe), `manifest.json`, `manifest.xlsx` (+ "Source & integrity"
  sheet; rows > 1,048,000 only in CSV/JSON) - one row per planned entry and per renderer-written file / attachment:
  path, original virtual path, evidence, item class, category, detected type, deleted status, overwritten ranges,
  reason, sizes, case hashes, exported hashes, hash check, times (UTC + export zone), carve offset / sector / method /
  complete / fragments, duplicate of, ZIP volume. CSV and JSON carry no run times: the same case + request give a
  byte-identical manifest.csv (tested). `export_log.txt` has the run log; `export_summary.pdf` (DX-2) is written
  after the manifest SHA-256 is known.
* **Audit / history**: `data_export.start` (request without password, plan SHA-256), `.done` (manifest SHA-256s,
  summary PDF SHA-256, counts, volumes), `.cancelled`, `.failed`, `.resume`; table `data_exports`.
* **Editions**: allowed in the reader edition and for read-only portable cases (`edition.READ_ONLY_ALLOWED`:
  plan, start, jobs/{id}/cancel|resume) - only the job / history / audit rows are written to the case.

### Performance

Planner on 1,000,000 synthetic items (shared 4-core CI box): tree 22 s, category 17 s (single batched query with
LEFT JOINs to fs_meta / recovery_status / sig_analysis / blobs, `json_extract` only on rows whose meta mentions
carving). Copying streams 1 MiB blocks (no whole-file reads).

### Limits / needs real-data validation

* Tested on a synthetic case and on the synthetic NTFS recovery image (tests/fixtures/images); needs validation on
  real E01 images with many listed-only files (image read speed), on exFAT/NTFS destinations on Windows (creation
  times, `\\?\` long paths, 255-character segment limits) and with Explorer / WinZip / WinRAR for AES and split
  volumes (7-Zip and Info-ZIP verified here).
* Split volumes are independent ZIPs, not a PKWARE multi-disk spanned archive (.z01 ...): chosen because every tool
  opens them and a damaged volume does not affect the others.
* A plain (unsplit) ZIP is rewritten from the start on resume (it has one open volume).
* Date filter uses the document date, else the modified time; items without either are excluded when a date filter
  is set.
